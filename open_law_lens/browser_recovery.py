"""Deterministic default-browser Google Scholar recovery state machine.

This module owns the *only* desktop-recovery path for officially paginated
Scholar copies. It replaces the former model-driven Pi subprocess with a
deterministic state machine that drives Linux Computer Use directly through the
first-party ``ComputerUseMCPClient``. No Pi, model, provider, or
``pi-mcp-adapter`` import exists here.

The job is deliberately small and side-effect constrained:

* It acquires a nonblocking user-session lock so only one recovery runs across
  every Open Law Lens and Current Case TUI process.
* It checks desktop readiness, snapshots existing windows, opens Scholar with
  the current default HTTPS handler, scopes the exact target frame and tab, and
  matches exactly one qualifying result selected from that result's own
  primary reporter/court metadata (never a snippet, the search box, or another
  result).
* It only ever performs a targeted ``perform_action`` (semantic element index)
  and targeted ``Ctrl+A`` / ``Ctrl+C`` key presses with an exact numeric
  ``window_id``, revalidating window/frame/title/URL around every mutation.
* When recovery ends, it returns focus to the exact window that initiated the
  job only if the Scholar window still has focus. It never steals focus back
  after the user switches elsewhere, and it leaves barriers visible.
* Barriers (CAPTCHA, robot check, unusual traffic, login, consent) stop the job
  immediately with ``blocked`` and no interaction. Barrier detection is a
  contextual classification of the exact selected document: challenge evidence
  must be a challenge-specific heading, page title, short notice, or visible
  modal *paired with* an associated control, so ordinary opinion prose,
  quotations, footnotes, snippets, an optional ``Sign in`` link, or an ordinary
  ``Consent`` heading can never block a recovery.
* No accessibility tree, clipboard content, opinion text, or full URL is ever
  logged.
"""

from __future__ import annotations

import fcntl
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import parse_qs, urlparse

from .browser_readiness import STEPS, recovery_prerequisites
from .computer_use_mcp import (
    ComputerUseMCPClient,
    ComputerUseInspectionError,
    ComputerUseMCPError,
    computer_use_source,
    is_gnome_wayland,
)
from .external_import import normalize_official_citation
from .scholar_browser import (
    SCHOLAR_NETLOC,
    ScholarBrowserError,
    build_scholar_case_search_url,
    launch_scholar_url,
    validate_scholar_source_url,
)

RESULT_VERSION = 1
VALID_OUTCOMES = ("copied", "not_found", "blocked", "failed")

# Stable reason codes carried on recovery outcomes. They are controlled
# identifiers (never page, clipboard, or tree text) suitable for CLI/GUI
# presentation mappings and diagnostics.
REASON_CANCELLED = "cancelled"
REASON_BUSY = "busy"
REASON_CHALLENGE_CAPTCHA = "challenge_captcha"
REASON_CHALLENGE_CONSENT = "challenge_consent"
REASON_CHALLENGE_LOGIN = "challenge_login"
REASON_CHALLENGE_TRAFFIC = "challenge_traffic"
REASON_NO_MATCHING_RESULT = "no_matching_result"
REASON_AMBIGUOUS_RESULTS = "ambiguous_results"
REASON_IDENTITY_MISMATCH = "identity_mismatch"
REASON_INSPECTION_INCOMPLETE = "inspection_incomplete"
REASON_PAGE_LOAD_TIMEOUT = "page_load_timeout"
REASON_COPY_FAILED = "copy_failed"

# Recovery pipeline stages reported on outcomes (controlled identifiers).
STAGE_DESKTOP = "desktop"
STAGE_LAUNCH = "launch"
STAGE_SEARCH = "search"
STAGE_OPINION = "opinion"
STAGE_COPY = "copy"

DEFAULT_TIMEOUT_SECONDS = 300.0
DEFAULT_PAGE_DEADLINE_SECONDS = 120.0

# Progress callback: ``progress(stage: str, elapsed_seconds: float) -> None``.
ProgressCallback = Callable[[str, float], None]
# Cancellation callback: ``cancelled() -> bool``.
CancelCallback = Callable[[], bool]

LOCK_DIR_REL = Path("open-law-lens")
LOCK_FILENAME = "scholar-recovery.lock"

# --- Contextual page classification ----------------------------------------
#
# Challenge pages (CAPTCHA, robot checks, unusual traffic, required sign-in,
# consent interstitials) are recognized only through *bounded, coherent*
# evidence: a challenge-specific page title, heading, short standalone notice,
# or a visible modal containing challenge instructions, paired with an
# associated required control (a checkbox or a challenge-labeled button) in the
# same verified frame. Complete challenge phrases are used; bare ``consent``,
# ``sign in``, or ``your choice`` substrings are never evidence, so opinion
# prose (for example a passage discussing "electronic delivery with consent"),
# quotations, footnotes, headings like ``CONSENT``, search-result snippets, and
# the optional signed-out ``Sign in`` link can never block a recovery.

# Page classification values returned by :func:`classify_page`.
PAGE_CLASSIFICATIONS = (
    "search_results",
    "opinion",
    "challenge",
    "no_results",
    "missing_page",
    "unknown",
)

# (complete challenge phrase, reason code) — order matters: earlier entries
# take precedence when several phrases appear.
_CHALLENGE_PHRASES: tuple[tuple[str, str], ...] = (
    ("captcha", REASON_CHALLENGE_CAPTCHA),
    ("i'm not a robot", REASON_CHALLENGE_CAPTCHA),
    ("i am not a robot", REASON_CHALLENGE_CAPTCHA),
    ("not a robot", REASON_CHALLENGE_CAPTCHA),
    ("unusual traffic from your computer network", REASON_CHALLENGE_TRAFFIC),
    ("automated queries", REASON_CHALLENGE_TRAFFIC),
    ("sign in to continue", REASON_CHALLENGE_LOGIN),
    ("log in to continue", REASON_CHALLENGE_LOGIN),
    ("sign in to google scholar", REASON_CHALLENGE_LOGIN),
    ("login required", REASON_CHALLENGE_LOGIN),
    ("before you continue", REASON_CHALLENGE_CONSENT),
)

# Controlled, human-readable labels per challenge reason code. These — never
# page or accessibility-tree text — are what appears in outcome messages.
_CHALLENGE_LABELS: dict[str, str] = {
    REASON_CHALLENGE_CAPTCHA: "a CAPTCHA challenge",
    REASON_CHALLENGE_TRAFFIC: "an unusual-traffic check",
    REASON_CHALLENGE_LOGIN: "a sign-in requirement",
    REASON_CHALLENGE_CONSENT: "a consent page",
}

_CHALLENGE_DIALOG_ROLES = frozenset(
    {"dialog", "alert", "alert dialog", "notification"}
)
_CHALLENGE_CONTROL_ROLES = frozenset({"check box", "push button"})
_CHALLENGE_BUTTON_LABELS = (
    "i'm not a robot",
    "i am not a robot",
    "not a robot",
    "i'm human",
    "i agree",
    "agree",
    "accept all",
    "reject all",
    "accept",
    "sign in",
    "log in",
    "verify",
)
_NOTICE_TEXT_ROLES = frozenset({"static text", "label"})

