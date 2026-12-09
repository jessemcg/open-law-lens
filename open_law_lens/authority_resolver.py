from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Any

from . import research_observation as observe
from .cache import cluster_id_from_cluster
from .case_suggestions import (
    case_suggestions_from_library,
    load_concordance_case_suggestions,
    load_concordance_rule_suggestions,
    load_concordance_statute_suggestions,
    merge_case_suggestions,
    resolve_case_lookup_text,
)
from .case_titles import normalize_case_title
from .citation_links import (
    CITATION_SIGNAL_PREFIX_RE, REPORTER_CITATION_PATTERN, cited_case_links, cited_rule_links, cited_statute_links,
)
from .client import (
    CourtListenerClient,
    CourtListenerError,
    cluster_short_title,
    format_official_california_citation,
    official_california_reporter_citation,
)
from .config import concordance_file_path
from .citation_model import OFFICIAL_CITATION_RE, bare_official_citation, official_citation_from_cluster
from .external_import import imported_case_name_from_text
from .library import DurableCaseMatch, FootnoteSpan, join_opinion_displays
from .quality import official_pagination_quality
from .rules import parse_rule_citation
from .statutes import parse_statute_citation


@dataclass(frozen=True)
class AuthorityCandidate:
    authority_type: str
    text: str
    start: int = 0
    end: int = 0


@dataclass(frozen=True)
class CaseIdentity:
    citation: str
    name: str = ""
    year: str = ""


@dataclass(frozen=True)
class CaseRecoveryTarget:
    citation: str
    cluster: dict[str, Any] | None = field(default=None, repr=False)
    case_name: str = ""
    filing_year: str = ""


@dataclass
class AuthorityResult:
    ok: bool
    authority_type: str
    input: str
    resolved_input: str = ""
    source: str = ""
    title: str = ""
    citation: str = ""
    identifier: str = ""
    source_url: str = ""
    text: str = ""
    warnings: list[str] = field(default_factory=list)
    error: str = ""
    official_pagination: bool = False
    pagination_marker_count: int = 0
    recovery_target: CaseRecoveryTarget | None = field(default=None, repr=False)
    recovery_skip: str = field(default="", repr=False)
    official_recovery: dict[str, Any] | None = None
    footnote_spans: tuple[FootnoteSpan, ...] = field(default=(), repr=False)

    def to_json(self) -> dict[str, Any]:
        value: dict[str, Any] = {
            "ok": self.ok,
            "authority_type": self.authority_type,
            "input": self.input,
            "resolved_input": self.resolved_input,
            "source": self.source,
            "title": self.title,
            "citation": self.citation,
            "identifier": self.identifier,
            "source_url": self.source_url,
            "text": self.text,
            "text_length": len(self.text),
            "warnings": self.warnings,
            "official_pagination": self.official_pagination,
            "pagination_marker_count": self.pagination_marker_count,
        }
        if self.error:
            value["error"] = self.error
        if self.official_recovery is not None:
            value["official_recovery"] = self.official_recovery
        return value


CASE_WHOLE_INPUT_RE = re.compile(
    rf"(\bIn\s+re\b|\bv\.\b|{REPORTER_CITATION_PATTERN})",
    re.IGNORECASE,
)


def detect_authority_candidates(text: str) -> list[AuthorityCandidate]:
    candidates: list[AuthorityCandidate] = []
    for link in cited_statute_links(text):
        candidates.append(AuthorityCandidate("statute", link.lookup_text, link.start_offset, link.end_offset))
    for link in cited_rule_links(text):
        candidates.append(AuthorityCandidate("rule", link.lookup_text, link.start_offset, link.end_offset))
    for link in cited_case_links(text):
        candidates.append(AuthorityCandidate("case", link.lookup_text, link.start_offset, link.end_offset))
    for match in re.finditer(REPORTER_CITATION_PATTERN, text, re.IGNORECASE):
        span = match.span()
        if any(candidate.start <= span[0] and span[1] <= candidate.end for candidate in candidates):
            continue
        candidates.append(AuthorityCandidate("case", match.group(0), span[0], span[1]))
    return sorted(candidates, key=lambda item: (item.start, item.end))


def first_authority_candidate(text: str) -> AuthorityCandidate:
    stripped = re.sub(r"\s+", " ", text).strip()
    if not stripped:
        raise ValueError("No text provided.")
    candidates = detect_authority_candidates(stripped)
    if candidates:
        return candidates[0]
    if parse_statute_citation(stripped) is not None:
        return AuthorityCandidate("statute", stripped, 0, len(stripped))
    if parse_rule_citation(stripped) is not None:
        return AuthorityCandidate("rule", stripped, 0, len(stripped))
    return AuthorityCandidate("case", stripped, 0, len(stripped))


