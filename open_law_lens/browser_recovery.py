"""Shared recovery lock, public result types and deterministic Scholar identity checks."""
from __future__ import annotations

import fcntl
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .external_import import normalize_official_citation
from .scholar_browser import validate_scholar_source_url

RESULT_VERSION = 1
VALID_OUTCOMES = ("copied", "not_found", "blocked", "failed")
REASON_CANCELLED = "cancelled"
REASON_BUSY = "busy"
REASON_NO_MATCHING_RESULT = "no_matching_result"
REASON_AMBIGUOUS_RESULTS = "ambiguous_results"
REASON_IDENTITY_MISMATCH = "identity_mismatch"
REASON_INSPECTION_INCOMPLETE = "inspection_incomplete"
REASON_PAGE_LOAD_TIMEOUT = "page_load_timeout"
REASON_COPY_FAILED = "copy_failed"
STAGE_DESKTOP = "desktop"
STAGE_SEARCH = "search"
STAGE_OPINION = "opinion"
STAGE_COPY = "copy"

DEFAULT_TIMEOUT_SECONDS = 300.0
ProgressCallback = Callable[[str, float], None]
# Cancellation callback: ``cancelled() -> bool``.
CancelCallback = Callable[[], bool]

LOCK_DIR_REL = Path("open-law-lens")
LOCK_FILENAME = "scholar-recovery.lock"


class BrowserRecoveryError(RuntimeError):
    """Base error for Scholar recovery."""


class RecoveryBusyError(BrowserRecoveryError):
    """Another recovery is already running in this user session."""


@dataclass(frozen=True)
class ScholarRecoveryRequest:
    query: str
    expected_citation: str = ""
    cluster_id: str = ""
    case_name: str = ""
    filing_year: str = ""
    docket_number: str = ""

    def to_json(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "expected_citation": self.expected_citation,
            "cluster_id": self.cluster_id,
            "case_name": self.case_name,
            "filing_year": self.filing_year,
            "docket_number": self.docket_number,
        }


@dataclass(frozen=True)
class ScholarRecoveryOutcome:
    version: int
    outcome: str
    query: str
    source_url: str
    message: str
    # Backward-compatible optional field (result version stays 1): the official
    # Official reporter citation discovered from the selected result's own
    # primary metadata. Old callers/tests may omit it; it defaults to empty.
    official_citation: str = ""
    # Backward-compatible optional fields: the pipeline stage (controlled
    # identifier) where the outcome was reached and a stable reason code for
    # failures. Old callers/tests may omit them; they default to empty.
    stage: str = ""
    reason_code: str = ""

    def to_json(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "outcome": self.outcome,
            "query": self.query,
            "source_url": self.source_url,
            "message": self.message,
            "official_citation": self.official_citation,
            "stage": self.stage,
            "reason_code": self.reason_code,
        }


def _clean_reason_code(value: Any) -> str:
    code = re.sub(r"\s+", " ", str(value or "")).strip().casefold()
    return re.sub(r"[^a-z0-9_.-]", "", code)[:64]


def _clean_stage(value: Any) -> str:
    return _clean_reason_code(value)


def normalize_recovery_query(query: str) -> str:
    return re.sub(r"\s+", " ", query or "").strip()


def is_scholar_case_url(url: str) -> bool:
    try:
        validate_scholar_source_url(url)
    except Exception:
        return False
    return True


def validate_recovery_result(payload: Any) -> ScholarRecoveryOutcome | None:
    """Return a validated outcome, or ``None`` if the payload is invalid."""
    if not isinstance(payload, dict):
        return None
    if payload.get("version") != RESULT_VERSION:
        return None
    outcome = str(payload.get("outcome") or "")
    if outcome not in VALID_OUTCOMES:
        return None
    query = normalize_recovery_query(str(payload.get("query") or ""))
    source_url = str(payload.get("source_url") or "").strip()
    message = re.sub(r"\s+", " ", str(payload.get("message") or "")).strip()
    official_citation = normalize_official_citation(
        str(payload.get("official_citation") or "")
    )
    if outcome == "copied":
        if not source_url or not is_scholar_case_url(source_url):
            return None
    else:
        source_url = ""
        official_citation = ""
    return ScholarRecoveryOutcome(
        version=RESULT_VERSION,
        outcome=outcome,
        query=query,
        source_url=source_url,
        message=message,
        official_citation=official_citation,
        stage=_clean_stage(payload.get("stage")),
        reason_code=_clean_reason_code(payload.get("reason_code")),
    )


def request_from_query(
    query: str,
    *,
    expected_citation: str = "",
    cluster_id: str = "",
    case_name: str = "",
    filing_year: str = "",
    docket_number: str = "",
) -> ScholarRecoveryRequest:
    clean_query = normalize_recovery_query(query)
    if not clean_query:
        raise BrowserRecoveryError("A Scholar recovery query is required.")
    return ScholarRecoveryRequest(
        query=clean_query,
        expected_citation=re.sub(r"\s+", " ", expected_citation or "").strip(),
        cluster_id=str(cluster_id or "").strip(),
        case_name=re.sub(r"\s+", " ", case_name or "").strip(),
        filing_year=re.sub(r"\s+", "", filing_year or ""),
        docket_number=re.sub(r"\s+", " ", docket_number or "").strip(),
    )