# A genuine Scholar "no results"/"not found" notice is a short standalone
# element. Loaded opinions routinely contain the same words inside ordinary
# prose (e.g. "there were no results indicating whether he was the biological
# father"), so a whole-page substring match would misclassify a successfully
# opened opinion as a missing page. Missing-page detection therefore only
# fires on short standalone nodes.
_MISSING_PAGE_NODE_MAX_CHARS = 240
_MISSING_PAGE_PREFIX_PATTERNS = ("no results", "page not found")
_MISSING_PAGE_CONTAINED_PATTERNS = (
    "did not match any",
    "no articles found",
    "no results were found",
)


@dataclass(frozen=True)
class PageClassification:
    """A structured, model-free classification of one selected page.

    ``classification`` is one of :data:`PAGE_CLASSIFICATIONS`. ``reason_code``
    is a stable identifier (for example ``challenge_captcha``) for failures and
    challenges. ``detail`` is a controlled human label — it never contains
    page, opinion, or accessibility-tree text.
    """

    classification: str
    reason_code: str = ""
    detail: str = ""


class BrowserRecoveryError(RuntimeError):
    """Base error for default-browser Scholar recovery."""


class RecoveryOutcomeError(BrowserRecoveryError):
    """A recovery failure carrying a stable reason code."""

    def __init__(self, message: str, reason_code: str = "") -> None:
        super().__init__(message)
        self.reason_code = reason_code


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


# ---------------------------------------------------------------------------
# Pure accessibility-tree helpers (unit-testable with synthetic trees)
# ---------------------------------------------------------------------------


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


def node_text(node: Mapping[str, Any]) -> str:
    text = node.get("text")
    if isinstance(text, str):
        return text
    if isinstance(text, dict):
        return str(text.get("content") or "")
    return ""


def node_name(node: Mapping[str, Any]) -> str:
    name = node.get("name")
    return str(name) if name else ""


def node_full_text(node: Mapping[str, Any]) -> str:
    return f"{node_name(node)} {node_text(node)}".strip()


def node_is_visible(node: Mapping[str, Any]) -> bool:
    states = node.get("states")
    return bool(
        isinstance(states, list)
        and "showing" in states
        and "visible" in states
    )


def node_role(node: Mapping[str, Any]) -> str:
    return str(node.get("role") or "").casefold()


def _descendant_set(
    tree: Sequence[Mapping[str, Any]], root_index: int
) -> set[int]:
    """Return the indexes of ``root_index`` and every descendant in ``tree``.

    Walks each node's ``parent_index`` chain up to the root, bounded so a
    malformed or cyclic tree cannot hang.
    """
    by_index: dict[int, Mapping[str, Any]] = {int(n.get("index")): n for n in tree}
    result: set[int] = {root_index}
    for node in tree:
        current = int(node.get("index"))
        for _ in range(512):
            if current == root_index:
                result.add(int(node.get("index")))
                break
            holder = by_index.get(current)
            if holder is None:
                break
            pid = holder.get("parent_index")
            if pid is None:
                break
            try:
                pidx = int(pid)
            except (TypeError, ValueError):
                break
            if pidx == current or pidx not in by_index:
                break
            current = pidx
    return result


def _frame_nodes(tree: Sequence[Mapping[str, Any]], frame_index: int | None) -> list[Mapping[str, Any]]:
    if frame_index is None:
        return []
    indexes = _descendant_set(tree, frame_index)
    return [node for node in tree if int(node["index"]) in indexes]


def scope_frame_index(
    tree: Sequence[Mapping[str, Any]], window_title: str
) -> int | None:
    """Return the frame node whose name matches the compositor window title.

    Firefox can expose multiple tabs and same-process windows in one tree, so
    the match must be confined to the exact frame for the selected tab.
    """
    expected = normalize_match_token(window_title)
    if not expected:
        return None
    matches: list[int] = []
    for node in tree:
        if node_role(node) != "frame":
            continue
        name = normalize_match_token(node_name(node))
        if name and (name == expected or expected in name or name in expected):
            matches.append(int(node.get("index")))
    if len(matches) == 1:
        return matches[0]
    if matches:
        # Prefer the visible frame when multiple collide.
        for node in tree:
            if int(node.get("index")) in matches and node_is_visible(node):
                return int(node.get("index"))
        return matches[0]
    # Fallback: the visible frame node itself.
    for node in tree:
        if node_role(node) == "frame" and node_is_visible(node):
            return int(node.get("index"))
    return None


def scope_selected_document(
    tree: Sequence[Mapping[str, Any]], scoped_frame: Sequence[Mapping[str, Any]]
) -> list[Mapping[str, Any]]:
    """Confine page content to the selected tab's top-level web document.

    Firefox exposes every tab in a window under one frame. Hidden tabs can
    contain unrelated results, login text, or barriers, so frame-only scoping
    is insufficient even when the numeric window and address bar are exact.
    During search -> opinion navigation the address bar can also update before
    the new tab's document gains its AT-SPI ``showing``/``focused`` states, and
    Firefox can leave a background tab's document ``focused``. Selection
    therefore prefers the document under a showing internal-frame/scroll-pane
    ancestor (the actually displayed tab), then correlates the single selected
    ``page tab``'s title with the candidate document's title, then focus and
    the ``showing`` state itself.
    """
    frame_indexes = {int(node.get("index")) for node in scoped_frame}
    by_index: dict[int, Mapping[str, Any]] = {
        int(node.get("index")): node for node in tree
    }
    candidates = [
        node
        for node in scoped_frame
        if node_role(node) == "document web"
        and int(node.get("index")) in frame_indexes
        and "visible" in (node.get("states") or [])
    ]
    if not candidates:
        return list(scoped_frame)

    selected_tabs = [
        node
        for node in scoped_frame
        if node_role(node) == "page tab"
        and "selected" in (node.get("states") or [])
        and node_name(node)
    ]
    tab_norm = (
        normalize_match_token(node_name(selected_tabs[0]))
        if len(selected_tabs) == 1
        else ""
    )

    def _ancestor_chain_showing(node: Mapping[str, Any]) -> bool:
        current = node
        for _ in range(64):
            pid = current.get("parent_index")
            try:
                parent = by_index[int(pid)]
            except (KeyError, TypeError, ValueError):
                return False
            if node_role(parent) not in ("internal frame", "scroll pane"):
                return False
            if "showing" in (parent.get("states") or []):
                return True
            current = parent
        return False

    def rank(node: Mapping[str, Any]) -> tuple[Any, ...]:
        name_norm = normalize_match_token(node_name(node))
        tab_match = bool(tab_norm) and (
            tab_norm == name_norm or tab_norm in name_norm or name_norm in tab_norm
        )
        states = node.get("states") or []
        return (
            0 if _ancestor_chain_showing(node) else 1,
            0 if tab_match else 1,
            0 if "focused" in states else 1,
            0 if "showing" in states else 1,
            int(node.get("depth") or 0),
            int(node.get("index")),
        )

    candidates.sort(key=rank)
    document_index = int(candidates[0].get("index"))
    content_indexes = _descendant_set(tree, document_index)
    return [node for node in scoped_frame if int(node.get("index")) in content_indexes]