def _case_suggestions(client: CourtListenerClient):
    path = concordance_file_path()
    return merge_case_suggestions(
        case_suggestions_from_library(client.library),
        load_concordance_case_suggestions(path),
        load_concordance_statute_suggestions(path),
        load_concordance_rule_suggestions(path),
    )


_PINPOINT_TAIL = re.compile(r"(?:\s*,\s*\d+(?:\s*[-–—]\s*\d+)?)?\s*\.?")


def parse_case_identity(query: str) -> CaseIdentity | None:
    """Parse one whole-input case selection, using the reader's caption grammar.

    A trailing pinpoint is deliberately not part of the returned identity.
    Do not accept a citation found inside arbitrary prose as a selection.
    """
    canonical = bare_official_citation(query)
    if canonical is not None:
        return CaseIdentity(canonical)
    matches = list(OFFICIAL_CITATION_RE.finditer(query))
    if len(matches) > 1:
        raise ValueError("Select a single case; multiple reporter citations were supplied.")
    if not matches:
        return None
    match = matches[0]
    canonical = bare_official_citation(match.group())
    if canonical is None or not _PINPOINT_TAIL.fullmatch(query[match.end():]):
        return None
    if match.start() == 0:
        return CaseIdentity(canonical)
    signal = CITATION_SIGNAL_PREFIX_RE.match(query)
    start = signal.end() if signal else 0
    for link in cited_case_links(query):
        if link.start_offset == start and link.end_offset == match.end():
            year = re.search(r"\((\d{4})\)\s*$", query[:match.start()])
            return CaseIdentity(canonical, link.case_name, year[1] if year else "")
    return None


def resolve_case_input(value: str, client: CourtListenerClient) -> tuple[str, list[str]]:
    query = re.sub(r"\s+", " ", value).strip()
    if not query:
        raise ValueError("Case citation or query is required.")
    identity = parse_case_identity(query)
    if identity is not None:
        return identity.citation, []
    resolved = resolve_case_lookup_text(query, _case_suggestions(client))
    if resolved:
        return resolved, []
    return query, ["No unique library/concordance shortcut matched; used direct case lookup."]


def extract_authority(
    value: str,
    *,
    authority_type: str = "auto",
    refresh: bool = False,
    prefer_durable: bool = False,
    client: CourtListenerClient | None = None,
) -> AuthorityResult:
    client = client or CourtListenerClient.default()
    candidate = (
        first_authority_candidate(value)
        if authority_type == "auto"
        else AuthorityCandidate(authority_type, re.sub(r"\s+", " ", value).strip(), 0, len(value))
    )
    if candidate.authority_type == "statute":
        return extract_statute(candidate.text, refresh=refresh, client=client, original_input=value)
    if candidate.authority_type == "rule":
        return extract_rule(candidate.text, refresh=refresh, client=client, original_input=value)
    if (authority_type == "auto" and parse_case_identity(re.sub(r"\s+", " ", value).strip()) is None
            and candidate.text != value.strip()):
        return extract_case(candidate.text, refresh=refresh, client=client, original_input=value,
                            prefer_durable=prefer_durable)
    return extract_case(value, refresh=refresh, client=client, prefer_durable=prefer_durable)


def extract_statute(
    citation: str,
    *,
    refresh: bool = False,
    client: CourtListenerClient | None = None,
    original_input: str = "",
) -> AuthorityResult:
    client = client or CourtListenerClient.default()
    statute = client.lookup_statute(citation, refresh=refresh)
    statute_id = str(statute.get("statute_id") or "").strip()
    return AuthorityResult(
        ok=True,
        authority_type="statute",
        input=original_input or citation,
        resolved_input=str(statute.get("citation") or citation),
        source=client.last_lookup_source or "Library",
        title=str(statute.get("title") or ""),
        citation=str(statute.get("citation") or ""),
        identifier=statute_id,
        source_url=str(statute.get("source_url") or ""),
        text=str(statute.get("text") or ""),
    )


