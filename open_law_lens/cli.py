from __future__ import annotations

# Bounded maintenance dispatch precedes GUI/backend and ordinary CLI imports.
import sys as _model_sys
if _model_sys.argv[1:2] == ["model-settings"]:
    from .model_settings import main as _model_settings_main
    raise SystemExit(_model_settings_main())

import argparse
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
from dataclasses import replace
from http.client import HTTPException
from pathlib import Path
from typing import Any, Mapping
from urllib.error import URLError

from . import APP_ID, research_observation as observe
from .agent_commands import agent_cli_command
from .authority_passages import build_authority_passages
from .authority_resolver import (
    AuthorityResult,
    extract_authority,
    extract_case_by_cluster_id,
    first_authority_candidate,
    read_selected_text_from_os,
)
from .argument_analysis import AnalysisError, FEATURE_LABEL, LEGACY_SELECTORS, VARIANTS, parse_selection
from .cache import JsonCache, cluster_id_from_cluster
from .cli_commands import build_cli_commands_text
from .client import (
    CALIFORNIA_CASE_COURT_IDS,
    CourtListenerAuthenticationRequired,
    CourtListenerClient,
    CourtListenerError,
    search_result_full_citation,
)
from .launch_request import discard_open_authority_request, write_open_authority_request
from .library import CaseLibrary, LibraryPruneCandidate, MissingCitationAudit
from .prior_briefs import PriorBriefLibrary
from .rules import CaliforniaRulesError
from .scholar_browser import (
    ScholarBrowserError,
    ScholarBrowserLaunch,
    build_scholar_case_search_url,
    import_scholar_text,
    launch_scholar_url,
    read_regular_clipboard,
    scholar_import_failure_json,
    scholar_import_to_json,
    scholar_launch_to_json,
)
from .external_import import normalize_official_citation
from .treatment import resolve_external_target
from .browser_recovery import DEFAULT_TIMEOUT_SECONDS
from .recovery_attempts import EMBEDDED_TIMEOUT_SECONDS, RecoveryStatus
from .scholar_recovery_service import REASON_REEXTRACT_FAILED, recover_official_copy
from .slip_opinions import (
    DEFAULT_SLIP_OPINION_MAX_AGE_DAYS,
    SlipOpinionError,
)
from .statutes import LegInfoError, parse_statute_citation, statute_url

from .paths import RESOURCE_ROOT as PROJECT_DIR, execution_env, standalone
DBUS_ACTIVATE_TIMEOUT_SECONDS = 0.35
DESKTOP_APP_ID = APP_ID

# Commands that launch the real GTK application. These must keep using the
# user's normal Research Cache, so they are excluded from Pi-hosted cache
# isolation below.
_GUI_COMMANDS = frozenset({"app", "open", "open-selected"})


def _pi_hosted(environ: Mapping[str, str]) -> bool:
    flag = environ.get("PI_CODING_AGENT", "").strip().casefold()
    if flag in {"1", "true", "yes", "on"}:
        return True
    return bool(environ.get("PI_SESSION_ID", "").strip())