def scholar_search_url_matches(url: str, expected_url: str) -> bool:
    """Return whether two Scholar search URLs carry the same query."""
    try:
        observed = urlparse(url)
        expected = urlparse(expected_url)
    except ValueError:
        return False
    if observed.scheme != "https" or expected.scheme != "https":
        return False
    if observed.hostname != SCHOLAR_NETLOC or expected.hostname != SCHOLAR_NETLOC:
        return False
    if observed.path.rstrip("/") != "/scholar" or expected.path.rstrip("/") != "/scholar":
        return False
    observed_query = parse_qs(observed.query).get("q", [""])[0]
    expected_query = parse_qs(expected.query).get("q", [""])[0]
    return bool(observed_query) and normalize_match_token(observed_query) == normalize_match_token(
        expected_query
    )


def scholar_case_url_matches(url: str, expected_url: str) -> bool:
    """Return whether two Scholar opinion URLs identify the same case."""
    try:
        observed = urlparse(url)
        expected = urlparse(expected_url)
    except ValueError:
        return False
    if observed.scheme != "https" or expected.scheme != "https":
        return False
    if observed.hostname != SCHOLAR_NETLOC or expected.hostname != SCHOLAR_NETLOC:
        return False
    if not (
        observed.path.startswith("/scholar_case")
        and expected.path.startswith("/scholar_case")
    ):
        return False
    observed_case = parse_qs(observed.query).get("case", [""])[0]
    expected_case = parse_qs(expected.query).get("case", [""])[0]
    return bool(observed_case) and observed_case == expected_case


def find_scholar_url(
    tree: Sequence[Mapping[str, Any]], scoped: Sequence[Mapping[str, Any]]
) -> str | None:
    """Return the Scholar URL from the address-bar combo box, or ``None``.

    Only ``https://`` URLs are surfaced, and only the Scholar host (or its
    ``www.`` subdomain) qualifies.
    """
    for node in scoped:
        if node_role(node) != "combo box":
            continue
        raw = node_text(node)
        if not raw:
            raw = node_name(node)
        if "scholar.google" not in raw.casefold():
            continue
        address = raw.strip()
        if not address.startswith("https://"):
            # The address bar may prepend the scheme inconsistently.
            address = "https://" + address.lstrip("/")
        host_part = re.split(r"[/?#]", address)[2] if address.count("/") >= 2 else address
        hostname = host_part.casefold()
        if hostname == SCHOLAR_NETLOC or hostname.endswith("." + SCHOLAR_NETLOC):
            return address
    return None


def _challenge_phrase_code(text: str) -> str:
    """Return the challenge reason code for a complete challenge phrase."""
    lowered = text.casefold()
    for phrase, code in _CHALLENGE_PHRASES:
        if phrase in lowered:
            return code
    return ""


def _visible_challenge_control(scoped: Sequence[Mapping[str, Any]]) -> bool:
    """Whether the scoped page shows a required challenge control.

    A visible checkbox (the CAPTCHA/robot checkbox) or a push button labeled
    with a challenge action (``I agree``, ``Accept all``, ``Sign in``, ...)
    counts. Ordinary links — including the optional signed-out ``Sign in``
    link — never count.
    """
    for node in scoped:
        if not node_is_visible(node):
            continue
        role = node_role(node)
        if role == "check box":
            return True
        if role == "push button":
            label = re.sub(r"\s+", " ", node_full_text(node)).casefold()
            if any(hint in label for hint in _CHALLENGE_BUTTON_LABELS):
                return True
    return False


def _challenge_classification(
    tree: Sequence[Mapping[str, Any]],
    scoped: Sequence[Mapping[str, Any]],
) -> PageClassification | None:
    """Detect a genuine challenge overlay or interstitial, else ``None``.

    Challenge evidence must be bounded and coherent: a visible modal whose own
    subtree contains challenge instructions *and* a required control, or a
    challenge-specific heading/page title/short notice on a page that also
    shows such a control. Opinion prose, quotations, snippets, bare trigger
    words, and optional sign-in links are never evidence.
    """
    if not _visible_challenge_control(scoped):
        return None
    # 1. A visible modal (dialog/alert/notification) containing challenge
    #    instructions and required controls — including wrapped/nested notice
    #    text within the modal's own container.
    for node in scoped:
        if node_role(node) not in _CHALLENGE_DIALOG_ROLES or not node_is_visible(node):
            continue
        subtree = _descendant_set(tree, int(node.get("index")))
        text = " ".join(
            node_full_text(n)
            for n in scoped
            if int(n.get("index")) in subtree
        )
        code = _challenge_phrase_code(text)
        if code:
            return PageClassification(
                "challenge", code, _CHALLENGE_LABELS.get(code, "a verification challenge")
            )
    # 2. A challenge-specific heading, page title, or short standalone notice
    #    paired with a required control somewhere in the same verified
    #    document. Long text nodes (ordinary opinion paragraphs) are never
    #    evidence.
    for node in scoped:
        if not node_is_visible(node):
            continue
        role = node_role(node)
        if role in ("heading", "document web"):
            text = re.sub(r"\s+", " ", node_full_text(node)).strip()
        elif role in _NOTICE_TEXT_ROLES:
            text = re.sub(r"\s+", " ", node_full_text(node)).strip()
            if not text or len(text) > _MISSING_PAGE_NODE_MAX_CHARS:
                continue
        else:
            continue
        code = _challenge_phrase_code(text)
        if code:
            return PageClassification(
                "challenge", code, _CHALLENGE_LABELS.get(code, "a verification challenge")
            )
    return None


def _notice_classification(
    scoped: Sequence[Mapping[str, Any]], context: str
) -> PageClassification | None:
    """Detect a genuine no-results/missing-page notice in page context."""
    for node in scoped:
        notice = re.sub(r"\s+", " ", node_full_text(node)).strip()
        if not notice or len(notice) > _MISSING_PAGE_NODE_MAX_CHARS:
            continue
        lowered = notice.casefold()
        if any(lowered.startswith(p) for p in _MISSING_PAGE_PREFIX_PATTERNS):
            pass
        elif any(p in lowered for p in _MISSING_PAGE_CONTAINED_PATTERNS):
            pass
        else:
            continue
        classification = "missing_page" if context == "opinion" else "no_results"
        return PageClassification(
            classification, REASON_NO_MATCHING_RESULT, "no matching notice"
        )
    return None


def _page_has_result_structure(scoped: Sequence[Mapping[str, Any]]) -> bool:
    return any(
        node_role(node) == "heading" and node_name(node) for node in scoped
    )


# Editable controls that must never become the Ctrl+A/Ctrl+C copy target.
_EDITABLE_ROLES = frozenset(
    {"entry", "text box", "text", "combo box", "edit bar", "search box"}
)


