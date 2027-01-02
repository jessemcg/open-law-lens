from __future__ import annotations

import os
import re
import select
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from .cache import cluster_id_from_cluster
from .case_titles import normalize_case_title
from .external_import import (
    imported_case_name_from_text,
    normalize_official_citation,
    validated_import_official_citation,
)
from .import_text import clean_imported_opinion_text, normalize_external_reporter_markers
from .official_import import OfficialImportResult, persist_official_opinion
from .quality import official_pagination_quality
from .scholar_search import SCHOLAR_NETLOC, build_scholar_search_url
from .library import opinion_display_text
from .storage import SOURCE_PROVIDER_GOOGLE_SCHOLAR

CLIPBOARD_MAX_BYTES = 8 * 1024 * 1024
CLIPBOARD_COMMAND_TIMEOUT_SECONDS = 10
BROWSER_LAUNCH_TIMEOUT_SECONDS = 15

# Run Gio in a short-lived child with detached standard streams. A browser
# started by Gio inherits these descriptors and intentionally outlives the CLI;
# inheriting the CLI's pipes would hold json.load()/communicate() open forever.
# Do not redirect this process's descriptors: the GTK caller is multithreaded.
_BROWSER_LAUNCH_CODE = """\
import sys
import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio
raise SystemExit(0 if Gio.AppInfo.launch_default_for_uri(sys.argv[1], None) else 1)
"""

# A qualifying officially paginated opinion must embed at least one reporter
# page marker in the expected series. This mirrors the floor enforced by
# `official_pagination_quality`, which requires plausible embedded markers;
# it is our explicit "minimum marker count" gate for clipboard imports.
MIN_OFFICIAL_PAGINATION_MARKERS = 1

SCHOLAR_CASE_PATH_PREFIX = "/scholar_case"


class ScholarBrowserError(RuntimeError):
    """Base error for default-browser Scholar recovery."""


class ScholarSourceUrlError(ScholarBrowserError):
    """The supplied source URL is not a Scholar case URL."""


@dataclass(frozen=True)
class ScholarBrowserLaunch:
    citation: str
    scholar_url: str
    handler_name: str
    handler_desktop_id: str


@dataclass(frozen=True)
class ScholarClipboardImport:
    case_name: str
    official_citation: str
    cluster_id: str
    opinion_id: str
    marker_count: int
    eligible: bool
    reason: str = ""


def require_official_citation(citation: str) -> str:
    normalized = normalize_official_citation(citation or "")
    if not normalized:
        raise ScholarBrowserError(
            "An official reporter citation is required (e.g. '11 Cal.5th 614' or '499 U.S. 279')."
        )
    return normalized


def validate_scholar_source_url(url: str) -> str:
    candidate = (url or "").strip()
    if not candidate:
        raise ScholarSourceUrlError("A Scholar case URL is required.")
    parsed = urlparse(candidate)
    if parsed.scheme != "https":
        raise ScholarSourceUrlError("Scholar import requires an HTTPS URL.")
    host = (parsed.hostname or "").casefold()
    if host != SCHOLAR_NETLOC and not host.endswith("." + SCHOLAR_NETLOC):
        raise ScholarSourceUrlError("Scholar import requires a scholar.google.com URL.")
    if not parsed.path.startswith(SCHOLAR_CASE_PATH_PREFIX):
        raise ScholarSourceUrlError("Scholar import requires a /scholar_case URL.")
    if parsed.username is not None or parsed.password is not None:
        raise ScholarSourceUrlError("Scholar URLs containing credentials are not allowed.")
    return parsed._replace(fragment="").geturl()


def require_scholar_query(query: str) -> str:
    clean = re.sub(r"\s+", " ", query or "").strip()
    if not clean:
        raise ScholarBrowserError("A Scholar search query is required.")
    return clean


def build_scholar_case_search_url(query: str) -> str:
    """Return the case-law Scholar search URL for a nonempty case query.

    A normalized official citation is used when one is present;
    otherwise the supplied case query is used verbatim. This supports both the
    exact-citation and recent-slip identity recovery queries.
    """
    clean = require_scholar_query(query)
    normalized = normalize_official_citation(clean)
    return build_scholar_search_url(normalized or clean)