def extract_rule(
    citation: str,
    *,
    refresh: bool = False,
    client: CourtListenerClient | None = None,
    original_input: str = "",
) -> AuthorityResult:
    client = client or CourtListenerClient.default()
    rule = client.lookup_rule(citation, refresh=refresh)
    rule_id = str(rule.get("rule_id") or "").strip()
    return AuthorityResult(
        ok=True,
        authority_type="rule",
        input=original_input or citation,
        resolved_input=str(rule.get("citation") or citation),
        source=client.last_lookup_source or "Library",
        title=str(rule.get("title") or ""),
        citation=str(rule.get("citation") or ""),
        identifier=rule_id,
        source_url=str(rule.get("source_url") or ""),
        text=str(rule.get("text") or ""),
    )


def extract_case(
    citation: str,
    *,
    refresh: bool = False,
    client: CourtListenerClient | None = None,
    original_input: str = "",
    prefer_durable: bool = False,
) -> AuthorityResult:
    client = client or CourtListenerClient.default()
    query = re.sub(r"\s+", " ", citation).strip()
    original = original_input or citation
    identity = parse_case_identity(query)
    resolved, warnings = resolve_case_input(query, client) if identity is None else (identity.citation, [])
    canonical = bare_official_citation(resolved) or ""
    malformed = identity is None and bool(OFFICIAL_CITATION_RE.search(query))
    if original_input and original_input != citation:
        original_identity = parse_case_identity(re.sub(r"\s+", " ", original_input).strip())
        if original_identity is not None and original_identity.citation == canonical:
            identity = original_identity
    supplied = identity or CaseIdentity(canonical, imported_case_name_from_text(original))
    target = CaseRecoveryTarget(canonical, case_name=supplied.name if canonical else "",
                                filing_year=supplied.year if canonical else "")
    skip = "invalid_identity" if malformed else ""

    def miss(error: str, *, reason: str = skip) -> AuthorityResult:
        return AuthorityResult(
            False, "case", original, resolved_input=resolved, title=supplied.name,
            citation=canonical, warnings=warnings, error=error,
            recovery_target=target, recovery_skip=reason,
        )

    use_durable = not refresh or prefer_durable
    if canonical and use_durable and not malformed:
        durable = find_durable_case_by_citation(client, canonical)
        if durable is not None:
            if not case_identity_agrees(supplied, durable.cluster):
                return miss("The supplied case identity conflicts with the Library citation.",
                            reason="conflicting_identity")
            return _result_from_durable_match(durable, requested_id=resolved,
                                              original_input=original, warnings=warnings)
    try:
        lookup = client.lookup_citation(resolved, refresh=refresh)
        clusters = client.clusters_from_lookup(lookup)
        if not clusters:
            return miss("No CourtListener case cluster matched.")
        matching = [cluster for cluster in clusters if case_identity_agrees(supplied, cluster)]
        if not matching:
            return miss("The supplied case identity conflicts with the lookup results.",
                        reason="conflicting_identity")
        # A single citation can corroborate duplicates, but not two unrelated
        # uncited clusters found by a case-name query.
        identities = {
            official_citation_from_cluster(cluster) or cluster_id_from_cluster(cluster)
            for cluster in matching
        }
        if len(identities) > 1:
            return miss("The lookup did not identify a unique case.", reason="ambiguous_identity")
        cluster = client.preferred_lookup_clusters(matching)[0]
    except CourtListenerError as exc:
        return miss(str(exc))
    if use_durable and not canonical and not malformed:
        durable = _reconcile_durable_case(cluster, client)
        if durable is not None:
            return _result_from_durable_match(durable, requested_id=resolved,
                                              original_input=original, warnings=warnings)
    return _extract_case_from_cluster(
        cluster,
        resolved=resolved,
        source=client.last_lookup_source or "CourtListener API",
        refresh=refresh,
        client=client,
        original_input=original,
        warnings=warnings,
        expected=target,
        recovery_skip=skip,
    )