def document_copy_target_confirmed(scoped: Sequence[Mapping[str, Any]]) -> bool:
    """Whether the focused node is document content, not an editable field.

    Returns ``False`` when no focused node is exposed in the selected document
    (the copy target cannot be established) or when the focused node is an
    editable address/search input. Callers must fail safely on ``False``.
    """
    focused = [
        node for node in scoped if "focused" in (node.get("states") or [])
    ]
    if not focused:
        return False
    return all(node_role(node) not in _EDITABLE_ROLES for node in focused)


def classify_page(
    tree: Sequence[Mapping[str, Any]],
    scoped: Sequence[Mapping[str, Any]],
    *,
    context: str = "search",
) -> PageClassification:
    """Classify the exact selected document contextually, without substrings.

    ``context`` is ``"search"`` for the results page or ``"opinion"`` for the
    opened case page. A genuine challenge overlay takes precedence even when a
    valid opinion remains visible behind it. Opinion paragraphs, footnotes,
    quotations, and search-result snippets are never treated as barriers
    merely because they contain trigger words. When the tree is incomplete or
    the page is unrecognized the result is ``unknown`` — the caller keeps
    polling within its deadline and then reports an inspection/load failure
    instead of asserting that an official copy does not exist.
    """
    challenge = _challenge_classification(tree, scoped)
    if challenge is not None:
        return challenge
    notice = _notice_classification(scoped, context)
    if notice is not None:
        return notice
    if context == "opinion":
        has_text = any(node_full_text(node).strip() for node in scoped)
        return PageClassification("opinion" if has_text else "unknown")
    return PageClassification(
        "search_results" if _page_has_result_structure(scoped) else "unknown"
    )


def detect_barrier(
    tree: Sequence[Mapping[str, Any]],
    scoped: Sequence[Mapping[str, Any]],
    *,
    context: str = "search",
) -> str | None:
    """Return a barrier reason if the scoped page is blocked, else ``None``.

    Backward-compatible wrapper around :func:`classify_page`. Challenge
    pages return the stable challenge reason code (for example
    ``challenge_captcha``); a genuine no-results/missing-page notice returns
    ``"missing page"``. Interaction barriers require bounded, coherent
    evidence — a challenge phrase in a heading, page title, short notice, or
    visible modal *paired with* a required control — so ordinary opinion
    prose containing trigger words can never stop a recovery.
    """
    classification = classify_page(tree, scoped, context=context)
    if classification.classification == "challenge":
        return classification.reason_code
    if classification.classification in ("no_results", "missing_page"):
        return "missing page"
    return None


_RESULT_BLOCK_MAX_SCANNED = 160
_RESULT_BLOCK_MAX_TEXT_NODES = 1
_RESULT_BLOCK_MAX_CHARS = 400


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


def split_result_block(
    tree: Sequence[Mapping[str, Any]],
    scoped_indexes: set[int],
    heading: Mapping[str, Any],
) -> ScholarResultText:
    """Separate one Scholar result's heading, primary metadata, and snippet.

    Starting at a result-title heading, this collects the heading text plus the
    first meaningful metadata text node inside the result container
    (the heading's parent) or the heading itself, walking the tree in index
    order and always stopping at the next heading. This covers the reporter
    metadata whether AT-SPI exposes it as a direct sibling of the heading or
    nested inside a sibling container, while text in another result's snippet,
    the page footer, or the search box (which echoes the query) can never
    corroborate the candidate. Text beginning with an ellipsis is classified
    as the snippet and is returned separately; it can never corroborate a
    candidate. Stop after that first metadata node: snippets need not start
    with an ellipsis and must never supplement missing reporter/docket data.
    """
    by_index: dict[int, Mapping[str, Any]] = {
        int(node.get("index")): node for node in tree
    }
    heading_index = int(heading.get("index"))
    try:
        position = next(
            i for i, node in enumerate(tree) if int(node.get("index")) == heading_index
        )
    except StopIteration:
        return ScholarResultText(
            heading=node_full_text(heading), primary_metadata="", snippet=""
        )

    allowed_roots = {heading_index}
    try:
        block_root = int(heading.get("parent_index"))
    except (TypeError, ValueError):
        block_root = None
    if block_root is not None:
        allowed_roots.add(block_root)

    def within_block(node: Mapping[str, Any]) -> bool:
        current = int(node.get("index"))
        for _ in range(64):
            if current in allowed_roots:
                return True
            holder = by_index.get(current)
            if holder is None:
                return False
            try:
                current = int(holder.get("parent_index"))
            except (TypeError, ValueError):
                return False
        return False

    heading_descendants = _descendant_set(tree, heading_index)
    heading_text = node_full_text(heading)
    metadata_parts: list[str] = []
    snippet_parts: list[str] = []
    collected_chars = len(heading_text)
    additional = 0
    scanned = 0
    snippet_chars = 0
    for node in tree[position + 1 :]:
        scanned += 1
        if scanned > _RESULT_BLOCK_MAX_SCANNED:
            break
        if int(node.get("index")) not in scoped_indexes:
            continue
        if node_role(node) == "heading":
            break
        if int(node.get("index")) in heading_descendants:
            continue
        if not within_block(node):
            continue
        text = re.sub(r"\s+", " ", node_full_text(node)).strip()
        if not text or text.startswith(("…", "...")):
            if text:
                snippet_parts.append(text)
                snippet_chars += len(text)
                if snippet_chars >= _RESULT_BLOCK_MAX_CHARS:
                    break
            continue
        if not re.search(r"[a-z0-9]", text.casefold()):
            continue
        metadata_parts.append(text)
        additional += 1
        collected_chars += len(text)
        if (
            additional >= _RESULT_BLOCK_MAX_TEXT_NODES
            or collected_chars >= _RESULT_BLOCK_MAX_CHARS
        ):
            break
    return ScholarResultText(
        heading=heading_text,
        primary_metadata=" ".join(metadata_parts),
        snippet=" ".join(snippet_parts),
    )


def result_block_text(
    tree: Sequence[Mapping[str, Any]],
    scoped_indexes: set[int],
    heading: Mapping[str, Any],
) -> str:
    """Return the bounded heading-plus-primary-metadata text for one result.

    Snippet-style text is excluded; see :func:`split_result_block` for the
    full zone separation.
    """
    text = split_result_block(tree, scoped_indexes, heading)
    return f"{text.heading} {text.primary_metadata}".strip()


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