def resolve_default_https_handler() -> tuple[str, str]:
    """Return ``(name, desktop_id)`` for the current default HTTPS handler.

    This intentionally resolves the handler at call time so a user changing
    their default browser is respected without restarting anything. No browser,
    application ID, executable, or profile name is hardcoded.
    """
    try:
        import gi

        gi.require_version("Gio", "2.0")
        from gi.repository import Gio
    except (ImportError, ValueError) as exc:
        raise ScholarBrowserError(
            "PyGObject/Gio is unavailable; cannot resolve the default browser."
        ) from exc
    handler = Gio.AppInfo.get_default_for_uri_scheme("https")
    if handler is None:
        raise ScholarBrowserError("No default handler is registered for https:// URIs.")
    name = str(handler.get_name() or "").strip()
    desktop_id = str(handler.get_id() or "").strip()
    if not name and not desktop_id:
        raise ScholarBrowserError("The default https handler exposed no usable identity.")
    return name, desktop_id


def launch_scholar_url(url: str) -> tuple[str, str]:
    """Launch *url* with the current default HTTPS handler via Gio.

    Returns ``(handler_name, handler_desktop_id)``. The URL must be the
    case-law Scholar search URL we built. This is the only launch path and
    never targets a browser by executable or application ID.
    """
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise ScholarBrowserError("Scholar launch requires an HTTPS URL.")
    host = (parsed.hostname or "").casefold()
    if host != SCHOLAR_NETLOC and not host.endswith("." + SCHOLAR_NETLOC):
        raise ScholarBrowserError("Scholar launch requires a scholar.google.com URL.")
    return launch_default_https_url(url)


def launch_default_https_url(url: str) -> tuple[str, str]:
    """Bounded Gio launch shared by validated official-source recovery callers.

    Callers restrict the destination to their own source and authority identity.
    No browser executable, profile or application ID is hardcoded.
    """
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ScholarBrowserError("Default-browser launch requires an HTTPS URL.")
    name, desktop_id = resolve_default_https_handler()
    try:
        subprocess.run(
            [sys.executable, "-c", _BROWSER_LAUNCH_CODE, url],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            timeout=BROWSER_LAUNCH_TIMEOUT_SECONDS,
            check=True,
        )
    except subprocess.TimeoutExpired as exc:
        raise ScholarBrowserError("Default-browser launch timed out.") from exc
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ScholarBrowserError(
            "The default https handler could not launch the requested URL."
        ) from exc
    return name, desktop_id


def _read_command_capped(command: tuple[str, ...], max_bytes: int) -> str | None:
    """Read command output with a bounded streaming read and total deadline.

    The pipe is consumed through readiness-selected reads bounded by
    ``CLIPBOARD_COMMAND_TIMEOUT_SECONDS`` so a stalled clipboard reader is
    killed at the deadline instead of blocking forever before the process
    timeout would apply. The ``max_bytes`` cap is preserved; oversize content
    raises :class:`ScholarBrowserError`.
    """
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    chunks: list[bytes] = []
    total = 0
    oversize = False
    stalled = False
    assert process.stdout is not None
    fd = process.stdout.fileno()
    deadline = time.monotonic() + CLIPBOARD_COMMAND_TIMEOUT_SECONDS
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                stalled = True
                break
            ready, _, _ = select.select([fd], [], [], min(remaining, 0.25))
            if ready:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    oversize = True
                    break
                chunks.append(chunk)
            elif process.poll() is not None:
                # The process exited; the pipe reports EOF on the next
                # readiness check once any final buffered output is drained.
                continue
    finally:
        if process.stdout is not None:
            process.stdout.close()
        try:
            process.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    if oversize:
        raise ScholarBrowserError(
            f"Clipboard content exceeds the {max_bytes // (1024 * 1024)} MiB limit."
        )
    if stalled or process.returncode != 0:
        return None
    text = b"".join(chunks).decode("utf-8", errors="replace").strip()
    return text or None


def read_regular_clipboard(max_bytes: int = CLIPBOARD_MAX_BYTES) -> str:
    """Read only the regular clipboard, preferring ``wl-paste``.

    The primary X/Wayland selection is deliberately excluded so a stray
    selection never masquerades as the chosen Scholar opinion. The content is
    never logged or printed by this module.
    """
    commands: tuple[tuple[str, ...], ...] = (
        ("wl-paste", "--no-newline"),
        ("xclip", "-o", "-selection", "clipboard"),
        ("xsel", "--output", "--clipboard"),
    )
    available = False
    for command in commands:
        if shutil.which(command[0]) is None:
            continue
        available = True
        try:
            text = _read_command_capped(command, max_bytes)
        except ScholarBrowserError:
            raise
        except Exception:
            continue
        if text:
            return text
    if not available:
        raise ScholarBrowserError(
            "No supported clipboard utility was found. Install wl-paste, xclip, or xsel."
        )
    raise ScholarBrowserError("No text was available from the regular clipboard.")