def _sanitize_session_component(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", value.strip())
    return cleaned.strip("_-;") or "session"


def pi_cli_cache_isolation_path(
    command: str,
    environ: Mapping[str, str],
    pid: int | None = None,
) -> str | None:
    """Return a private disposable cache path for Pi-hosted CLI commands.

    Honors an already-set ``OPEN_LAW_LENS_CACHE_DIR``, skips GUI-launch
    commands, and otherwise derives a mode-0700 path under
    ``$XDG_RUNTIME_DIR/open-law-lens/pi-cache/<session>`` with a PID fallback.
    Non-Pi use returns ``None`` so the project ``cache/`` default is retained.
    """
    if command in _GUI_COMMANDS or command in {"doctor", "setup-browser-recovery"}:
        return None
    if environ.get("OPEN_LAW_LENS_CACHE_DIR", "").strip():
        return None
    if not _pi_hosted(environ):
        return None
    base = (
        (environ.get("XDG_RUNTIME_DIR", "") or environ.get("TMPDIR", "") or "/tmp").strip()
    )
    session_id = environ.get("PI_SESSION_ID", "").strip() or str(pid if pid is not None else os.getpid())
    component = _sanitize_session_component(session_id)
    if environ.get("OPEN_LAW_LENS_STORAGE") == "standalone":
        from .paths import runtime_root
        return str(runtime_root() / "pi-cache" / component)
    return str(Path(base) / "open-law-lens" / "pi-cache" / component)


def _print_json(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def _cmd_app(args: argparse.Namespace) -> int:
    authority = getattr(args, "open_authority", None)
    kind = getattr(args, "argument_analysis", None)
    legacy = getattr(args, "brief_prep", None)
    case_dir = getattr(args, "case_dir", None)
    if any(value is not None for value in (kind, legacy, case_dir)):
        try:
            parse_selection(kind, legacy, case_dir, authority)
        except AnalysisError as exc:
            print(f"{'brief-prep' if legacy is not None and kind is None else 'argument-analysis'}: rejected")
            print(exc, file=sys.stderr)
            return 2
        from .app import main as app_main

        selector = ["--argument-analysis", kind] if legacy is None else ["--brief-prep", legacy]
        return app_main([*selector, "--case-dir", case_dir])
    from .app import main as app_main

    if authority and (open_authority := authority.strip()):
        return app_main(["--open-authority", open_authority])
    return app_main()


def _cmd_lookup(args: argparse.Namespace) -> int:
    observe.note_yield(lookup_text_requested=bool(args.text))
    client = CourtListenerClient.default()
    result = client.lookup_citation(args.citation, refresh=args.refresh)
    if not args.text:
        _print_json(result)
        if observe.current.get():
            observe.note_yield(clusters=sum(
                isinstance(cluster, dict) for row in result if isinstance(row, dict)
                if isinstance((values := row.get("clusters")), list) for cluster in values
            ))
        return 0
    clusters = client.clusters_from_lookup(result)
    observe.note_yield(clusters=len(clusters), lookup_text=False)
    if not clusters:
        print("No matching CourtListener case clusters.", file=sys.stderr)
        return 1
    opinions = client.reader_opinions(
        client.fetch_cluster_opinions(clusters[0], refresh=args.refresh)
    )
    for opinion in opinions:
        text = client.opinion_display(opinion).text
        if text:
            print(text)
            observe.note_yield(lookup_text=True)
            return 0
    print("No opinion text found for first matching cluster.", file=sys.stderr)
    return 1


def _print_authority_result(args: argparse.Namespace, authority_type: str) -> int:
    try:
        result = extract_authority(
            args.value,
            authority_type=authority_type,
            refresh=getattr(args, "refresh", False),
        )
    except (CourtListenerError, LegInfoError, CaliforniaRulesError, ValueError, RuntimeError) as exc:
        if getattr(args, "text", False):
            print(str(exc), file=sys.stderr)
            return 1
        warnings = []
        if authority_type == "statute" and isinstance(exc, LegInfoError):
            parsed = parse_statute_citation(args.value)
            if parsed is not None:
                url = statute_url(parsed.law_code, parsed.section)
                warnings.append(f"Requested LegInfo page; text not verified. {url}")
        _print_json(
            {
                "ok": False,
                "authority_type": authority_type,
                "input": args.value,
                "resolved_input": "",
                "source": "",
                "title": "",
                "citation": "",
                "identifier": "",
                "source_url": "",
                "text": "",
                "text_length": 0,
                "warnings": warnings,
                "official_pagination": False,
                "pagination_marker_count": 0,
                "error": str(exc),
            }
        )
        return 1
    _observe_authority(result)
    return _print_case_result(result, [], bool(getattr(args, "text", False)))


def _observe_authority(result: AuthorityResult) -> None:
    if observe.current.get() and result.authority_type in {"case", "statute", "rule"}:
        observe.note_yield(authority_type=result.authority_type, text_available=bool(result.text),
                           official_pagination=bool(result.official_pagination))


def _embedded_case_policy() -> str:
    if not os.environ.get("OPEN_LAW_LENS_AGENT_WORKSPACE"):
        return ""
    return os.environ.get("OPEN_LAW_LENS_CASE_RECOVERY", "")


def _cmd_extract(args: argparse.Namespace) -> int:
    if _embedded_case_policy() == "research" and args.value.strip():
        if first_authority_candidate(args.value).authority_type == "case":
            return _cmd_extract_case(args)
    return _print_authority_result(args, "auto")


def _print_case_result(result: Any, find_queries: list[str], text_mode: bool) -> int:
    if find_queries:
        payload = build_authority_passages(result, find_queries)
        _print_json(payload)
        if observe.current.get():
            observe.note_yield(passages=len(payload["passages"]), matches=payload["match_count"],
                               unmatched_queries=len(payload["unmatched_queries"]),
                               omitted_matches=sum(row["omitted_matches"] for row in payload["query_accounting"]))
        return 0 if result.ok else 1
    if text_mode:
        if result.text:
            print(result.text)
            observe.note_yield(text_delivered=True)
            return 0
        if result.error:
            print(result.error, file=sys.stderr)
        observe.note_yield(text_delivered=False)
        return 1
    _print_json(result.to_json())
    if observe.current.get():
        observe.note_yield(text_delivered=bool(result.text))
    return 0 if result.ok else 1


def _stderr_progress(stage: str, elapsed: float | None) -> None:
    suffix = "" if elapsed is None else f" ({elapsed:.0f}s)"
    sys.stderr.write(f"open-law-lens: {stage}{suffix}\n")
    sys.stderr.flush()


def _recovery_progress_active(options: "argparse.Namespace") -> bool:
    if bool(getattr(options, "progress", False)):
        return True
    try:
        return bool(sys.stderr.isatty())
    except Exception:
        return False


def _recover_official_authority(
    result: AuthorityResult,
    client: CourtListenerClient,
    *,
    args: argparse.Namespace,
    workspace: Path | None,
) -> AuthorityResult:
    """Upgrade the selected case before any full, passage, or export formatting."""
    if result.official_pagination:
        observe.note_yield(recovery="not_needed")
        return replace(result, official_recovery=RecoveryStatus(
            False, "not_needed", "baseline", "official_pagination_available",
        ).to_json())
    target = result.recovery_target
    if result.recovery_skip or target is None or not (target.citation or target.cluster):
        observe.note_yield(recovery="no_target")
        return replace(result, official_recovery=RecoveryStatus(
            False, "skipped", "identity", result.recovery_skip or "insufficient_identity",
        ).to_json())

    timeout = getattr(args, "timeout", None)
    if workspace is not None:
        timeout = min(timeout or EMBEDDED_TIMEOUT_SECONDS, EMBEDDED_TIMEOUT_SECONDS)
    try:
        service = recover_official_copy(
            client,
            query=target.citation or result.input,
            citation=target.citation,
            cluster_id=cluster_id_from_cluster(target.cluster or {}),
            case_name=target.case_name,
            filing_year=target.filing_year,
            existing_cluster=target.cluster,
            timeout=timeout or DEFAULT_TIMEOUT_SECONDS,
            progress=_stderr_progress if workspace is not None or _recovery_progress_active(args) else None,
            attempt_workspace=workspace,
        )
    except (OSError, sqlite3.Error, RuntimeError, ValueError):
        observe.note_yield(recovery="failed")
        status = RecoveryStatus(False, "unavailable", "recovery", "recovery_operational_error")
        reason = "An operational error prevented recovery from completing."
    else:
        status = service.official_status()
        if status.previous_attempt or status.stage == "attempt_record" or status.outcome == "skipped":
            observe.note_yield(recovery="no_target")
        else:
            _observe_recovery(service)
        if service.ok and service.authority is not None:
            return replace(service.authority, input=result.input, resolved_input=result.resolved_input,
                           official_recovery=status.to_json())
        reason = " ".join(service.reason.split())
    warning = f"Scholar recovery: {status.outcome} [{status.reason_code}]"
    if reason:
        warning += f" — {reason}"
    return replace(result, warnings=[*result.warnings, warning], official_recovery=status.to_json())


def _observe_recovery(service) -> None:
    if observation := observe.current.get():
        if service.ok and service.authority is not None:
            observe.note_yield(recovery="recovered")
        elif service.reason_code == REASON_REEXTRACT_FAILED:
            observe.note_yield(recovery="saved-but-unverified")
        elif service.outcome == "not_found":
            observe.note_yield(recovery="not-found")
        else:
            observation.recovery(service.outcome)


def _export_source_result(payload: dict[str, Any], destination: str) -> int:
    from .source_artifacts import export_source_artifacts

    status = {"official_recovery": payload["official_recovery"]} if "official_recovery" in payload else {}
    try:
        if status and not payload.get("ok"):
            raise ValueError(payload.get("error") or "No opinion text to export.")
        exported = export_source_artifacts(
            payload, destination, workspace=os.environ.get("OPEN_LAW_LENS_AGENT_WORKSPACE") or None,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        _print_json({"ok": False, "export_status": "failed", "error": str(exc), **status})
        return 1
    _print_json({**exported, **status})
    return 0


def _cmd_extract_case(args: argparse.Namespace) -> int:
    find_queries = [str(query).strip() for query in (getattr(args, "find", None) or [])]
    find_queries = [query for query in find_queries if query]
    cluster_id = str(getattr(args, "cluster_id", "") or "").strip()
    text_mode = bool(getattr(args, "text", False))
    policy = _embedded_case_policy()
    workspace = Path(os.environ["OPEN_LAW_LENS_AGENT_WORKSPACE"]) if policy == "research" else None
    explicit = bool(getattr(args, "recover_official", False))
    baseline_only = bool(getattr(args, "baseline_only", False))
    recover = policy != "closed" and not baseline_only and (workspace is not None or explicit)
    report = workspace is not None or explicit
    value = str(getattr(args, "value", "") or "")
    refresh = getattr(args, "refresh", False)
    # Refresh may bypass cached upstream data, but must not hide a durable
    # official copy before deciding whether to open the browser.
    selection = {"prefer_durable": True} if refresh and recover else {}

    code = "invalid_input"
    try:
        if cluster_id and value.strip():
            raise ValueError("Specify a case value or --cluster-id, not both.")
        if not (cluster_id or value.strip()):
            if not report and not getattr(args, "output_dir", None):
                print("Case citation, query, or --cluster-id is required.", file=sys.stderr)
                return 1
            raise ValueError("Case citation, query, or --cluster-id is required.")
        client = CourtListenerClient.default()
        if cluster_id:
            result = extract_case_by_cluster_id(cluster_id, refresh=refresh, client=client, **selection)
        else:
            result = extract_authority(value, authority_type="case", refresh=refresh, client=client, **selection)
    except ValueError as exc:
        error = str(exc)
    except (OSError, sqlite3.Error, RuntimeError):
        code = "baseline_unavailable"
        error = "The case baseline could not be read because of a local or unexpected error."
    else:
        error = ""
        if observe.current.get():
            observe.note_yield(baseline_text=bool(result.text), baseline_pagination=bool(result.official_pagination))
        if recover:
            result = _recover_official_authority(result, client, args=args, workspace=workspace)
        elif report:
            result = replace(result, official_recovery=RecoveryStatus(
                False, "skipped", "policy", "closed_corpus" if policy == "closed" else "baseline_only",
            ).to_json())
    if error:
        result = AuthorityResult(False, "case", cluster_id or value, resolved_input=cluster_id,
                                 identifier=cluster_id, error=error)
        if report:
            result.official_recovery = RecoveryStatus(False, "skipped", "baseline", code).to_json()

    _observe_authority(result)
    if getattr(args, "output_dir", None):
        if not observe.current.get():
            return _export_source_result(result.to_json(), args.output_dir)
        status = _export_source_result(result.to_json(), args.output_dir)
        observe.note_yield(exported=status == 0, text_delivered=status == 0 and bool(result.text))
        return status
    return _print_case_result(result, find_queries, text_mode)


def _cmd_extract_slip_opinion(args: argparse.Namespace) -> int:
    client = CourtListenerClient.default()
    try:
        cluster_id = str(getattr(args, "cluster_id", "") or "").strip()
        if cluster_id:
            cluster = client.fetch_url(
                f"/api/rest/v4/clusters/{cluster_id}/",
                kind="clusters",
                refresh=getattr(args, "refresh", False),
            )
            result = client.fetch_cluster_slip_opinion(
                cluster,
                refresh=getattr(args, "refresh", False),
                force=getattr(args, "force", False),
                max_age_days=getattr(args, "max_age_days", DEFAULT_SLIP_OPINION_MAX_AGE_DAYS),
            )
        else:
            case_number = str(getattr(args, "value", "") or "").strip()
            if not case_number:
                print("California case number or --cluster-id is required.", file=sys.stderr)
                return 1
            result = client.fetch_slip_opinion(case_number, refresh=getattr(args, "refresh", False))
    except (CourtListenerError, SlipOpinionError, ValueError) as exc:
        if getattr(args, "text", False):
            print(str(exc), file=sys.stderr)
        else:
            _print_json(
                {
                    "ok": False,
                    "case_number": str(getattr(args, "value", "") or ""),
                    "source_url": "",
                    "cache_pdf_path": "",
                    "date_filed": "",
                    "page_count": 0,
                    "text": "",
                    "text_length": 0,
                    "warnings": [],
                    "error": str(exc),
                }
            )
        return 1
    if getattr(args, "text", False):
        print(result.display.text)
    else:
        _print_json(result.to_json())
    if observe.current.get():
        observe.note_yield(authority_type="case", text_available=bool(result.display.text),
                           text_delivered=bool(result.display.text), official_pagination=False)
    return 0


def _case_search_result_json(result: Any, rank: int, *, compact: bool = False) -> dict[str, Any]:
    payload = {
        "rank": rank,
        "cluster_id": result.cluster_id,
        "opinion_ids": list(result.opinion_ids),
        "case_name": result.case_name,
        "official_citation": result.citation,
        "citations": list(result.citations),
        "court": result.court,
        "court_id": result.court_id,
        "date_filed": result.date_filed,
        "status": result.status,
        "cite_count": result.cite_count,
        "snippet": result.snippet,
        "extract_command": agent_cli_command(
            f"extract-case --cluster-id {result.cluster_id}"
        ),
    }
    if compact:
        payload["snippet"] = result.snippet[:1200]
        payload["snippet_truncated"] = len(result.snippet) > 1200
        payload["snippet_original_length"] = len(result.snippet)
    return payload


def _cmd_case_search(args: argparse.Namespace) -> int:
    client = CourtListenerClient.default()
    courts = tuple(getattr(args, "court", None) or ())
    if getattr(args, "all_courts", False):
        courts = ()
    elif not courts:
        courts = CALIFORNIA_CASE_COURT_IDS
    try:
        page = client.search_cases(
            getattr(args, "query", "") or "",
            semantic=getattr(args, "semantic", False),
            include_unpublished=getattr(args, "include_unpublished", False),
            page_size=getattr(args, "limit", 10),
            url=getattr(args, "next", "") or "",
            courts=courts,
        )
    except (CourtListenerError, OSError, HTTPException) as exc:
        cause = exc.__cause__ if isinstance(exc, CourtListenerError) else exc
        reason = cause.reason if isinstance(cause, URLError) else cause
        if isinstance(exc, CourtListenerAuthenticationRequired):
            error = str(exc)
        elif isinstance(exc, CourtListenerError) and exc.status is not None:
            # HTTP error messages can embed arbitrary fields from the response body.
            error = f"CourtListener returned HTTP {exc.status}"
            if exc.status in (401, 403):
                error += "; check your API token and CourtListener access permissions."
            elif exc.status == 429:
                error += "; wait before searching again."
        elif isinstance(reason, TimeoutError):
            error = "CourtListener search timed out; no search page was received."
        elif isinstance(cause, (OSError, HTTPException)):
            error = "Unable to reach CourtListener; no search page was received."
        else:
            error = str(exc)
        _print_json({"ok": False, "error": error})
        print(error, file=sys.stderr)
        return 1
    api_query = ""
    if not getattr(args, "next", ""):
        api_query = client.case_search_api_query(
            getattr(args, "query", "") or "",
            include_unpublished=getattr(args, "include_unpublished", False),
            courts=courts,
        )
    _print_json(
        {
            "ok": True,
            "query": getattr(args, "query", "") or "",
            "api_query": api_query,
            "scope": {
                "courts": list(courts),
                "all_courts": bool(getattr(args, "all_courts", False)),
            },
            "semantic": bool(getattr(args, "semantic", False)),
            "include_unpublished": bool(getattr(args, "include_unpublished", False)),
            "total_count": page.count,
            "total_count_scope": "upstream_unverified",
            "excluded_count": sum(count for _, count in page.exclusions),
            "exclusion_reasons": dict(page.exclusions),
            "coverage_warning": page.coverage_warning,
            "result_count": len(page.results),
            "next_url": page.next_url,
            "results": [
                _case_search_result_json(result, index, compact=getattr(args, "compact", False))
                for index, result in enumerate(page.results, start=1)
            ],
        }
    )
    return 0


def _published_citing_case_result_json(result: Any, rank: int) -> dict[str, Any]:
    search_result = result.result
    full_citation = search_result_full_citation(search_result)
    return {
        "rank": rank,
        "cluster_id": search_result.cluster_id,
        "case_name": search_result.case_name,
        "official_citation": search_result.citation,
        "full_citation": full_citation,
        "date_filed": search_result.date_filed,
        "court": search_result.court,
        "court_id": search_result.court_id,
        "status": search_result.status,
        "score": result.score,
        "cite_count": result.cite_count,
        "max_depth": result.max_depth,
        "extract_command": agent_cli_command(
            f"extract-case --cluster-id {search_result.cluster_id}"
        ),
        "open_command": agent_cli_command(
            f"open {json.dumps(full_citation)}"
        ),
    }


def _cmd_published_citing_cases(args: argparse.Namespace) -> int:
    cluster_id = str(args.cluster_id or "").strip()
    if not cluster_id:
        print("CourtListener cluster id is required.", file=sys.stderr)
        return 1
    page_size = getattr(args, "page_size", 25)
    limit = getattr(args, "limit", 10)
    client = CourtListenerClient.default()
    resolution = {}
    refresh = getattr(args, "refresh", False)
    try:
        if cluster_id.startswith("external-"):
            target = resolve_external_target(client, cluster_id, refresh=refresh)
            cluster = target.cluster
            resolution = {
                "resolved_cluster_id": str(cluster["id"]) if cluster else None,
                "searches_attempted": target.searches,
                "warnings": target.warnings,
                "fallback_leads": [
                    _case_search_result_json(row, index, compact=True)
                    for index, row in enumerate(target.leads, 1)
                ],
            }
            if cluster is None:
                raise CourtListenerError("Imported target not verified; citation graph unavailable.")
        elif cluster_id.isascii() and cluster_id.isdecimal():
            cluster = client.fetch_url(
                f"/api/rest/v4/clusters/{cluster_id}/", kind="clusters", refresh=refresh,
            )
        else:
            raise ValueError("Invalid CourtListener cluster ID.")
        results = client.published_citing_cases(
            cluster,
            page_size=page_size,
            limit=limit,
        )
    except (CourtListenerError, ValueError, OSError, HTTPException) as exc:
        _print_json(
            {
                **resolution,
                "ok": False,
                "target_cluster_id": cluster_id,
                "pages_scanned": 0,
                "page_size": page_size,
                "limit": limit,
                "result_count": 0,
                "results": [],
                "error": str(exc),
            }
        )
        return 1
    payload = {
        **resolution,
        "ok": bool(results),
        "target_cluster_id": cluster_id,
        "pages_scanned": max((result.pages_scanned for result in results), default=0),
        "rows_scanned": max((result.rows_scanned for result in results), default=0),
        "page_size": page_size,
        "limit": limit,
        "result_count": len(results),
        "results": [
            _published_citing_case_result_json(result, index)
            for index, result in enumerate(results, start=1)
        ],
    }
    _print_json(payload)
    observe.note_yield(citing_cases=len(results))
    return 0 if results else 1


def _cmd_extract_statute(args: argparse.Namespace) -> int:
    return _print_authority_result(args, "statute")


def _cmd_extract_rule(args: argparse.Namespace) -> int:
    return _print_authority_result(args, "rule")


def _cmd_commands(_args: argparse.Namespace) -> int:
    print(build_cli_commands_text(), end="")
    return 0


def _activate_open_authority(value: str, *, timeout: float = DBUS_ACTIVATE_TIMEOUT_SECONDS) -> bool:
    command = [
        "gdbus",
        "call",
        "--session",
        "--dest",
        APP_ID,
        "--object-path",
        "/" + APP_ID.replace(".", "/"),
        "--method",
        "org.gtk.Actions.Activate",
        "open_authority",
        f"[<'{_dbus_quote(value)}'>]",
        "{}",
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def _dbus_quote(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def _start_app_detached(open_text: str = "") -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [sys.executable, "-m", "open_law_lens", "app"],
        cwd=PROJECT_DIR,
        env={**os.environ, **execution_env()},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        start_new_session=True,
    )


def _launch_desktop_app() -> bool:
    try:
        result = subprocess.run(
            ["gtk-launch", DESKTOP_APP_ID],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def _open_authority_after_launch(value: str) -> int:
    try:
        write_open_authority_request(value)
        if _launch_desktop_app():
            return 0
        _start_app_detached()
    except OSError as exc:
        discard_open_authority_request()
        print(f"Unable to launch Open Law Lens: {exc}", file=sys.stderr)
        return 1
    return 0


def _open_authority_in_app(value: str) -> int:
    value = value.strip()
    if not value:
        print("No authority text provided.", file=sys.stderr)
        return 1
    if _activate_open_authority(value):
        return 0
    return _open_authority_after_launch(value)


def _cmd_open(args: argparse.Namespace) -> int:
    return _open_authority_in_app(args.value)


def _cmd_open_selected(_args: argparse.Namespace) -> int:
    value, _source = read_selected_text_from_os()
    return _open_authority_in_app(value)


def _cmd_open_scholar_browser(args: argparse.Namespace) -> int:
    query = str(getattr(args, "citation", "") or "").strip()
    clean_query = re.sub(r"\s+", " ", query)
    try:
        normalized = normalize_official_citation(clean_query)
        url = build_scholar_case_search_url(clean_query)
        handler_name, handler_desktop_id = launch_scholar_url(url)
    except ScholarBrowserError as exc:
        _print_json(
            {
                "ok": False,
                "citation": "",
                "query": clean_query,
                "scholar_url": "",
                "handler_name": "",
                "handler_desktop_id": "",
                "error": str(exc),
            }
        )
        return 1
    _print_json(
        scholar_launch_to_json(
            ScholarBrowserLaunch(
                citation=normalized,
                scholar_url=url,
                handler_name=handler_name,
                handler_desktop_id=handler_desktop_id,
            )
        )
    )
    return 0


def _cmd_import_scholar_clipboard(args: argparse.Namespace) -> int:
    citation = str(getattr(args, "citation", "") or "")
    source_url = str(getattr(args, "source_url", "") or "")
    case_name = str(getattr(args, "case_name", "") or "")
    cluster_id = str(getattr(args, "cluster_id", "") or "")
    client = CourtListenerClient.default()
    existing_cluster = None
    try:
        if cluster_id:
            existing_cluster = client.fetch_url(
                f"/api/rest/v4/clusters/{cluster_id}/",
                kind="clusters",
                refresh=False,
            )
        text = read_regular_clipboard()
        imported = import_scholar_text(
            client,
            citation=citation,
            source_url=source_url,
            clipboard_text=text,
            case_name=case_name,
            existing_cluster=existing_cluster,
        )
    except (ScholarBrowserError, ValueError, CourtListenerError, RuntimeError) as exc:
        _print_json(scholar_import_failure_json(citation, str(exc)))
        return 1
    _print_json(scholar_import_to_json(imported))
    return 0


def _cmd_recover_scholar(args: argparse.Namespace) -> int:
    query = re.sub(r"\s+", " ", str(getattr(args, "value", "") or "").strip())
    if not query:
        print("A Scholar search query is required.", file=sys.stderr)
        return 1
    citation = str(getattr(args, "citation", "") or "").strip()
    case_name = str(getattr(args, "case_name", "") or "").strip()
    cluster_id = str(getattr(args, "cluster_id", "") or "").strip()
    client = CourtListenerClient.default()
    existing_cluster = None
    if cluster_id:
        try:
            existing_cluster = client.fetch_url(
                f"/api/rest/v4/clusters/{cluster_id}/",
                kind="clusters",
                refresh=False,
            )
        except (CourtListenerError, ValueError, RuntimeError):
            existing_cluster = None
    progress = _stderr_progress if _recovery_progress_active(args) else None
    service = recover_official_copy(
        client,
        query=query,
        citation=citation,
        cluster_id=cluster_id,
        case_name=case_name,
        existing_cluster=existing_cluster,
        timeout=getattr(args, "timeout", None) or DEFAULT_TIMEOUT_SECONDS,
        progress=progress,
    )
    _print_json(service.to_json())
    _observe_recovery(service)
    if observe.current.get() and service.authority is not None:
        _observe_authority(service.authority)
        observe.note_yield(text_delivered=bool(service.authority.text))
    return 0 if service.ok else 1


def _cmd_lookup_statute(args: argparse.Namespace) -> int:
    client = CourtListenerClient.default()
    statute = client.lookup_statute(args.citation, refresh=args.refresh)
    if args.text:
        print(str(statute.get("text") or ""))
    else:
        _print_json(statute)
    if observe.current.get():
        observe.note_yield(authority_type="statute", text_delivered=bool(statute.get("text")))
    return 0


def _cmd_lookup_rule(args: argparse.Namespace) -> int:
    client = CourtListenerClient.default()
    rule = client.lookup_rule(args.citation, refresh=args.refresh)
    if args.text:
        print(str(rule.get("text") or ""))
    else:
        _print_json(rule)
    if observe.current.get():
        observe.note_yield(authority_type="rule", text_delivered=bool(rule.get("text")))
    return 0


def _cmd_show_library(_args: argparse.Namespace) -> int:
    library = CaseLibrary.default()
    entries = library.list_case_entries()
    if not entries:
        print("No saved library cases.")
        return 0
    for entry in entries:
        title = str(entry.get("title") or "Untitled case")
        citation = str(entry.get("citation_text") or "").strip()
        cluster_id = str(entry.get("cluster_id") or "").strip()
        opinion_ids = entry.get("opinion_ids")
        opinion_count = len(opinion_ids) if isinstance(opinion_ids, list) else 0
        citation_part = f" | {citation}" if citation else ""
        print(f"{title}{citation_part} | cluster {cluster_id} | {opinion_count} opinion(s)")
    return 0


def _cmd_show_cache(_args: argparse.Namespace) -> int:
    cache = JsonCache.default()
    entries = cache.list_case_entries()
    statutes = cache.list_statute_entries()
    rules = cache.list_rule_entries()
    answers = cache.list_agent_answer_entries()
    prior_briefs = cache.list_prior_brief_entries()
    if not entries and not statutes and not rules and not answers and not prior_briefs:
        print("No Research Cache items.")
        return 0
    for entry in entries:
        title = str(entry.get("title") or "Untitled case")
        citation = str(entry.get("citation_text") or "").strip()
        cluster_id = str(entry.get("cluster_id") or "").strip()
        opinion_ids = entry.get("opinion_ids")
        opinion_count = len(opinion_ids) if isinstance(opinion_ids, list) else 0
        citation_part = f" | {citation}" if citation else ""
        print(f"{title}{citation_part} | cluster {cluster_id} | {opinion_count} opinion(s)")
    for entry in statutes:
        title = str(entry.get("title") or "Untitled statute")
        citation = str(entry.get("citation") or "").strip()
        statute_id = str(entry.get("statute_id") or "").strip()
        citation_part = f" | {citation}" if citation else ""
        print(f"{title}{citation_part} | statute {statute_id}")
    for entry in rules:
        title = str(entry.get("title") or "Untitled rule")
        citation = str(entry.get("citation") or "").strip()
        rule_id = str(entry.get("rule_id") or "").strip()
        citation_part = f" | {citation}" if citation else ""
        print(f"{title}{citation_part} | rule {rule_id}")
    for entry in answers:
        title = str(entry.get("title") or "Saved agent answer")
        mode = str(entry.get("mode") or "").strip() or "general"
        answer_id = str(entry.get("answer_id") or "").strip()
        print(f"{title} | saved answer {answer_id} | mode {mode}")
    for entry in prior_briefs:
        title = str(entry.get("title") or "Prior brief")
        document_date = str(entry.get("document_date") or "")
        brief_id = str(entry.get("brief_id") or "")
        print(f"{title} | prior brief {brief_id} | date {document_date}")
    return 0


def _cmd_clear_cache(_args: argparse.Namespace) -> int:
    cache = JsonCache.default()
    cache.clear()
    print(f"Cleared Research Cache: {cache.root}")
    return 0


def _cmd_update_brief_library(_args: argparse.Namespace) -> int:
    library = PriorBriefLibrary.default()
    result = library.sync()
    _print_json(result.to_json())
    return 1 if result.errors else 0


def _cmd_search_briefs(args: argparse.Namespace) -> int:
    library = PriorBriefLibrary.default()
    page = library.search_page(
        args.query,
        match=args.match,
        sort=args.sort,
        limit=args.limit,
    )
    _print_json(
        {
            "query": args.query,
            "match": args.match,
            "sort": args.sort,
            "count": len(page.results),
            "limit": page.limit,
            "has_more": page.has_more,
            "results": [result.to_json() for result in page.results],
        }
    )
    observe.note_yield(briefs=len(page.results))
    return 0


def _cmd_extract_brief(args: argparse.Namespace) -> int:
    try:
        brief = PriorBriefLibrary.default().read(args.brief_id)
        if brief is None:
            raise ValueError(f"Prior brief not found: {args.brief_id}")
    except (OSError, ValueError, RuntimeError) as exc:
        if getattr(args, "output_dir", None):
            _print_json({"ok": False, "export_status": "failed", "error": str(exc)})
        else:
            print(str(exc), file=sys.stderr)
        return 1
    if getattr(args, "output_dir", None):
        status = _export_source_result(brief.to_json(), args.output_dir)
        if observe.current.get():
            observe.note_yield(exported=status == 0, text_delivered=status == 0 and bool(brief.text))
        return status
    if args.text:
        print(brief.text)
    else:
        _print_json(brief.to_json())
    if observe.current.get():
        observe.note_yield(text_delivered=bool(brief.text))
    return 0


def _cmd_show_briefs(_args: argparse.Namespace) -> int:
    briefs = PriorBriefLibrary.default().list_briefs()
    _print_json(
        {
            "count": len(briefs),
            "briefs": [brief.to_json(include_text=False) for brief in briefs],
        }
    )
    return 0


def _cmd_brief_library_db(_args: argparse.Namespace) -> int:
    print(PriorBriefLibrary.default().path)
    return 0


def _cmd_show_research_sets(_args: argparse.Namespace) -> int:
    library = CaseLibrary.default()
    research_sets = library.list_research_sets()
    if not research_sets:
        print("No saved research sets.")
        return 0
    for research_set in research_sets:
        print(
            f"{research_set.name} | id {research_set.set_id} | "
            f"{research_set.item_count} Research Cache items "
            f"({research_set.case_count} cases, {research_set.statute_count} statutes, "
            f"{research_set.rule_count} rules, {research_set.prior_brief_count} prior briefs, "
            f"{research_set.agent_answer_count} saved answers) "
            f"| updated {research_set.updated_at}"
        )
    return 0


def _cmd_save_research_set(args: argparse.Namespace) -> int:
    library = CaseLibrary.default()
    cache = JsonCache.default()
    research_set = library.save_research_set(args.name, cache, replace=args.replace)
    print(f"Saved research set: {research_set.name} ({research_set.item_count} Research Cache items)")
    return 0


def _cmd_load_research_set(args: argparse.Namespace) -> int:
    library = CaseLibrary.default()
    cache = JsonCache.default()
    research_set = library.load_research_set_into_cache(args.name_or_id, cache)
    print(f"Loaded research set: {research_set.name} ({research_set.item_count} Research Cache items)")
    return 0


def _cmd_cache_dir(_args: argparse.Namespace) -> int:
    print(JsonCache.default().root)
    return 0


def _cmd_library_db(_args: argparse.Namespace) -> int:
    print(CaseLibrary.default().path)
    return 0


def _print_prune_candidate(candidate: LibraryPruneCandidate) -> None:
    citation = candidate.official_citation or candidate.citation_text
    citation_part = f" | {citation}" if citation else ""
    reason_part = f" | {candidate.reason}" if candidate.reason else ""
    print(
        f"{candidate.title}{citation_part} | cluster {candidate.cluster_id} "
        f"| {candidate.opinion_count} opinion(s) | {candidate.marker_count} marker(s)"
        f"{reason_part}"
    )


def _cmd_prune_library(args: argparse.Namespace) -> int:
    library = CaseLibrary.default()
    if args.missing_citation:
        if args.apply:
            result = library.prune_missing_official_citations(create_backup=True)
            print(
                f"Pruned {len(result.pruned)} uncited library case(s) and "
                f"{result.removed_attached_opinion_count} attached opinion(s); "
                f"kept {result.kept_count} officially cited case(s)."
            )
            print(
                f"Removed {result.removed_orphan_opinion_count} orphan opinion(s), "
                f"{result.removed_orphan_marker_count} orphan page marker(s), and "
                f"{len(result.removed_research_sets)} invalid Research Set(s)."
            )
            print(
                f"Rewrote or removed {result.rewritten_lookup_result_count} "
                "durable lookup result(s)."
            )
            print(
                f"Reparented {result.reparented_opinion_count} opinion(s) and "
                f"repaired {result.repaired_case_reference_count} case opinion list(s)."
            )
            if result.backup_path is not None:
                print(f"Backup: {result.backup_path}")
            return 0
        audit = library.missing_official_citation_audit()
        _print_missing_citation_audit(audit)
        return 0
    if args.apply:
        result = library.prune_ineligible_official_pagination(create_backup=True)
        print(
            f"Pruned {len(result.pruned)} ineligible library case(s); "
            f"kept {result.kept_count} eligible case(s)."
        )
        if result.backup_path is not None:
            print(f"Backup: {result.backup_path}")
        return 0
    candidates = library.official_pagination_audit()
    ineligible = [candidate for candidate in candidates if not candidate.eligible]
    print(
        f"Dry run: {len(ineligible)} ineligible library case(s); "
        f"{len(candidates) - len(ineligible)} eligible case(s)."
    )
    for candidate in ineligible:
        _print_prune_candidate(candidate)
    return 0


def _print_missing_citation_audit(audit: MissingCitationAudit) -> None:
    print(
        f"Dry run: {len(audit.cases)} library case(s) lack an official California "
        f"reporter citation; {audit.retained_case_count} cited case(s) retained."
    )
    print(
        f"Would remove {audit.attached_opinion_count} attached opinion(s), "
        f"{audit.orphan_opinion_count} orphan opinion(s), "
        f"{audit.orphan_marker_count} orphan page marker(s), and "
        f"{len(audit.invalid_research_sets)} invalid Research Set(s)."
    )
    print(
        f"Would rewrite or remove {audit.lookup_result_count} durable lookup result(s)."
    )
    print(
        f"Would reparent {audit.reparented_opinion_count} opinion(s) and repair "
        f"{audit.repaired_case_reference_count} case opinion list(s)."
    )
    for research_set in audit.invalid_research_sets:
        titles = "; ".join(research_set.uncited_case_titles)
        print(f"Research Set: {research_set.name} | invalid case payloads: {titles}")
    for candidate in audit.cases:
        _print_prune_candidate(candidate)


def _cmd_setup_browser_recovery(args: argparse.Namespace) -> int:
    from .browser_recovery_setup import check, print_report, setup

    if args.json and not args.check:
        print("--json requires --check.", file=sys.stderr)
        return 2
    report = check() if args.check else setup()
    if args.json:
        _print_json(report)
    else:
        print_report(report)
    return 0 if report["status"] == "ready" else 1


def _cmd_doctor(args: argparse.Namespace) -> int:
    from .diagnostics import report, format_report
    value = report(agent_check=args.agent_check, connectivity=args.connectivity)
    if args.json:
        _print_json(value)
    else:
        print(format_report(value))
    # Optional capabilities never make core diagnostics fail as one unit.
    return 0 if value["capabilities"]["core_gui"]["status"] == "ready" else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="open-law-lens")
    parser.add_argument(
        "--list-cli-commands",
        action="store_true",
        help="print available CLI authority commands and examples",
    )
    subparsers = parser.add_subparsers(dest="command")

    doctor = subparsers.add_parser("doctor", help="report redacted per-capability readiness (no network by default)")
    doctor.add_argument("--json", action="store_true", help="machine-readable report")
    doctor.add_argument("--agent-check", action="store_true", help="explicit offline Pi authorization check; no model calls")
    doctor.add_argument("--connectivity", action="store_true", help="explicit CourtListener connectivity request")
    doctor.set_defaults(func=_cmd_doctor)
    browser_setup = subparsers.add_parser("setup-browser-recovery", help="check or explicitly set up local Scholar browser recovery")
    browser_setup.add_argument("--check", action="store_true", help="report local prerequisites without making changes")
    browser_setup.add_argument("--json", action="store_true", help="with --check, print only a redacted JSON report")
    browser_setup.set_defaults(func=_cmd_setup_browser_recovery)

    app_parser = subparsers.add_parser("app", help="launch the GTK app")
    app_parser.add_argument(
        "--open-authority",
        help=argparse.SUPPRESS,
    )
    app_parser.add_argument("--argument-analysis", choices=tuple(VARIANTS), help=f"open {FEATURE_LABEL} for a filing type")
    app_parser.add_argument("--brief-prep", choices=tuple(LEGACY_SELECTORS), help=argparse.SUPPRESS)
    app_parser.add_argument("--case-dir", help="absolute case folder for --argument-analysis")
    app_parser.set_defaults(func=_cmd_app)

    lookup_parser = subparsers.add_parser("lookup-citation", help="look up a case citation")
    lookup_parser.add_argument("citation")
    lookup_parser.add_argument("--refresh", action="store_true", help="bypass cached lookup data")
    lookup_parser.add_argument("--text", action="store_true", help="print first matching opinion text")
    lookup_parser.set_defaults(func=_cmd_lookup)

    extract_parser = subparsers.add_parser(
        "extract", help="detect and extract an authority (selected cases can recover in Lens research)",
    )
    extract_parser.add_argument("value")
    extract_parser.add_argument("--refresh", action="store_true", help="bypass saved lookup data where possible")
    extract_parser.add_argument("--text", action="store_true", help="print raw authority text")
    extract_parser.set_defaults(func=_cmd_extract)

    extract_case_parser = subparsers.add_parser(
        "extract-case",
        help="extract a case and resolve official reporter pagination when available",
    )
    extract_case_parser.add_argument("value", nargs="?")
    extract_case_parser.add_argument("--cluster-id", help="extract a CourtListener case cluster by ID")
    extract_case_parser.add_argument(
        "--refresh",
        action="store_true",
        help="bypass saved lookup and 24-hour official-copy discovery outcomes",
    )
    recovery_mode = extract_case_parser.add_mutually_exclusive_group()
    recovery_mode.add_argument(
        "--recover-official",
        action="store_true",
        help="allow one Scholar recovery if the case lacks official pagination (automatic in Lens research)",
    )
    recovery_mode.add_argument(
        "--baseline-only",
        action="store_true",
        help="only check Library, CourtListener, and applicable slip opinions; safe for parallel checks",
    )
    extract_case_parser.add_argument(
        "--progress",
        action="store_true",
        help="report recovery stage progress to stderr",
    )
    def recovery_timeout(value: str) -> float:
        seconds = float(value)
        if not math.isfinite(seconds) or seconds <= 0:
            raise argparse.ArgumentTypeError("Recovery timeout must be a positive finite number.")
        return seconds

    extract_case_parser.add_argument(
        "--timeout",
        type=recovery_timeout,
        default=None,
        help="recovery timeout in seconds (at most 120 in Lens research)",
    )
    extract_case_output = extract_case_parser.add_mutually_exclusive_group()
    extract_case_output.add_argument("--text", action="store_true", help="print raw case text")
    extract_case_output.add_argument(
        "--find",
        action="append",
        metavar="QUERY",
        help="return bounded verified passages matching QUERY instead of full text; repeatable",
    )
    extract_case_output.add_argument(
        "--output-dir", metavar="ABSOLUTE_NEW_DIRECTORY",
        help="export full source as lossless private bounded text parts",
    )
    extract_case_parser.set_defaults(func=_cmd_extract_case)

    slip_parser = subparsers.add_parser(
        "extract-slip-opinion",
        help="download and extract a California Courts slip opinion PDF",
    )
    slip_parser.add_argument("value", nargs="?", help="California appellate case number, e.g. A173218")
    slip_parser.add_argument("--cluster-id", help="extract by CourtListener case cluster")
    slip_parser.add_argument("--refresh", action="store_true", help="re-download the cached slip opinion PDF")
    slip_parser.add_argument(
        "--force",
        action="store_true",
        help="allow cluster lookup even when the opinion is outside the recent published fallback window",
    )
    slip_parser.add_argument(
        "--max-age-days",
        type=int,
        default=DEFAULT_SLIP_OPINION_MAX_AGE_DAYS,
        help="maximum age for cluster-based slip fallback eligibility",
    )
    slip_parser.add_argument("--text", action="store_true", help="print extracted slip opinion text")
    slip_parser.set_defaults(func=_cmd_extract_slip_opinion)

    case_search_parser = subparsers.add_parser("case-search", help="search California case law")
    case_search_parser.add_argument("query", nargs="?", help="CourtListener case-search query")
    case_search_parser.add_argument("--compact", action="store_true", help="bound snippets to 1,200 characters in complete JSON")
    case_search_parser.add_argument("--semantic", action="store_true", help="request CourtListener semantic search")
    case_search_parser.add_argument(
        "--include-unpublished",
        action="store_true",
        help="include unpublished search results",
    )
    case_search_parser.add_argument(
        "--limit",
        type=int,
        default=10,
        help="maximum results to request, from 1 to 25",
    )
    case_search_parser.add_argument("--next", help="load a CourtListener next results URL")
    case_search_parser.add_argument(
        "--court",
        action="append",
        help="restrict to a CourtListener court ID; repeat for multiple courts",
    )
    case_search_parser.add_argument(
        "--all-courts",
        action="store_true",
        help="do not apply the default California court filter",
    )
    case_search_parser.set_defaults(func=_cmd_case_search)

    citing_cases_parser = subparsers.add_parser(
        "published-citing-cases",
        help="list ranked published citing cases from the first cited-by page",
    )
    citing_cases_parser.add_argument("--cluster-id", required=True, help="target CourtListener cluster id")
    citing_cases_parser.add_argument(
        "--limit",
        type=int,
        default=10,
        help="maximum published citing cases to return",
    )
    citing_cases_parser.add_argument(
        "--page-size",
        type=int,
        default=25,
        help="cited-by page size to request",
    )
    citing_cases_parser.add_argument("--refresh", action="store_true", help="bypass cached cluster data")
    citing_cases_parser.add_argument("--json", action="store_true", help="accepted for compatibility")
    citing_cases_parser.set_defaults(func=_cmd_published_citing_cases)

    extract_statute_parser = subparsers.add_parser("extract-statute", help="extract a California statute")
    extract_statute_parser.add_argument("value")
    extract_statute_parser.add_argument("--refresh", action="store_true", help="accepted for compatibility")
    extract_statute_parser.add_argument("--text", action="store_true", help="print raw statute text")
    extract_statute_parser.set_defaults(func=_cmd_extract_statute)

    extract_rule_parser = subparsers.add_parser("extract-rule", help="extract a California Rule of Court")
    extract_rule_parser.add_argument("value")
    extract_rule_parser.add_argument("--refresh", action="store_true", help="accepted for compatibility")
    extract_rule_parser.add_argument("--text", action="store_true", help="print raw rule text")
    extract_rule_parser.set_defaults(func=_cmd_extract_rule)

    open_parser = subparsers.add_parser("open", help="open an authority in the GTK app")
    open_parser.add_argument("value")
    open_parser.set_defaults(func=_cmd_open)

    open_selected_parser = subparsers.add_parser(
        "open-selected",
        help="open the authority from OS selection or clipboard in the GTK app",
    )
    open_selected_parser.set_defaults(func=_cmd_open_selected)

    open_scholar_parser = subparsers.add_parser(
        "open-scholar-browser",
        help="open Google Scholar case law in the default HTTPS browser",
    )
    open_scholar_parser.add_argument(
        "citation",
        help="official reporter citation (California or U.S. Supreme Court) or a case query",
    )
    open_scholar_parser.set_defaults(func=_cmd_open_scholar_browser)

    import_scholar_parser = subparsers.add_parser(
        "import-scholar-clipboard",
        help="validate and import a copied Google Scholar opinion from the clipboard",
    )
    import_scholar_parser.add_argument(
        "--citation",
        help="exact official reporter citation (California or U.S. Supreme Court); omit for an identity-only import with --cluster-id",
    )
    import_scholar_parser.add_argument(
        "--source-url",
        required=True,
        help="https scholar.google.com/scholar_case URL of the opinion",
    )
    import_scholar_parser.add_argument("--case-name", help="optional expected case name")
    import_scholar_parser.add_argument(
        "--cluster-id", help="optional existing CourtListener cluster identity"
    )
    import_scholar_parser.set_defaults(func=_cmd_import_scholar_clipboard)

    recover_scholar_parser = subparsers.add_parser(
        "recover-scholar",
        help="perform one deterministic default-browser Google Scholar recovery for diagnostics",
    )
    recover_scholar_parser.add_argument("value", help="Scholar search query, e.g. '11 Cal.5th 614'")
    recover_scholar_parser.add_argument("--citation", help="expected official reporter citation (California or U.S. Supreme Court)")
    recover_scholar_parser.add_argument("--case-name", help="expected case name")
    recover_scholar_parser.add_argument("--cluster-id", help="optional existing CourtListener cluster identity")
    recover_scholar_parser.add_argument("--progress", action="store_true", help="report stage progress to stderr")
    recover_scholar_parser.add_argument("--timeout", type=float, default=None, help="recovery timeout in seconds")
    recover_scholar_parser.set_defaults(func=_cmd_recover_scholar)

    commands_parser = subparsers.add_parser("commands", help="list available CLI authority commands")
    commands_parser.set_defaults(func=_cmd_commands)

    statute_parser = subparsers.add_parser("lookup-statute", help="look up a California statute")
    statute_parser.add_argument("citation")
    statute_parser.add_argument("--refresh", action="store_true", help="accepted for compatibility")
    statute_parser.add_argument("--text", action="store_true", help="print statute text")
    statute_parser.set_defaults(func=_cmd_lookup_statute)

    rule_parser = subparsers.add_parser("lookup-rule", help="look up a California Rule of Court")
    rule_parser.add_argument("citation")
    rule_parser.add_argument("--refresh", action="store_true", help="accepted for compatibility")
    rule_parser.add_argument("--text", action="store_true", help="print rule text")
    rule_parser.set_defaults(func=_cmd_lookup_rule)

    library_parser = subparsers.add_parser("show-library", help="list saved library authorities")
    library_parser.set_defaults(func=_cmd_show_library)

    cache_parser = subparsers.add_parser("show-cache", help="list Research Cache authorities")
    cache_parser.set_defaults(func=_cmd_show_cache)

    clear_cache_parser = subparsers.add_parser("clear-cache", help="delete Research Cache data")
    clear_cache_parser.set_defaults(func=_cmd_clear_cache)

    update_briefs_parser = subparsers.add_parser(
        "update-brief-library",
        help="incrementally update the prior brief text index",
    )
    update_briefs_parser.set_defaults(func=_cmd_update_brief_library)

    search_briefs_parser = subparsers.add_parser(
        "search-briefs",
        help="search indexed prior briefs",
        description=(
            "Search indexed prior briefs. JSON has_more reports additional matches "
            "for this query only; false does not establish exhaustive relevance coverage."
        ),
    )
    search_briefs_parser.add_argument("query")
    search_briefs_parser.add_argument(
        "--match",
        choices=("all", "any", "phrase"),
        default="all",
        help="how query terms must match",
    )
    search_briefs_parser.add_argument(
        "--sort",
        choices=("relevance", "newest"),
        default="relevance",
        help="result ordering",
    )
    search_briefs_parser.add_argument(
        "--limit", type=int, default=20, help="maximum results, clamped to 1–100",
    )
    search_briefs_parser.set_defaults(func=_cmd_search_briefs)

    extract_brief_parser = subparsers.add_parser(
        "extract-brief",
        help="extract an indexed prior brief by ID",
    )
    extract_brief_parser.add_argument("brief_id")
    extract_brief_output = extract_brief_parser.add_mutually_exclusive_group()
    extract_brief_output.add_argument("--text", action="store_true")
    extract_brief_output.add_argument(
        "--output-dir", metavar="ABSOLUTE_NEW_DIRECTORY",
        help="export full source as lossless private bounded text parts",
    )
    extract_brief_parser.set_defaults(func=_cmd_extract_brief)

    show_briefs_parser = subparsers.add_parser(
        "show-briefs",
        help="list indexed prior briefs",
    )
    show_briefs_parser.set_defaults(func=_cmd_show_briefs)

    brief_library_db_parser = subparsers.add_parser(
        "brief-library-db",
        help="print the prior brief database path",
    )
    brief_library_db_parser.set_defaults(func=_cmd_brief_library_db)

    show_research_sets_parser = subparsers.add_parser(
        "show-research-sets",
        help="list saved named Research Cache sets",
    )
    show_research_sets_parser.set_defaults(func=_cmd_show_research_sets)

    save_research_set_parser = subparsers.add_parser(
        "save-research-set",
        help="save the current Research Cache as a named set",
    )
    save_research_set_parser.add_argument("name")
    save_research_set_parser.add_argument(
        "--replace",
        action="store_true",
        help="replace an existing research set with the same name",
    )
    save_research_set_parser.set_defaults(func=_cmd_save_research_set)

    load_research_set_parser = subparsers.add_parser(
        "load-research-set",
        help="replace the Research Cache with a saved research set",
    )
    load_research_set_parser.add_argument("name_or_id")
    load_research_set_parser.set_defaults(func=_cmd_load_research_set)

    cache_dir_parser = subparsers.add_parser("cache-dir", help="print the cache directory")
    cache_dir_parser.set_defaults(func=_cmd_cache_dir)

    library_db_parser = subparsers.add_parser("library-db", help="print the library database path")
    library_db_parser.set_defaults(func=_cmd_library_db)

    prune_library_parser = subparsers.add_parser(
        "prune-library",
        help="remove durable library cases that lack official reporter pagination",
    )
    prune_library_parser.add_argument(
        "--missing-citation",
        action="store_true",
        help="audit or remove only content without an official reporter citation",
    )
    prune_library_mode = prune_library_parser.add_mutually_exclusive_group()
    prune_library_mode.add_argument(
        "--dry-run",
        action="store_true",
        help="list ineligible library cases without changing the database",
    )
    prune_library_mode.add_argument(
        "--apply",
        action="store_true",
        help="back up the database and remove ineligible library cases",
    )
    prune_library_parser.set_defaults(func=_cmd_prune_library)
    return parser


def main(argv: list[str] | None = None) -> int:
    if standalone():
        os.umask(0o077)
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.list_cli_commands:
        print(build_cli_commands_text(), end="")
        return 0
    if not hasattr(args, "func"):
        parser.print_help()
        return 2
    if args.command == "setup-browser-recovery":
        return _cmd_setup_browser_recovery(args)
    observation = observe.begin(args.command)
    if observation is None:
        return _dispatch_cli(args)
    token = observe.current.set(observation)
    code = None
    try:
        code = _dispatch_cli(args)
        return code
    finally:
        observe.current.reset(token)
        observation.finish(code)


def _dispatch_cli(args: argparse.Namespace) -> int:
    if getattr(args, "output_dir", None) is not None:
        from .source_artifacts import validate_destination

        try:
            validate_destination(args.output_dir, os.environ.get("OPEN_LAW_LENS_AGENT_WORKSPACE") or None)
        except ValueError as exc:
            _print_json({"ok": False, "export_status": "failed", "error": str(exc)})
            return 1
    previous_cache_dir = os.environ.get("OPEN_LAW_LENS_CACHE_DIR")
    isolated = pi_cli_cache_isolation_path(getattr(args, "command", ""), os.environ)
    if isolated:
        try:
            if standalone():
                from .paths import runtime_root
                runtime_root(create=True)
            os.makedirs(isolated, mode=0o700, exist_ok=True)
            os.chmod(isolated, 0o700)
            os.environ["OPEN_LAW_LENS_CACHE_DIR"] = isolated
        except OSError:
            print("Unable to create a private research workspace. Check XDG_RUNTIME_DIR permissions.", file=sys.stderr)
            return 1
    try:
        return int(args.func(args))
    except (CourtListenerError, LegInfoError, CaliforniaRulesError, SlipOpinionError, ValueError, RuntimeError) as exc:
        if getattr(args, "output_dir", None):
            _print_json({"ok": False, "export_status": "failed", "error": str(exc)})
        else:
            print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:
        if not getattr(args, "output_dir", None):
            raise
        _print_json({"ok": False, "export_status": "failed", "error": str(exc)})
        return 1
    finally:
        if isolated:
            if previous_cache_dir is None:
                os.environ.pop("OPEN_LAW_LENS_CACHE_DIR", None)
            else:
                os.environ["OPEN_LAW_LENS_CACHE_DIR"] = previous_cache_dir