def find_result_matches(
    tree: Sequence[Mapping[str, Any]],
    scoped: Sequence[Mapping[str, Any]],
    expected_citation: str,
    case_name: str,
    *,
    docket_number: str = "",
    filing_year: str = "",
    verified_search_query: str = "",
) -> list[ScholarResultMatch]:
    """Return every qualifying visible result link, in tree order.

    When an expected official citation is known, the link must match the name
    and its result's primary metadata must carry exactly that citation. When
    only a citation is known, a citation-only fallback is permitted, but the
    caller must still reject multiple candidates (never a guess) in both
    modes.

    Citation-less recovery never treats the free-form search query as a
    citation. It requires a trustworthy case name plus a discriminator — the
    docket number when available, otherwise the filing year — and matches only
    results whose primary metadata carries an official reporter
    citation plus that discriminator. Title alone is never enough to click a
    result, and a snippet, the search box, or another result can never
    corroborate a candidate. Exception: an exact verified docket search may
    nominate an exact-title official-reporter candidate with a different or
    missing year for inspection only. It must confirm the docket in opened
    front matter before copy; uniqueness still applies to all candidates.
    """
    by_index: dict[int, Mapping[str, Any]] = {
        int(n.get("index")): n for n in tree
    }
    scoped_indexes = {int(n.get("index")) for n in scoped}

    citation_norm = normalize_match_token(expected_citation)
    case_norm = normalize_match_token(case_name)
    docket_norm = normalize_match_token(docket_number)
    docket_raw = re.sub(r"\s+", " ", docket_number or "").strip()
    year = validated_filing_year(filing_year)
    # Only the caller that verified the selected search URL may supply this.
    # A docket-specific search can surface an original published opinion with
    # a different year from CourtListener's later modification/rehearing order.
    docket_search = bool(docket_raw) and verified_search_query == (
        f'"{normalize_recovery_query(case_name)}" {docket_raw}'
    )
    if not citation_norm:
        # Citation-less identity: an exact case name plus at least one
        # discriminator (docket or filing year) is required. A name-only
        # match is never sufficient to click a result.
        if not case_norm or not (docket_norm or year):
            return []

    def heading_for_link(link: Mapping[str, Any]) -> Mapping[str, Any] | None:
        """Walk up from a result link to its containing heading."""
        current = link
        for _ in range(32):
            pid = current.get("parent_index")
            if pid is None:
                return None
            try:
                parent = by_index[int(pid)]
            except (KeyError, TypeError, ValueError):
                return None
            if node_role(parent) == "heading":
                return parent
            current = parent
        return None

    visible_links = [
        node
        for node in scoped
        if node_role(node) == "link"
        and node_is_visible(node)
        and node_name(node)
    ]

    matches: list[ScholarResultMatch] = []
    for link in visible_links:
        heading = heading_for_link(link)
        if heading is None:
            continue
        text = split_result_block(tree, scoped_indexes, heading)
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


# ---------------------------------------------------------------------------
# State machine
# ---------------------------------------------------------------------------