def _provisional_cluster_for_quality(
    *,
    citation: str,
    cleaned_text: str,
    case_name: str,
    existing_cluster: dict[str, Any] | None,
) -> dict[str, Any]:
    from .external_import import build_external_import_cluster
    from .citation_model import official_citation_dict_from_text

    if existing_cluster is not None and cluster_id_from_cluster(existing_cluster):
        provisional = dict(existing_cluster)
        provisional["official_citation"] = citation
        parsed = official_citation_dict_from_text(citation)
        citations = existing_cluster.get("citations")
        if parsed is not None and (
            not isinstance(citations, list)
            or not any(
                isinstance(item, dict)
                and normalize_official_citation(
                    f"{item.get('volume', '')} {item.get('reporter', '')} {item.get('page', '')}"
                )
                == citation
                for item in citations
            )
        ):
            provisional["citations"] = [
                parsed,
                *(citations if isinstance(citations, list) else []),
            ]
        return provisional
    return build_external_import_cluster(
        case_name=case_name or imported_case_name_from_text(cleaned_text),
        official_citation=citation,
        imported_text=cleaned_text,
        source_url="",
    )


def _identity_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", normalize_case_title(value).casefold()).strip()


def _cluster_docket(cluster: dict[str, Any]) -> str:
    direct = str(cluster.get("docket_number") or "").strip()
    if direct:
        return direct
    docket = cluster.get("docket")
    return str(docket.get("docket_number") or "").strip() if isinstance(docket, dict) else ""


def _corroborate_identity(
    cluster: dict[str, Any], front: str, docket_number: str = ""
) -> None:
    """Require a matching normalized title plus docket or filing-year evidence."""
    expected_name = _identity_name(str(cluster.get("case_name") or cluster.get("case_name_full") or ""))
    found_name = _identity_name(imported_case_name_from_text(front))
    if not expected_name or not found_name or expected_name != found_name:
        raise ScholarBrowserError("Clipboard case name does not match the requested case.")
    docket = _cluster_docket(cluster) or re.sub(r"\s+", " ", docket_number or "").strip()
    docket_match = bool(
        docket and re.search(rf"(?<![A-Z0-9]){re.escape(docket)}(?![A-Z0-9])", front, re.IGNORECASE)
    )
    filed = str(cluster.get("date_filed") or "").strip()
    year = filed[:4] if re.fullmatch(r"\d{4}.*", filed) else ""
    date_match = bool(year and re.search(rf"\b{re.escape(year)}\b", front))
    if not (docket_match or date_match):
        raise ScholarBrowserError(
            "Clipboard does not match the requested docket number or filing year."
        )


def _derived_identity_citation(
    cluster: dict[str, Any], front: str, discovered_citation: str = "", docket_number: str = ""
) -> str:
    """Derive the official citation from copied Scholar text for an identity-only
    recent slip, and corroborate the case identity before accepting it.

    When the deterministic recovery selected a result whose primary metadata
    carried an official citation, the copied opinion's derived citation must
    equal that selected citation — a clipboard naming a different reporter
    citation is rejected before any Library or Research Cache write. The
    enriched docket (when one was derived from already-fetched metadata) is
    corroborated against the copied text even when the CourtListener cluster
    itself carries no docket number."""
    citation = normalize_official_citation(front)
    if not citation:
        raise ScholarBrowserError("Clipboard text has no official reporter citation.")
    _corroborate_identity(cluster, front, docket_number)
    discovered = normalize_official_citation(discovered_citation or "")
    if discovered and citation != discovered:
        raise ScholarBrowserError(
            "Clipboard text does not match the official citation selected from "
            "the Scholar result."
        )
    return citation