def extract_case_by_cluster_id(
    cluster_id: str,
    *,
    refresh: bool = False,
    prefer_durable: bool = False,
    client: CourtListenerClient | None = None,
) -> AuthorityResult:
    client = client or CourtListenerClient.default()
    clean_cluster_id = str(cluster_id or "").strip()
    if not re.fullmatch(r"\d+|external-[a-zA-Z0-9_-]+", clean_cluster_id):
        raise ValueError("A valid case cluster ID is required.")
    if prefer_durable and refresh:
        saved = client.library.read_cluster(clean_cluster_id, touch_access=False)
        if saved is not None and (durable := _reconcile_durable_case(saved, client)) is not None:
            return _result_from_durable_match(durable, requested_id=clean_cluster_id,
                                              original_input=cluster_short_title(saved), warnings=[])
    try:
        cluster = client.fetch_url(
            f"/api/rest/v4/clusters/{clean_cluster_id}/",
            kind="clusters",
            refresh=refresh,
        )
    except CourtListenerError as exc:
        return AuthorityResult(False, "case", clean_cluster_id, resolved_input=clean_cluster_id,
                               identifier=clean_cluster_id, error=str(exc),
                               recovery_skip="insufficient_identity")
    if cluster_id_from_cluster(cluster) != clean_cluster_id:
        return AuthorityResult(False, "case", clean_cluster_id, resolved_input=clean_cluster_id,
                               identifier=clean_cluster_id, error="Cluster ID did not match the response.",
                               recovery_skip="conflicting_identity")
    source = client.last_resource_source or "CourtListener API"
    title = cluster_short_title(cluster)
    if not refresh or prefer_durable:
        durable = _reconcile_durable_case(cluster, client)
        if durable is not None:
            observe.source("durable_case_library")
            return _result_from_durable_match(
                durable,
                requested_id=clean_cluster_id,
                original_input=title,
                warnings=[],
            )
    return _extract_case_from_cluster(
        cluster,
        resolved=clean_cluster_id,
        source=source,
        refresh=refresh,
        client=client,
        original_input=title,
        warnings=[],
    )


def case_identity_agrees(identity: CaseIdentity, cluster: dict[str, Any]) -> bool:
    official = official_citation_from_cluster(cluster)
    if identity.citation and official and official != identity.citation:
        return False
    year = str(cluster.get("date_filed") or "")[:4]
    if identity.year and re.fullmatch(r"\d{4}", year) and year != identity.year:
        return False
    if not identity.name:
        return True

    def key(name: str) -> str:
        return re.sub(r"[^\w]+", "", normalize_case_title(name).casefold())

    names = [cluster_short_title(cluster), *(str(cluster.get(field) or "") for field in
              ("case_name", "case_name_short", "case_name_full"))]
    names = [name for name in names if name and name != "Unknown Case" and not bare_official_citation(name)]
    return not names or any(key(name) == key(identity.name) for name in names)


def find_durable_case_by_citation(client: CourtListenerClient, citation: str) -> DurableCaseMatch | None:
    return _reconcile_durable_case({"official_citation": citation}, client)


def _result_from_durable_match(
    match: DurableCaseMatch,
    *,
    requested_id: str,
    original_input: str,
    warnings: list[str],
) -> AuthorityResult:
    return AuthorityResult(
        ok=bool(match.text),
        authority_type="case",
        input=original_input,
        resolved_input=requested_id,
        source="Library",
        title=cluster_short_title(match.cluster),
        citation=match.official_citation,
        identifier=match.cluster_id,
        source_url=match.source_url or _cluster_source_url(match.cluster),
        text=match.text,
        warnings=warnings,
        error="" if match.text else "Durable case has no opinion text.",
        official_pagination=True,
        pagination_marker_count=match.marker_count,
        footnote_spans=match.footnote_spans,
    )


def _cluster_source_url(cluster: dict[str, Any]) -> str:
    """Best provenance URL for a cluster, recognizing stored imported
    ``source_url`` values in addition to CourtListener's own fields."""
    return str(
        cluster.get("absolute_url")
        or cluster.get("resource_uri")
        or cluster.get("source_url")
        or ""
    )