class ScholarRecoveryJob:
    """Owns the deterministic Scholar recovery state machine.

    On success the job leaves the copied opinion text on the regular clipboard
    and returns a ``copied`` outcome carrying the validated Scholar case URL.
    The caller (``scholar_recovery_service``) is responsible for reading the
    clipboard and persisting through the shared import path.
    """

    def __init__(
        self,
        request: ScholarRecoveryRequest,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        progress: ProgressCallback | None = None,
        cancelled: CancelCallback | None = None,
        client: ComputerUseMCPClient | None = None,
        lock: RecoveryLock | None = None,
    ) -> None:
        self.request = request
        self.timeout = timeout
        self.progress = progress
        self.cancelled = cancelled
        self._owns_client = client is None
        self.client = client
        # An externally supplied, already-held lock (used by the shared
        # recovery service to keep the cross-process lock through clipboard
        # capture, validation, and persistence) prevents double acquisition.
        self._external_lock = lock
        self._started_at = time.monotonic()
        self._origin_window_id: int | None = None
        self._target_window_id: int | None = None
        self._target_title: str = ""
        self._final_outcome = ""
        self._stage = ""
        self._handler_name = ""
        self._handler_desktop_id = ""

    # -- helpers ------------------------------------------------------------

    def _elapsed(self) -> float:
        return time.monotonic() - self._started_at

    _STAGE_BY_REPORT = {
        "Checking desktop": STAGE_DESKTOP,
        "Opening Scholar": STAGE_LAUNCH,
        "Finding matching case": STAGE_SEARCH,
        "Opening opinion": STAGE_OPINION,
        "Copying opinion": STAGE_COPY,
    }

    def _report(self, stage: str) -> None:
        self._stage = self._STAGE_BY_REPORT.get(stage, "")
        if self.progress is not None:
            self.progress(stage, self._elapsed())

    def _is_cancelled(self) -> bool:
        if self.cancelled is not None:
            try:
                if self.cancelled():
                    return True
            except Exception:
                pass
        return False

    def _deadline_exceeded(self) -> bool:
        return self._elapsed() > self.timeout

    def _outcome(
        self,
        outcome: str,
        message: str,
        source_url: str = "",
        official_citation: str = "",
        reason_code: str = "",
    ) -> ScholarRecoveryOutcome:
        self._final_outcome = outcome
        return ScholarRecoveryOutcome(
            version=RESULT_VERSION,
            outcome=outcome,
            query=self.request.query,
            source_url=source_url,
            message=(message or ""),
            official_citation=normalize_official_citation(official_citation),
            stage=self._stage,
            reason_code=reason_code,
        )

    # -- state 2: check desktop --------------------------------------------

    def _check_desktop(self) -> None:
        reasons = recovery_prerequisites(self.client)
        if reasons:
            raise RecoveryOutcomeError(STEPS[reasons[0]], reasons[0])

    # -- state 3: snapshot windows -----------------------------------------

    def _capture_origin_window(self) -> None:
        try:
            payload = self.client.focused_window()
        except (ComputerUseMCPError, OSError):
            return
        focused = payload.get("focused_window")
        if not isinstance(focused, Mapping):
            return
        window_id = focused.get("window_id")
        if isinstance(window_id, int) and window_id > 0:
            self._origin_window_id = window_id

    def _snapshot_windows(self) -> set[int]:
        payload = self.client.list_windows()
        windows = payload.get("windows")
        if payload.get("error") or not isinstance(windows, list):
            reason = "gnome_targeting_unavailable" if is_gnome_wayland(os.environ) else "window_targeting_unavailable"
            raise RecoveryOutcomeError(STEPS[reason], reason)
        return {w["window_id"] for w in windows if isinstance(w, dict) and type(w.get("window_id")) is int}

    # -- state 4: open Scholar ---------------------------------------------

    def _open_scholar(self) -> str:
        self._report("Opening Scholar")
        url = build_scholar_case_search_url(self.request.query)
        try:
            self._handler_name, self._handler_desktop_id = launch_scholar_url(url)
        except ScholarBrowserError as exc:
            raise RecoveryOutcomeError(STEPS["browser_unavailable"], "browser_unavailable") from exc
        return url

    # -- state 5: find target window --------------------------------------

    def _find_target_window(
        self, prior: set[int], expected_search_url: str
    ) -> tuple[int, str]:
        """Find the window whose scoped address bar has our exact search query.

        The default browser may reuse an existing Scholar window or open a new
        tab in an existing process. A Scholar-looking title alone can therefore
        identify a stale page or the wrong Scholar window.
        """
        deadline = time.monotonic() + self.page_deadline()
        incomplete = ""
        saw_window = False
        saw_address = False
        while time.monotonic() < deadline:
            if self._is_cancelled():
                raise RecoveryOutcomeError(
                    "Scholar recovery was cancelled.", REASON_CANCELLED
                )
            if self._deadline_exceeded():
                break
            payload = self.client.list_windows()
            windows = payload.get("windows")
            if not isinstance(windows, list):
                windows = []
            ordered = sorted(
                windows,
                key=lambda window: int(window.get("window_id") in prior),
            )
            for window in ordered:
                window_id = window.get("window_id")
                if not isinstance(window_id, int):
                    continue
                title = str(window.get("title") or "")
                looks_like_scholar = "scholar" in title.casefold()
                is_new_handler_window = window_id not in prior and self._matches_handler(window)
                if not (looks_like_scholar or is_new_handler_window):
                    continue
                saw_window = True
                try:
                    _tree, observed_title, observed_url = self._observe(window_id)
                except ComputerUseInspectionError as exc:
                    incomplete = str(exc)
                    continue
                except ComputerUseMCPError:
                    incomplete = "Linux Computer Use could not inspect the candidate browser window."
                    continue
                saw_address |= bool(observed_url)
                if scholar_search_url_matches(observed_url, expected_search_url):
                    return window_id, observed_title or title
            # Complete the current candidate pass, but never poll an unusable
            # snapshot until the page deadline. The caller can use its baseline.
            if incomplete:
                raise RecoveryOutcomeError(incomplete, REASON_INSPECTION_INCOMPLETE)
            time.sleep(0.5)
        detail = ("No candidate browser window appeared after launching Scholar." if not saw_window else
                  "The browser window appeared, but Lens could not read a Scholar address from its address bar." if not saw_address else
                  "The browser showed a Scholar address, but it did not match the requested search URL.")
        raise RecoveryOutcomeError(detail, REASON_PAGE_LOAD_TIMEOUT)

    def _matches_handler(self, window: Mapping[str, Any]) -> bool:
        identity = (
            str(window.get("app_id") or "")
            + " "
            + str(window.get("wm_class") or "")
        ).casefold()
        handler = (
            self._handler_name + " " + self._handler_desktop_id
        ).casefold()
        if not handler:
            return True
        token = re.sub(r"[^a-z0-9]+", "", handler)
        haystack = re.sub(r"[^a-z0-9]+", "", identity)
        return bool(token) and (token in haystack or haystack in token)

    def _copy_key(self, window_id: int, key: str) -> None:
        try:
            result = self.client.press_key(key=key, window_id=window_id)
        except ComputerUseMCPError as exc:
            raise RecoveryOutcomeError(f"Linux Computer Use could not send {key} to the verified opinion window ({type(exc).__name__}).", REASON_COPY_FAILED) from exc
        if result.get("ok") is not True:
            raise RecoveryOutcomeError(f"Linux Computer Use did not confirm {key} in the verified opinion window.", REASON_COPY_FAILED)

    # -- state 6: observe results ------------------------------------------

    def _observe(self, window_id: int) -> tuple[list[Mapping[str, Any]], str, str]:
        payload = self.client.get_app_state(window_id=window_id)
        tree = payload.get("accessibility_tree")
        if not isinstance(tree, list):
            tree = []
        title = ""
        context = payload.get("window_context")
        if isinstance(context, dict):
            title = str(context.get("title") or "")
        frame_index = scope_frame_index(tree, title)
        scoped = _frame_nodes(tree, frame_index)
        url = find_scholar_url(tree, scoped)
        return list(tree), title, (url or "")

    # -- state 8: classify the page ----------------------------------------

    def _classify_page(
        self,
        tree: list[Mapping[str, Any]],
        scoped: list[Mapping[str, Any]],
        *,
        context: str,
    ) -> PageClassification:
        return classify_page(tree, scoped, context=context)

    # -- run ---------------------------------------------------------------

    def page_deadline(self) -> float:
        return min(DEFAULT_PAGE_DEADLINE_SECONDS, max(15.0, self.timeout / 2.0))

    def run(self) -> ScholarRecoveryOutcome:
        # When the caller (the shared recovery service) supplies an already
        # held lock, reuse it so the cross-process lock spans clipboard capture
        # and persistence; never double-acquire.
        external_lock = self._external_lock
        if external_lock is not None:
            lock = external_lock
        else:
            lock = RecoveryLock()
            if not lock.acquire():
                return self._outcome(
                    "failed",
                    "Another Scholar recovery is already running.",
                    reason_code=REASON_BUSY,
                )
        try:
            self._report("Checking desktop")
            if self._is_cancelled():
                return self._outcome("failed", "Scholar recovery was cancelled.", reason_code=REASON_CANCELLED)
            if self.client is None:
                self.client = ComputerUseMCPClient(job_deadline=self.timeout, cancelled=self._is_cancelled)
                self.client.start()
            else:
                # An externally supplied client must already be started.
                if self.client.process is None:
                    self.client.start()

            self._check_desktop()
            self._capture_origin_window()
            prior = self._snapshot_windows()
            search_url = self._open_scholar()

            self._report("Finding matching case")
            window_id, title = self._find_target_window(prior, search_url)
            self._target_window_id = window_id
            self._target_title = title

            expected_citation = self.request.expected_citation
            case_name = self.request.case_name
            search_deadline = time.monotonic() + self.page_deadline()
            match: ScholarResultMatch | None = None
            saw_search_page = False
            saw_result_structure = False
            multiple_qualifying = False
            while time.monotonic() < search_deadline:
                if self._is_cancelled():
                    return self._outcome(
                        "failed",
                        "Scholar recovery was cancelled.",
                        reason_code=REASON_CANCELLED,
                    )
                if self._deadline_exceeded():
                    return self._outcome(
                        "failed",
                        "Scholar recovery timed out.",
                        reason_code=REASON_PAGE_LOAD_TIMEOUT,
                    )
                tree, observed_title, url = self._observe(window_id)
                frame_index = scope_frame_index(tree, observed_title or title)
                if frame_index is None or not scholar_search_url_matches(url, search_url):
                    time.sleep(0.5)
                    continue
                saw_search_page = True
                scoped_frame = _frame_nodes(tree, frame_index)
                scoped = scope_selected_document(tree, scoped_frame)
                classification = self._classify_page(tree, scoped, context="search")
                if classification.classification == "challenge":
                    return self._outcome(
                        "blocked",
                        f"Google Scholar showed {classification.detail}; "
                        "leaving it visible.",
                        reason_code=classification.reason_code,
                    )
                if classification.classification in ("no_results", "missing_page"):
                    return self._outcome(
                        "not_found",
                        "Google Scholar returned no matching case.",
                        reason_code=REASON_NO_MATCHING_RESULT,
                    )
                if _page_has_result_structure(scoped):
                    saw_result_structure = True
                matches = find_result_matches(
                    tree,
                    scoped,
                    expected_citation,
                    case_name,
                    docket_number=self.request.docket_number,
                    filing_year=self.request.filing_year,
                    verified_search_query=self.request.query,
                )
                if len(matches) == 1:
                    match = matches[0]
                    break
                if len(matches) > 1:
                    multiple_qualifying = True
                    break
                time.sleep(0.5)
            if match is None:
                if not saw_search_page:
                    return self._outcome(
                        "failed",
                        "The Scholar search results page did not load.",
                        reason_code=REASON_PAGE_LOAD_TIMEOUT,
                    )
                if not saw_result_structure:
                    return self._outcome(
                        "failed",
                        "The Scholar page could not be inspected reliably; no "
                        "parseable result structure loaded.",
                        reason_code=REASON_INSPECTION_INCOMPLETE,
                    )
                if multiple_qualifying:
                    self._target_window_id = None  # No desktop action on ambiguity, including focus return.
                    return self._outcome(
                        "not_found",
                        "Multiple qualifying Scholar results matched; recovery stopped "
                        "without selecting one.",
                        reason_code=REASON_AMBIGUOUS_RESULTS,
                    )
                if not expected_citation.strip():
                    return self._outcome(
                        "not_found",
                        "No exact-title official reporter result matched the recovery identity.",
                        reason_code=REASON_NO_MATCHING_RESULT,
                    )
                return self._outcome(
                    "not_found",
                    "No single corroborated Scholar result matched.",
                    reason_code=REASON_NO_MATCHING_RESULT,
                )

            self._report("Opening opinion")
            try:
                opened = self.client.perform_action(element_index=int(match.link.get("index")))
            except ComputerUseMCPError as exc:
                raise RecoveryOutcomeError("Lens found one verified result, but Linux Computer Use could not complete perform_action on its title link.",
                                           REASON_INSPECTION_INCOMPLETE) from exc
            if opened.get("ok") is not True:
                raise RecoveryOutcomeError("Lens found one verified result, but Linux Computer Use did not confirm activation of its title link.",
                                           REASON_INSPECTION_INCOMPLETE)

            # Revalidate the opinion page on the same numeric window/frame.
            deadline = time.monotonic() + self.page_deadline()
            opinion_url = ""
            saw_opinion_url = False
            identity_confirmed = False
            while time.monotonic() < deadline:
                if self._is_cancelled():
                    return self._outcome(
                        "failed",
                        "Scholar recovery was cancelled.",
                        reason_code=REASON_CANCELLED,
                    )
                if self._deadline_exceeded():
                    return self._outcome(
                        "failed",
                        "Scholar recovery timed out.",
                        reason_code=REASON_PAGE_LOAD_TIMEOUT,
                    )
                tree, observed_title, url = self._observe(window_id)
                opinion_url = url
                if not (opinion_url and is_scholar_case_url(opinion_url)):
                    time.sleep(0.5)
                    continue
                saw_opinion_url = True
                frame_index = scope_frame_index(tree, observed_title or title)
                if frame_index is None:
                    time.sleep(0.5)
                    continue
                scoped_frame = _frame_nodes(tree, frame_index)
                scoped = scope_selected_document(tree, scoped_frame)
                classification = self._classify_page(tree, scoped, context="opinion")
                if classification.classification == "challenge":
                    return self._outcome(
                        "blocked",
                        f"Google Scholar showed {classification.detail}; "
                        "leaving it visible.",
                        reason_code=classification.reason_code,
                    )
                if classification.classification in ("no_results", "missing_page"):
                    return self._outcome(
                        "not_found",
                        "The Scholar opinion page was not found.",
                        reason_code=REASON_NO_MATCHING_RESULT,
                    )
                # The opened opinion must identify the expected case before
                # anything is copied: by name plus official citation when one
                # is known, or by case name plus the citation discovered from
                # the selected result plus docket/filing-year evidence for
                # citation-less recovery. Only bounded front-matter text is
                # inspected. A transiently mis-scoped tab simply retries until
                # the selected tab's document settles.
                if opinion_identity_confirmed(
                    expected_citation=expected_citation,
                    case_name=case_name,
                    docket_number=self.request.docket_number,
                    filing_year=(
                        "" if match.requires_docket_confirmation
                        else self.request.filing_year
                    ),
                    observed_title=observed_title,
                    page_text=front_matter_text(scoped),
                    official_citation="" if expected_citation else match.official_citation,
                ):
                    identity_confirmed = True
                    break
                time.sleep(0.5)
            if not identity_confirmed:
                if saw_opinion_url:
                    return self._outcome(
                        "not_found",
                        "The opened opinion did not match the expected case.",
                        reason_code=REASON_IDENTITY_MISMATCH,
                    )
                return self._outcome(
                    "failed",
                    "The result link was activated, but the selected browser window never showed a Scholar opinion URL.",
                    reason_code=REASON_PAGE_LOAD_TIMEOUT,
                )

            self._report("Copying opinion")
            # The compositor title can update before get_app_state's context
            # title after search -> opinion navigation. Confirm the exact
            # numeric window still exists and the selected document still
            # carries the same Scholar case URL before any input, then use the
            # stronger Scholar case URL identity after selection instead of
            # comparing lagging titles.
            self._revalidate_window(window_id)
            _tree, _pre_title, pre_url = self._observe(window_id)
            if not scholar_case_url_matches(pre_url, opinion_url):
                raise RecoveryOutcomeError(
                    "The Scholar opinion changed before the copy.",
                    REASON_COPY_FAILED,
                )
            self._copy_key(window_id, "Ctrl+A")
            time.sleep(0.5)
            after_tree, _after_select_title, after_select_url = self._observe(window_id)
            if not scholar_case_url_matches(after_select_url, opinion_url):
                raise RecoveryOutcomeError(
                    "The Scholar opinion changed during copy.", REASON_COPY_FAILED
                )
            # The copy target must be document content, never an editable
            # address/search field. Fail safely when this cannot be
            # established from the observed tree.
            frame_index = scope_frame_index(after_tree, _after_select_title or title)
            if frame_index is None or not document_copy_target_confirmed(
                scope_selected_document(
                    after_tree,
                    _frame_nodes(after_tree, frame_index),
                )
            ):
                raise RecoveryOutcomeError(
                    "The copy target could not be confirmed as the opinion document.",
                    REASON_COPY_FAILED,
                )

            self._copy_key(window_id, "Ctrl+C")
            _tree, _title, copied_url = self._observe(window_id)
            if not scholar_case_url_matches(copied_url, opinion_url):
                raise RecoveryOutcomeError("The Scholar opinion changed while copying.", REASON_COPY_FAILED)

            return self._outcome(
                "copied",
                "Copied the Scholar opinion.",
                source_url=opinion_url,
                official_citation=match.official_citation,
            )
        except RecoveryBusyError:
            return self._outcome(
                "failed",
                "Another Scholar recovery is already running.",
                reason_code=REASON_BUSY,
            )
        except BrowserRecoveryError as exc:
            return self._outcome("failed", str(exc), reason_code=getattr(exc, "reason_code", ""))
        except (ComputerUseMCPError, OSError) as exc:
            if self._is_cancelled():
                return self._outcome("failed", "Scholar recovery was cancelled.", reason_code=REASON_CANCELLED)
            if self._stage == STAGE_DESKTOP:
                source = computer_use_source(os.environ)
                reason = f"runtime_{source}" if source in {"disabled", "missing"} else "runtime_incompatible"
                return self._outcome("failed", STEPS[reason], reason_code=reason)
            detail = str(exc) if isinstance(exc, ComputerUseInspectionError) else f"The browser operation failed ({type(exc).__name__})."
            return self._outcome("failed", detail,
                                 reason_code=REASON_INSPECTION_INCOMPLETE)
        finally:
            self._return_focus_if_appropriate()
            if external_lock is None:
                lock.release()
            if self._owns_client and self.client is not None:
                try:
                    self.client.close()
                except Exception:
                    self.client.terminate()

    def _return_focus_if_appropriate(self) -> None:
        """Return to the initiator without overriding a deliberate switch."""
        if (
            self.client is None
            or self._final_outcome == "blocked"
            or self._origin_window_id is None
            or self._target_window_id is None
            or self._origin_window_id == self._target_window_id
        ):
            return
        try:
            payload = self.client.focused_window()
            focused = payload.get("focused_window")
            if not isinstance(focused, Mapping):
                return
            if focused.get("window_id") != self._target_window_id:
                return
            self.client.activate_window(window_id=self._origin_window_id)
        except (ComputerUseMCPError, OSError):
            # Focus restoration is best-effort and must never change the
            # recovery/import outcome.
            return

    def _revalidate_window(self, window_id: int) -> str:
        windows = self.client.list_windows().get("windows") or []
        for window in windows:
            if window.get("window_id") == window_id:
                return str(window.get("title") or "")
        raise RecoveryOutcomeError(
            "The Scholar window disappeared before input.", REASON_COPY_FAILED
        )

    def cancel(self) -> None:
        if self.client is not None:
            self.client.cancel()