# ---------------------------------------------------------------------------
# Cross-process user-session recovery lock
# ---------------------------------------------------------------------------


def _runtime_dir(environment: Mapping[str, str] | None = None) -> Path:
    env = os.environ if environment is None else environment
    base = str(env.get("XDG_RUNTIME_DIR") or "").strip()
    if not base:
        base = str(env.get("TMPDIR") or "").strip() or "/tmp"
    return Path(base)


class RecoveryLock:
    """A nonblocking user-session lock preventing concurrent recovery.

    The lock uses ``flock`` on a file under ``$XDG_RUNTIME_DIR/open-law-lens/``,
    so a second Open Law Lens window, embedded session, or Current Case TUI
    workflow fails fast with ``RecoveryBusyError`` instead of queueing.
    """

    def __init__(self, environment: Mapping[str, str] | None = None) -> None:
        lock_dir = _runtime_dir(environment) / LOCK_DIR_REL
        lock_dir.mkdir(parents=True, exist_ok=True)
        self.path = lock_dir / LOCK_FILENAME
        self._fd: int | None = None
        self.unavailable = False

    def acquire(self) -> bool:
        if self._fd is not None:
            return True
        self.unavailable = False
        try:
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        except OSError:
            self.unavailable = True
            return False
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.unavailable = not isinstance(exc, BlockingIOError)
            os.close(fd)
            return False
        self._fd = fd
        # Clear any stale holder record (the fd itself is the lock).
        try:
            os.ftruncate(fd, 0)
        except OSError:
            pass
        return True

    def release(self) -> None:
        if self._fd is None:
            return
        try:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(self._fd)
        except OSError:
            pass
        self._fd = None

    def __enter__(self) -> "RecoveryLock":
        if not self.acquire():
            raise RecoveryBusyError("Another Scholar recovery is already running.")
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.release()


@dataclass(frozen=True)
class ScholarResultMatch:
    """One qualifying Scholar search result.

    ``link`` is the semantic title link to activate; ``heading_text`` and
    ``primary_metadata`` hold the result's own heading and reporter/court
    metadata text; ``official_citation`` is the official reporter
    citation discovered in that primary metadata — never from a snippet, the
    search box, or another result.
    """

    link: Mapping[str, Any]
    heading_text: str
    primary_metadata: str
    official_citation: str
    requires_docket_confirmation: bool = False

    def to_json(self) -> dict[str, Any]:
        return {
            "heading_text": self.heading_text,
            "primary_metadata": self.primary_metadata,
            "official_citation": self.official_citation,
        }


def normalize_match_token(value: str) -> str:
    """Casefold and strip non-alphanumerics for corroboration matching."""
    return re.sub(r"[^a-z0-9]+", "", (value or "").casefold())


def node_name(node: Mapping[str, Any]) -> str:
    name = node.get("name")
    return str(name) if name else ""


@dataclass(frozen=True)
class ScholarResultText:
    """The bounded text zones of one Scholar search result.

    ``heading`` is the result title, ``primary_metadata`` is the result's own
    reporter/court metadata line, and ``snippet`` is ellipsis-prefixed quoted
    text. Only the first two may ever corroborate a candidate; a snippet can
    quote the target citation while describing a different case, so it is
    tracked separately and never matched against.
    """

    heading: str
    primary_metadata: str
    snippet: str


def _metadata_docket_confirmed(docket_number: str, primary_metadata: str) -> bool:
    """Whether the result's primary metadata exposes the expected docket."""
    if not docket_number:
        return False
    return bool(
        re.search(
            rf"(?<![A-Za-z0-9]){re.escape(docket_number)}(?![A-Za-z0-9])",
            primary_metadata,
            re.IGNORECASE,
        )
    )


def _metadata_docket_conflicts(docket_number: str, primary_metadata: str) -> bool:
    """Whether the primary metadata exposes some other California case number."""
    if not re.search(r"\b[A-Z]\d{6}\b", primary_metadata):
        return False
    return not re.search(
        rf"(?<![A-Za-z0-9]){re.escape(docket_number)}(?![A-Za-z0-9])",
        primary_metadata,
        re.IGNORECASE,
    )


def _discovered_citation(expected_citation: str, primary_metadata: str) -> str:
    """Prefer the parsed official citation from the primary metadata; keep the
    explicit expected citation when the metadata does not parse."""
    derived = normalize_official_citation(primary_metadata)
    return derived or normalize_official_citation(expected_citation)