def _extract_case_from_cluster(
    cluster: dict[str, Any],
    *,
    resolved: str,
    source: str,
    refresh: bool,
    client: CourtListenerClient,
    original_input: str,
    warnings: list[str],
    expected: CaseRecoveryTarget | None = None,
    recovery_skip: str = "",
) -> AuthorityResult:
    target = CaseRecoveryTarget(
        (expected.citation if expected else "") or official_citation_from_cluster(cluster),
        cluster,
        expected.case_name if expected else "",
        expected.filing_year if expected else "",
    )
    if is_known_unpublished(cluster):
        recovery_skip = "known_unpublished"
    upstream_error = ""
    try:
        opinions = client.reader_opinions(client.fetch_cluster_opinions(cluster, refresh=refresh))
    except CourtListenerError as exc:
        upstream_error = str(exc)
        opinions = []
    if not upstream_error and client.last_opinion_source == "Fetched":
        source = "CourtListener API"
    elif not upstream_error and client.last_opinion_source:
        source = client.last_opinion_source
    displays = [client.opinion_display(opinion) for opinion in opinions]
    text, footnote_spans = join_opinion_displays(displays)
    quality = official_pagination_quality(cluster, displays)
    if not text:
        warnings = [*warnings, "No opinion text found for first matching cluster."]
    formatted = format_official_california_citation(cluster)
    citation = formatted.plain_text if formatted else official_california_reporter_citation(cluster)
    if quality.eligible:
        return AuthorityResult(
            ok=bool(text), authority_type="case", input=original_input,
            resolved_input=resolved, source=source, title=cluster_short_title(cluster),
            citation=citation, identifier=cluster_id_from_cluster(cluster),
            source_url=_cluster_source_url(cluster),
            text=text, warnings=warnings,
            error="" if text else "No opinion text found for first matching cluster.",
            official_pagination=True, pagination_marker_count=quality.marker_count,
            footnote_spans=footnote_spans,
        )

    warnings = [*warnings, quality.reason or "Case lacks official reporter pagination."]
    if not hasattr(client, "library") or not hasattr(client, "cache"):
        return AuthorityResult(
            ok=bool(text), authority_type="case", input=original_input,
            resolved_input=resolved, source=source, title=cluster_short_title(cluster),
            citation=citation, identifier=cluster_id_from_cluster(cluster),
            source_url=_cluster_source_url(cluster),
            text=text, warnings=warnings,
            error="" if text else upstream_error or "No opinion text found for first matching cluster.",
            recovery_target=target, recovery_skip=recovery_skip,
        )
    best_text = text
    best_source = source
    best_url = _cluster_source_url(cluster)
    try:
        slip = client.fetch_cluster_slip_opinion(cluster, refresh=refresh, populate_research_cache=False)
        if slip.display.text:
            best_text = slip.display.text
            best_source = "California Courts slip opinion"
            best_url = slip.source_url
            warnings.append("Using readable slip-opinion text without official reporter pagination.")
    except (AttributeError, RuntimeError, ValueError):
        pass

    if is_known_unpublished(cluster):
        status = cluster.get("precedential_status") or cluster.get("status")
        warnings.append(f"CourtListener publication status: {status}.")
    return AuthorityResult(
        ok=bool(best_text), authority_type="case", input=original_input,
        resolved_input=resolved, source=best_source, title=cluster_short_title(cluster),
        citation=citation, identifier=cluster_id_from_cluster(cluster),
        source_url=best_url,
        text=best_text, warnings=warnings,
        error="" if best_text else upstream_error or "No readable opinion text found in the CourtListener/slip baseline.",
        official_pagination=False, pagination_marker_count=0,
        recovery_target=target, recovery_skip=recovery_skip,
    )


def is_known_unpublished(cluster: dict[str, Any]) -> bool:
    status = str(cluster.get("precedential_status") or cluster.get("status") or "").casefold()
    return status in {"unpublished", "non-precedential", "nonprecedential", "errata"}


def _reconcile_durable_case(
    cluster: dict[str, Any],
    client: CourtListenerClient,
) -> DurableCaseMatch | None:
    """Consult the durable library for an unambiguous, officially paginated
    case stored under a different cluster identity. Callers decide when
    reconciliation is allowed (refresh=False, unpaginated baseline)."""
    library = getattr(client, "library", None)
    if library is None:
        return None
    finder = getattr(library, "find_official_durable_match", None)
    if not callable(finder):
        return None
    match = finder(cluster)
    return match if isinstance(match, DurableCaseMatch) else None


def read_selected_text_from_os() -> tuple[str, str]:
    command_candidates: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("wl-paste --no-newline --primary", ("wl-paste", "--no-newline", "--primary")),
        ("xclip -o -selection primary", ("xclip", "-o", "-selection", "primary")),
        ("xsel --output --primary", ("xsel", "--output", "--primary")),
        ("wl-paste --no-newline", ("wl-paste", "--no-newline")),
        ("xclip -o -selection clipboard", ("xclip", "-o", "-selection", "clipboard")),
        ("xsel --output --clipboard", ("xsel", "--output", "--clipboard")),
    )
    attempted: list[str] = []
    available = False
    for label, command in command_candidates:
        if shutil.which(command[0]) is None:
            continue
        available = True
        attempted.append(label)
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                check=False,
                timeout=2,
            )
        except Exception:
            continue
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip(), label
    if not available:
        raise RuntimeError("No supported clipboard utility was found. Install wl-paste, xclip, or xsel.")
    raise RuntimeError(
        "No selected text was available from OS selection/clipboard. "
        f"Commands tried: {', '.join(attempted)}"
    )