def _tree_text(tree: Sequence[Mapping[str, Any]]) -> str:
    return " ".join(node_full_text(node) for node in tree)


_FRONT_MATTER_NODE_LIMIT = 48
_FRONT_MATTER_MAX_CHARS = 600


def front_matter_text(tree: Sequence[Mapping[str, Any]]) -> str:
    """Return bounded front-matter identity text from a scoped page.

    Opinion identity is corroborated from the front matter only — the first
    short run of meaningful nodes (title, reporter line, docket, filing date)
    — so deep opinion body text can never influence, or be exposed by, the
    validation. The text is used for matching only and is never logged.
    """
    parts: list[str] = []
    collected = 0
    # AT-SPI snapshots are breadth-first. Traverse parent/child order instead:
    # otherwise a nested caption/docket comes *after* body paragraphs and falls
    # outside the front-matter bound. Never search the whole opinion for it.
    indexes = {node.get("index") for node in tree}
    children: dict[Any, list[Mapping[str, Any]]] = {}
    roots = []
    for node in tree:
        parent = node.get("parent_index")
        if parent not in indexes:
            roots.append(node)
        else:
            children.setdefault(parent, []).append(node)
    pending = list(reversed(roots))
    visited = set()
    while pending:
        node = pending.pop()
        index = node.get("index")
        if index in visited:
            continue
        visited.add(index)
        pending.extend(reversed(children.get(index, [])))
        # Names and text often duplicate one another, while container text is
        # only embedded-object placeholders; neither should consume the bound.
        raw_text = (node_name(node) or node_text(node)).replace("\ufffc", " ")
        text = re.sub(r"\s+", " ", raw_text).strip()
        if not text or text in parts:
            continue
        separator_size = int(bool(parts))
        remaining = _FRONT_MATTER_MAX_CHARS - collected - separator_size
        if remaining <= 0:
            break
        text = text[:remaining]
        parts.append(text)
        collected += len(text) + separator_size
        if (
            len(parts) >= _FRONT_MATTER_NODE_LIMIT
            or collected >= _FRONT_MATTER_MAX_CHARS
        ):
            break
    return " ".join(parts)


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