def match_primary_results(
    candidates: Sequence[tuple[Mapping[str, Any], ScholarResultText]],
    expected_citation: str, case_name: str, docket_number: str, filing_year: str,
    verified_search_query: str,
) -> list[ScholarResultMatch]:
    """Apply identity and ambiguity rules to the verified Scholar result rows."""
    citation_norm = normalize_match_token(expected_citation)
    case_norm = normalize_match_token(case_name)
    docket_norm = normalize_match_token(docket_number)
    docket_raw = re.sub(r"\s+", " ", docket_number or "").strip()
    year = validated_filing_year(filing_year)
    docket_search = bool(docket_raw) and verified_search_query == (
        f'"{normalize_recovery_query(case_name)}" {docket_raw}'
    )
    if not citation_norm and (not case_norm or not (docket_norm or year)):
        return []
    matches: list[ScholarResultMatch] = []
    for link, text in candidates:
        primary_raw = f"{text.heading} {text.primary_metadata}"
        requires_docket_confirmation = False
        if citation_norm:
            derived = normalize_official_citation(text.primary_metadata)
            if derived:
                if normalize_match_token(derived) != citation_norm:
                    continue
            elif citation_norm not in normalize_match_token(primary_raw):
                continue
            if case_norm:
                link_norm = normalize_match_token(node_name(link))
                if not (case_norm in link_norm or link_norm in case_norm):
                    continue
            discovered = _discovered_citation(expected_citation, derived)
        else:
            # Citation-less identity: the link must carry the exact case name
            # (punctuation-only differences such as ``S.H.`` versus ``SH``
            # normalize away), the primary metadata must parse as an official
            # reporter citation, and the docket — or, when the
            # metadata omits it, the filing year — must corroborate. Snippets
            # and other results can never corroborate a candidate.
            if normalize_match_token(node_name(link)) != case_norm:
                continue
            discovered = normalize_official_citation(primary_raw)
            if not discovered:
                continue
            docket_ok = _metadata_docket_confirmed(docket_raw, primary_raw)
            year_in_metadata = _year_in_metadata(primary_raw, year)
            if docket_norm:
                # A docket-constrained result whose metadata omits the docket
                # may still qualify on title + citation + year, but only when
                # the metadata exposes no different case number.
                if _metadata_docket_conflicts(docket_raw, primary_raw):
                    continue
                if not docket_ok and not year_in_metadata:
                    if not docket_search:
                        continue
                    # This is only a candidate to inspect, not an identity
                    # match. The opened front matter MUST supply the docket;
                    # a coincidental year there cannot authorize copying.
                    requires_docket_confirmation = True
            elif not year_in_metadata:
                continue
        matches.append(
            ScholarResultMatch(
                link=link,
                heading_text=text.heading,
                primary_metadata=text.primary_metadata,
                official_citation=discovered,
                requires_docket_confirmation=requires_docket_confirmation,
            )
        )

    # Deduplicate by link index; the caller decides whether one match is
    # unique enough to click.
    unique: dict[int, ScholarResultMatch] = {}
    for match in matches:
        unique[int(match.link.get("index"))] = match
    return list(unique.values())


def validated_filing_year(value: str) -> str:
    """Return the value when it is exactly four digits, else an empty string."""
    return value if re.fullmatch(r"\d{4}", value or "") else ""


def opinion_identity_confirmed(
    *,
    expected_citation: str,
    case_name: str,
    docket_number: str,
    filing_year: str,
    observed_title: str,
    page_text: str,
    official_citation: str = "",
) -> bool:
    """Corroborate an opened opinion against the explicit recovery identity.

    With a known citation, the exact normalized citation, any supplied case
    name, and any explicitly supplied year must appear. For
    citation-less recovery the free-form query is never treated as a
    citation: the bounded front-matter text must identify the exact case
    name, the official citation discovered in the selected result's primary
    metadata, and the docket number when the page exposes it, or the filing
    year otherwise (real Scholar pages often show the year but render the
    docket beyond the bounded front matter). With no usable identity the
    match can never be confirmed (fail closed).
    """
    identity_norm = normalize_match_token(observed_title) + normalize_match_token(page_text)
    raw_identity = f"{observed_title} {page_text}"
    case_norm = normalize_match_token(case_name)
    if case_norm and case_norm not in identity_norm:
        return False
    citation_norm = normalize_match_token(expected_citation)
    if citation_norm:
        year = validated_filing_year(filing_year)
        return citation_norm in identity_norm and (not year or _year_in_metadata(raw_identity, year))
    selected_norm = normalize_match_token(official_citation)
    if not selected_norm or selected_norm not in identity_norm:
        # Citation-less recovery requires the citation selected from the
        # result's primary metadata to be confirmed on the opened page.
        return False
    docket_norm = normalize_match_token(docket_number)
    if docket_norm and _metadata_docket_conflicts(docket_number, raw_identity):
        return False
    if docket_norm and _metadata_docket_confirmed(docket_number, raw_identity):
        return True
    year = validated_filing_year(filing_year)
    if year and re.search(rf"(?<![0-9]){year}(?![0-9])", raw_identity):
        return True
    return False


def _year_in_metadata(primary_metadata: str, year: str) -> bool:
    """Whether the validated four-digit year appears in raw metadata text."""
    if not year:
        return False
    return bool(re.search(rf"(?<![0-9]){year}(?![0-9])", primary_metadata))