def import_scholar_text(
    client: Any,
    *,
    citation: str,
    source_url: str,
    clipboard_text: str,
    case_name: str = "",
    existing_cluster: dict[str, Any] | None = None,
    discovered_citation: str = "",
    docket_number: str = "",
) -> ScholarClipboardImport:
    """Validate and persist a copied Scholar opinion through the shared service.

    This is the shared persistence path for Zen Companion and manual Scholar imports.
    It supports either an exact expected official citation, or an identity-only
    recent-slip query (empty ``citation`` plus an existing CourtListener
    cluster) whose citation is derived from the copied text and corroborated by
    matching title plus docket or filing year. When the browser recovery
    selected a result whose primary metadata carried an official citation
    (``discovered_citation``), the copied opinion's derived citation must equal
    it, and the supplied ``docket_number`` (the citation-less identity derived
    from already-fetched metadata) is corroborated against the copied text. It cleans browser/account chrome, requires a qualifying officially
    paginated opinion, and then persists via ``persist_official_opinion``. On
    any validation failure it raises without mutating the Library or Research
    Cache.
    """
    from .zen_recovery import CompanionText
    if not clipboard_text or not clipboard_text.strip():
        raise ScholarBrowserError("Clipboard content was empty.")

    clean_url = validate_scholar_source_url(source_url)

    cleaned = clean_imported_opinion_text(clipboard_text)
    if not cleaned:
        raise ScholarBrowserError("Clipboard content was empty after cleanup.")

    if not citation.strip():
        if existing_cluster is None or not cluster_id_from_cluster(existing_cluster):
            raise ScholarBrowserError(
                "An identity-only Scholar import requires an existing CourtListener cluster."
            )
        normalized = _derived_identity_citation(
            existing_cluster, cleaned, discovered_citation, docket_number
        )
    else:
        normalized = require_official_citation(citation)
        # Require the document to match the requested citation, not merely to
        # contain a similar one.
        try:
            validated = validated_import_official_citation(normalized, cleaned)
        except ValueError as exc:
            raise ScholarBrowserError(
                "Clipboard text does not match the requested official citation."
            ) from exc
        if not validated or validated != normalized:
            raise ScholarBrowserError(
                "Clipboard text does not match the requested official citation."
            )
        discovered = normalize_official_citation(discovered_citation or "")
        if discovered and discovered != normalized:
            raise ScholarBrowserError(
                "Clipboard text does not match the citation selected from the "
                "Scholar result."
            )

    normalized_text = normalize_external_reporter_markers(cleaned, normalized)

    provisional = _provisional_cluster_for_quality(
        citation=normalized,
        cleaned_text=cleaned,
        case_name=case_name,
        existing_cluster=existing_cluster,
    )
    display = opinion_display_text({"plain_text": normalized_text})
    quality = official_pagination_quality(provisional, [display])
    if not quality.eligible or quality.marker_count < MIN_OFFICIAL_PAGINATION_MARKERS:
        raise ScholarBrowserError(
            quality.reason or "Clipboard text has no qualifying official reporter pagination."
        )

    result: OfficialImportResult = persist_official_opinion(
        client,
        case_name=case_name,
        official_citation=normalized,
        imported_text=normalized_text,
        source_url=clean_url,
        existing_cluster=existing_cluster,
        source_provider=SOURCE_PROVIDER_GOOGLE_SCHOLAR,
        retrieval_mode="zen_companion" if isinstance(clipboard_text, CompanionText) else "browser_clipboard",
    )

    resolved_name = (
        str(result.cluster.get("case_name") or result.cluster.get("case_name_full") or "").strip()
        or (case_name or "").strip()
        or imported_case_name_from_text(cleaned)
        or normalized
    )
    return ScholarClipboardImport(
        case_name=resolved_name,
        official_citation=normalized,
        cluster_id=cluster_id_from_cluster(result.cluster),
        opinion_id=str(result.opinion.get("id") or ""),
        marker_count=result.quality.marker_count,
        eligible=result.quality.eligible,
        reason=result.quality.reason,
    )


def scholar_launch_to_json(launch: ScholarBrowserLaunch) -> dict[str, Any]:
    return {
        "ok": True,
        "citation": launch.citation,
        "scholar_url": launch.scholar_url,
        "handler_name": launch.handler_name,
        "handler_desktop_id": launch.handler_desktop_id,
    }


def scholar_import_to_json(imported: ScholarClipboardImport) -> dict[str, Any]:
    return {
        "ok": True,
        "case_name": imported.case_name,
        "official_citation": imported.official_citation,
        "cluster_id": imported.cluster_id,
        "opinion_id": imported.opinion_id,
        "marker_count": imported.marker_count,
        "eligible": imported.eligible,
    }


def scholar_import_failure_json(citation: str, error: str) -> dict[str, Any]:
    return {
        "ok": False,
        "official_citation": normalize_official_citation(citation or ""),
        "case_name": "",
        "cluster_id": "",
        "opinion_id": "",
        "marker_count": 0,
        "eligible": False,
        "error": re.sub(r"\s+", " ", error).strip(),
    }