def find_result_link(
    tree: Sequence[Mapping[str, Any]],
    scoped: Sequence[Mapping[str, Any]],
    expected_citation: str,
    case_name: str,
    *,
    docket_number: str = "",
    filing_year: str = "",
) -> Mapping[str, Any] | None:
    """Backward-compatible wrapper around :func:`find_result_matches`.

    Returns the single qualifying result's semantic link, or ``None`` when no
    result — or more than one — qualifies.
    """
    matches = find_result_matches(
        tree,
        scoped,
        expected_citation,
        case_name,
        docket_number=docket_number,
        filing_year=filing_year,
    )
    return matches[0].link if len(matches) == 1 else None


def run_scholar_recovery(
    request: ScholarRecoveryRequest,
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    progress: ProgressCallback | None = None,
    cancelled: CancelCallback | None = None,
    lock: RecoveryLock | None = None,
) -> ScholarRecoveryOutcome:
    """Run the deterministic Scholar recovery state machine.

    This is the one desktop-recovery entry point. It returns one of the
    ``copied`` / ``not_found`` / ``blocked`` / ``failed`` outcomes without ever
    launching a model. When ``lock`` is an already-held :class:`RecoveryLock`
    (supplied by the shared recovery service), the job reuses it instead of
    acquiring its own so the lock can span clipboard capture and persistence.
    """
    job = ScholarRecoveryJob(
        request,
        timeout=timeout,
        progress=progress,
        cancelled=cancelled,
        lock=lock,
    )
    return job.run()


__all__ = [
    "BrowserRecoveryError",
    "CancelCallback",
    "DEFAULT_TIMEOUT_SECONDS",
    "PageClassification",
    "ProgressCallback",
    "REASON_AMBIGUOUS_RESULTS",
    "REASON_BUSY",
    "REASON_CANCELLED",
    "REASON_CHALLENGE_CAPTCHA",
    "REASON_CHALLENGE_CONSENT",
    "REASON_CHALLENGE_LOGIN",
    "REASON_CHALLENGE_TRAFFIC",
    "REASON_COPY_FAILED",
    "REASON_IDENTITY_MISMATCH",
    "REASON_INSPECTION_INCOMPLETE",
    "REASON_NO_MATCHING_RESULT",
    "REASON_PAGE_LOAD_TIMEOUT",
    "RecoveryBusyError",
    "RecoveryLock",
    "RecoveryOutcomeError",
    "STAGE_COPY",
    "STAGE_DESKTOP",
    "STAGE_LAUNCH",
    "STAGE_OPINION",
    "STAGE_SEARCH",
    "ScholarRecoveryJob",
    "ScholarRecoveryOutcome",
    "ScholarRecoveryRequest",
    "classify_page",
    "detect_barrier",
    "document_copy_target_confirmed",
    "find_result_link",
    "find_result_matches",
    "find_scholar_url",
    "is_scholar_case_url",
    "node_full_text",
    "node_name",
    "node_text",
    "normalize_match_token",
    "normalize_recovery_query",
    "request_from_query",
    "result_block_text",
    "run_scholar_recovery",
    "scholar_case_url_matches",
    "scholar_search_url_matches",
    "scope_frame_index",
    "scope_selected_document",
    "validated_filing_year",
    "validate_recovery_result",
]
