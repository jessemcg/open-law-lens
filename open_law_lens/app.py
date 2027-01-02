from __future__ import annotations

import contextlib
from concurrent.futures import CancelledError
from contextvars import ContextVar
from functools import wraps
import json
import os
import re
import signal
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import weakref
from dataclasses import dataclass, field, replace
from hashlib import sha256
from importlib import resources
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import quote_plus

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango  # type: ignore

Vte = None
try:
    gi.require_version("Vte", "3.91")
    from gi.repository import Vte as VteModule  # type: ignore

    Vte = VteModule
except (ImportError, ValueError):
    Vte = None

from . import APP_ID, APP_NAME
from .agent import (
    CaseTextSource,
    QuoteTarget,
    PiSessionSnapshot,
    PiSessionSnapshotCache,
    extract_quoted_phrases,
    find_latest_pi_session_log_for_cwd,
    quote_match_spans,
    resolved_agent_quote_spans,
)
from .answer_rendering import PreparedAnswer, prepare_answer
from .answer_tables import table_layouts, table_lines
from .reader_outline import OutlineSource
from .reader_history import Brief, CurrentDocument, Enactment, Key, Position, ReaderHistory, SavedAnswer
from .reader_outline_view import OUTLINE_CSS, READER_NEUTRAL_HIGHLIGHT_BG, ReaderOutline, navigate
from .answer_table_view import install_tables, text_iter_at_point
from .authority_resolver import (
    CaseIdentity, case_identity_agrees, find_durable_case_by_citation,
    first_authority_candidate, is_known_unpublished, parse_case_identity,
)
from .cache import cluster_id_from_cluster, resource_id_from_url
from .cli_commands import CLI_COMMANDS
from .client import (
    CALIFORNIA_CASE_COURT_IDS,
    CourtListenerClient,
    CourtListenerError,
    CourtListenerAuthenticationRequired,
    CourtListenerSearchResult,
    FormattedCitation,
    cluster_short_title,
    cluster_citation_line,
    cluster_title,
    dedupe_case_clusters,
    format_official_california_citation,
    format_published_slip_opinion_citation,
    search_result_full_citation,
    us_long_date,
)
from .case_suggestions import (
    CaseSuggestion,
    case_suggestions_from_library,
    load_concordance_case_suggestions,
    load_concordance_rule_suggestions,
    load_concordance_statute_suggestions,
    matching_case_suggestions,
    merge_case_suggestions,
    resolve_case_lookup_text,
)
from .citation_links import (
    CitationContext,
    collect_authority_links,
    CitedCaseLink,
    CitationStyleSpan,
    RuleLink,
    StatuteLink,
    citation_italic_spans,
    cited_case_links,
    cited_rule_links,
    cited_statute_links,
    cluster_citation_texts,
)
from .citation_model import bare_official_citation, official_citation_from_cluster, official_citation_parts_from_cluster
from .config import (
    AGENT_PROFILE_ASSESS_ARGUMENT,
    REVIEW_TASKS,
    TASK_SCRUTINIZE,
    AGENT_PROFILE_LAW,
    AGENT_PROFILE_PRIOR_BRIEFS,
    AGENT_PROFILE_RESEARCH_CACHE,
    AGENT_PROFILE_ROUTER,
    AGENT_PROFILE_SUBSEQUENT_TREATMENT,
    AppConfig,
    DEFAULT_LINKED_TEXT_COLOR,
    DEFAULT_SEARCH_MATCH_COLOR,
    PiAgentProfile,
    concordance_file_path,
    coerce_reader_font_size,
    courtlistener_token,
    load_config,
    normalize_reader_font_family,
    normalize_search_color,
    reader_font_css,
    READER_FONT_FAMILY_OPTIONS,
    save_config,
)
from . import agent_prompts, argument_analysis, law_session, task_prerequisites
from .authority_qa import (
    DOCUMENT_LABELS, AuthorityIdentity, AuthorityQA, AuthorityQuoteAnchor, AuthoritySource,
    authority_source, reader_document,
)
from .current_case import (
    CurrentCaseDocument,
    CurrentCaseError,
    CurrentCaseSocf,
    current_case_socf,
    current_case_socf_odt,
    find_current_case_documents,
    read_current_case,
    resolve_case_dir,
)
from .dbus_commands import DBUS_COMMAND_GROUPS, DbusCommand, dbus_action_command
from .external_import import (
    build_external_import_cluster,
    clean_imported_opinion_text,
    imported_case_name_from_text,
    normalize_official_citation,
    repair_reporter_only_cluster_name,
    validated_import_official_citation,
)
from .fact_patterns import (
    FactPatternDocument,
    FactPatternError,
    FactPatternExport,
    FactPatternHeading,
    export_fact_pattern,
    extract_fact_pattern_document,
)
from .launch_request import pop_open_authority_request
from .library import (
    DisplayText,
    PageMarker,
    ResearchSet,
    normalize_display_quote_stacks,
    normalize_display_parenthesis_spacing,
    opinion_display_text,
)
from .scholar_recovery_service import OUTCOME_BUSY, OUTCOME_CANCELLED, recover_official_copy, recovery_presentation
from .official_import import persist_official_opinion
from .opinion_formatting import DisplayStyleSpan, closing_parenthesis_spans, resolve_reader_headings
from .pi_runtime import (
    PiModel,
    PiRuntimeCatalog,
    PiRuntimeError,
    available_pi_runtime_catalog,
    clamp_pi_thinking_level,
    find_pi_executable,
    find_pi_node_executable,
)
from .brief_case_search import BriefCaseMatcher
from .prior_briefs import (
    DEFAULT_PRIOR_BRIEFS_DIR, PriorBrief, PriorBriefError, PriorBriefLibrary,
    prior_briefs_dir,
)
from .quality import OfficialPaginationQuality, official_pagination_quality
from .reader_footnotes import FootnoteLink, OpinionIndex, build_opinion_index, document_footnotes, selection_pinpoint
from .reader_highlights import (
    ReaderHighlight,
    resolved_reader_highlights,
    toggle_reader_highlight,
)
from .scholar_search import build_scholar_search_url
from .slip_opinions import (
    DEFAULT_SLIP_OPINION_MAX_AGE_DAYS,
    SlipOpinionError,
    SlipOpinionResult,
    case_number_from_cluster,
    display_from_payload,
    normalize_case_number,
    slip_opinion_pdf_path,
    slip_metadata_from_display,
    slip_result_to_payload,
)
from .agent_followup import (
    FollowUpBusy,
    FollowUpClient,
    FollowUpEndpoint,
    FollowUpError,
    FollowUpProtocolError,
    FollowUpUnavailable,
    FollowUpUncertain,
    create_followup_runtime,
    normalize_submit_text,
    remove_followup_runtime,
    text_transport_error,
    validate_endpoint,
)
from .speech import DEFAULT_SPEECH_QUESTION_FILE, normalize_speech_question_text
from .storage import (
    SOURCE_PROVIDER_CALIFORNIA_COURTS,
    displayed_case_source_provider,
    source_provider_label,
    normalize_source_provider,
)
from .rules import (
    CaliforniaRulesError,
    RuleCitation,
    parse_rule_citation,
    rule_pinpoint_citation,
    rule_subdivisions_for_range,
)
from .statutes import (
    LegInfoError,
    StatuteCitation,
    is_unqualified_statute_reference,
    parse_statute_citation,
    statute_display_citation,
    statute_pinpoint_citation,
    statute_subdivisions_for_range,
    statute_title,
)
from .reader_find import ReaderFind
from .reader_jobs import Annotation, Decorations, Extraction, Section
from .reader_processes import ReaderProcesses
from .text_formatting import normalize_malformed_quote_stacks, smart_quote_display_text
from .web_import import ExtractedWebpage, extract_webpage_text


from .paths import RESOURCE_ROOT as PROJECT_DIR, execution_env, workspace_root, standalone

AGENT_WRAPPER = PROJECT_DIR / "scripts" / "open-law-lens-agent-vte.sh"
AGENT_FOLLOWUP_EXTENSION = (
    PROJECT_DIR / ".pi" / "extensions" / "open-law-lens-followup-bridge.ts"
)
READER_BG = "#ffffff"
READER_FG = "#000000"
READER_MASTHEAD_BG = "#f5f6f7"
READER_MASTHEAD_DIVIDER = "#dfe2e5"
READER_MASTHEAD_METADATA_FG = "#4d5866"
READER_MASTHEAD_SOURCE_FG = "#626c77"
READER_MASTHEAD_TITLE_FONT_SIZE_PT = 13
READER_MASTHEAD_METADATA_FONT_SIZE_PT = 10.5
READER_MASTHEAD_SOURCE_FONT_SIZE_PT = 9.5
READER_PAGE_MARKER_FG = "#344054"
READER_PAGE_MARKER_SCALE = 0.9
READER_RENDER_TEXT_CHUNK_SIZE = 8000
READER_RENDER_TAG_CHUNK_SIZE = 250
READER_SCROLL_MAX_ATTEMPTS = 4
READER_SCROLL_RETRY_MS = 50
AGENT_PANEL_MIN_HEIGHT = 260
AGENT_ANSWER_MIN_HEIGHT = 36
AGENT_ANSWER_HEIGHT_PADDING = 4
AGENT_HEIGHT_DIVISOR = 4
AGENT_SUBVIEW_ANSWER = "answer"
AGENT_SUBVIEW_SESSION = "session"
AGENT_MODE_GENERAL = "general"
AGENT_MODE_AUTHORITY = "authority"
AGENT_MODE_LAW_SESSION = 'law_session'
AGENT_MODE_BRIEF = "brief"
AGENT_MODE_APPEAL = "appeal"
QUERY_MODE_BRIEF_SEARCH = "brief_search"
FILING_TASK_DESCRIPTION = 'Check a filing’s arguments against the law and record.'
QUERY_MODE_LABELS = {
    AGENT_MODE_GENERAL: "Law",
    AGENT_MODE_AUTHORITY: "This Document",
    AGENT_MODE_BRIEF: "Prior Briefs",
    QUERY_MODE_BRIEF_SEARCH: "Search Briefs",
    AGENT_MODE_APPEAL: "Case Question",
}
QUERY_MODE_PRESENTATION = {
    AGENT_MODE_GENERAL: {
        "placeholder": "Ask a question…",
        "description": "Ask about the displayed document, governing law, or your prior briefs. Document questions send the displayed text to the answering model.",
        "submit": "Ask",
    },
    QUERY_MODE_BRIEF_SEARCH: {
        "placeholder": "Search an exact phrase across prior briefs",
        "description": "Exact-phrase local search; does not use the Agent.",
        "submit": "Search",
    },
    AGENT_MODE_APPEAL: {
        "placeholder": "Enter the precise legal question for this case",
        "description": "Assess this question against the current case or selected fact pattern; press Enter.",
        "submit": "Assess",
    },
}
PI_MODEL_DROPDOWN_WIDTH_CHARS = 64
PI_MODEL_DROPDOWN_MAX_WIDTH_CHARS = 80
AGENT_PROFILE_BY_MODE = {
    AGENT_MODE_LAW_SESSION: AGENT_PROFILE_LAW,
    AGENT_MODE_GENERAL: AGENT_PROFILE_LAW,
    AGENT_MODE_AUTHORITY: AGENT_PROFILE_RESEARCH_CACHE,
    AGENT_MODE_BRIEF: AGENT_PROFILE_PRIOR_BRIEFS,
    AGENT_MODE_APPEAL: AGENT_PROFILE_ASSESS_ARGUMENT,
}
LAW_BADGES = {
    AGENT_PROFILE_LAW: ('Research', 'Researches governing law using external legal authorities.'),
    AGENT_PROFILE_RESEARCH_CACHE: ('Document', 'Answers only from the document displayed when you asked.'),
    AGENT_PROFILE_PRIOR_BRIEFS: ('Briefs', 'Searches and compares your indexed prior briefs.'),
}
PRIOR_BRIEF_MARKDOWN_LINK_RE = re.compile(
    r"\[([^\]\n]+)\]\(open-law-lens://prior-brief/([a-fA-F0-9]{16,64})\)"
)
GOOGLE_SCHOLAR_CASE_SEARCH_TEMPLATE = "https://scholar.google.com/scholar?hl=en&as_sdt=6,33&q={query}"
GOOGLE_SCHOLAR_CASE_LAW_HOME_URL = "https://scholar.google.com/scholar?hl=en&as_sdt=6,33"
EXTERNAL_URL_RE = re.compile(r"https?://\S+")
OFFICIAL_PAGINATION_NOT_FOUND_TITLE = "Official Pagination Not Found"
OFFICIAL_PAGINATION_BASELINE_OFFER_MESSAGE = (
    "You can view this version, but page citations may not match the official reporter."
)
OFFICIAL_PAGINATION_NOT_FOUND_ONLY_MESSAGE = (
    "A version of this case with pagination from the official reporter was not found."
)
READER_PAGINATION_NONE = "none"
READER_PAGINATION_OFFICIAL = "official"
READER_PAGINATION_SLIP = "slip"
READER_CLIPBOARD_ICON = "clipboard-symbolic"
SEARCH_NEXT_PAGE_TARGET = "search-next-page"
AGENT_ANSWER_FONT_SIZE_PT = 14
SEARCH_RESULTS_FONT_SIZE_PT = 11
AGENT_ANSWER_LINE_HEIGHT = 1.25
AGENT_AI_PANEL_BG_COLOR = "alpha(@window_fg_color, 0.08)"
AGENT_ANSWER_TEXT_COLOR = "alpha(@window_fg_color, 0.68)"
AGENT_BLOCKQUOTE_LEFT_MARGIN = 24
AGENT_BLOCKQUOTE_RIGHT_MARGIN = 12
AGENT_BLOCKQUOTE_INDENT = 0
AGENT_BLOCKQUOTE_SPACING_PX = 4
AGENT_MARKDOWN_HEADING_SCALES = {
    1: 1.55,
    2: 1.3,
    3: 1.15,
    4: 1.05,
}


def _setup_pi_model_list_item(
    _factory: Gtk.SignalListItemFactory,
    list_item: Gtk.ListItem,
) -> None:
    label = Gtk.Label(xalign=0)
    label.set_width_chars(PI_MODEL_DROPDOWN_WIDTH_CHARS)
    label.set_max_width_chars(PI_MODEL_DROPDOWN_MAX_WIDTH_CHARS)
    label.set_wrap(True)
    label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    label.set_margin_top(6)
    label.set_margin_bottom(6)
    label.set_margin_start(12)
    label.set_margin_end(12)
    list_item.set_child(label)


def _bind_pi_model_list_item(
    _factory: Gtk.SignalListItemFactory,
    list_item: Gtk.ListItem,
) -> None:
    item = list_item.get_item()
    label = list_item.get_child()
    if isinstance(item, Gtk.StringObject) and isinstance(label, Gtk.Label):
        label.set_label(item.get_string())


def shared_agent_profile(config: AppConfig, task: str = AGENT_PROFILE_LAW) -> PiAgentProfile | None:
    """Resolve once for the prerequisite check and the corresponding new session."""
    if task not in REVIEW_TASKS:
        return config.agent_runtime_profile
    if task in config.deep_review_tasks:
        return config.deep_review_profile or config.agent_runtime_profile
    if task in config.quick_review_tasks:
        return config.quick_review_profile or config.agent_runtime_profile
    return config.agent_runtime_profile


@dataclass(frozen=True, slots=True)
class AgentRequest:
    generation: int
    config: AppConfig = field(repr=False)
    token: str = field(repr=False)
    profile: PiAgentProfile | None
    fact_pattern: Path | None = field(repr=False)
    catalog: PiRuntimeCatalog | None = field(default=None, repr=False)


def law_badge_tooltip(task: str, request: AgentRequest) -> str:
    """Describe the answering launch, never the selector or subsequent settings."""
    profile = request.profile
    catalog = request.catalog
    name, thinking = 'Pi default', 'Pi default'
    if profile is not None:
        name = f'{profile.model} — {profile.provider}'
        thinking = profile.thinking.capitalize() or thinking
        if catalog is not None:
            for model in catalog.models:
                if model.settings_key == (profile.provider, profile.model):
                    name = model.label
                    effort = profile.thinking or catalog.default_thinking_level
                    thinking = clamp_pi_thinking_level(model, effort).capitalize()
                    if not profile.thinking:
                        thinking += ' (inherited)'
                    break
    return f'{REVIEW_TASKS[task]}\nModel: {name}\nThinking: {thinking}\n{LAW_BADGES[task][1]}'


# Each preparation worker and its GTK callbacks retain their original request.
_AGENT_REQUEST: ContextVar[AgentRequest | None] = ContextVar("agent_request", default=None)


PI_SELECTION_ENV_KEYS = (
    "OPEN_LAW_LENS_PI_PROVIDER", "OPEN_LAW_LENS_PI_MODEL", "OPEN_LAW_LENS_PI_THINKING",
)


def _law_launch_resources_ready() -> bool:
    resources = (PROJECT_DIR / '.pi/SYSTEM.md', PROJECT_DIR / 'scripts/stage-pi-settings.py',
                 PROJECT_DIR / '.pi/extensions/open-law-lens-law-session.ts',
                 PROJECT_DIR / 'open_law_lens/law_command.py',
                 *(PROJECT_DIR / '.pi/skills' / name / 'SKILL.md'
                   for name in (*law_session.MODES, 'legal-researcher')))
    try:
        return (all(path.is_file() and os.access(path, os.R_OK) and path.stat().st_size for path in resources)
                and os.access(execution_env()['OPEN_LAW_LENS_CLI_BIN'], os.X_OK))
    except OSError:
        return False


def build_agent_launch_env(
    client: CourtListenerClient,
    prompt_path: Path,
    workspace: Path,
    mode: str,
    profile: PiAgentProfile | None = None,
    profile_key: str | None = None,
) -> dict[str, str]:
    pi_executable = find_pi_executable()
    env = {
        **execution_env(),
        "OPEN_LAW_LENS_AGENT_PROMPT_FILE": str(prompt_path),
        "OPEN_LAW_LENS_AGENT_WORKSPACE": str(workspace),
        "OPEN_LAW_LENS_AGENT_MODE": mode,
        "OPEN_LAW_LENS_AGENT_PROFILE_KEY": (
            profile_key or AGENT_PROFILE_BY_MODE.get(mode, "unknown")
        ),
        "OPEN_LAW_LENS_CACHE_DIR": str(workspace / "research-cache"),
        "OPEN_LAW_LENS_PROJECT_DIR": str(PROJECT_DIR),
        "OPEN_LAW_LENS_PI_BIN": pi_executable,
        "PI_CODING_AGENT_SESSION_DIR": str(workspace / "pi-sessions"),
    }
    pi_node = find_pi_node_executable(pi_executable)
    if pi_node:
        env["OPEN_LAW_LENS_PI_NODE_BIN"] = pi_node
        env["PATH"] = str(Path(pi_node).parent) + os.pathsep + env.get("PATH", os.defpath)
    for key in PI_SELECTION_ENV_KEYS:
        env.pop(key, None)
    if profile is not None:
        env["OPEN_LAW_LENS_PI_PROVIDER"] = profile.provider
        env["OPEN_LAW_LENS_PI_MODEL"] = profile.model
        env["OPEN_LAW_LENS_PI_THINKING"] = profile.thinking
    library = getattr(client, "library", None)
    library_path = getattr(library, "path", None)
    if mode in (AGENT_MODE_AUTHORITY, AGENT_MODE_LAW_SESSION, AGENT_PROFILE_ROUTER):
        env.update({
            "OPEN_LAW_LENS_LIBRARY_DB": str(workspace / "local-library.sqlite3"),
            "OPEN_LAW_LENS_PRIOR_BRIEFS_DB": str(workspace / "local-briefs.sqlite3"),
            "OPEN_LAW_LENS_PRIOR_BRIEFS_DIR": str(workspace / "local-briefs"),
            "OPEN_LAW_LENS_CONFIG": str(workspace / "local-config.json"),
            "OPEN_LAW_LENS_CASE_ROOTS": str(workspace / "local-cases"),
            "OPEN_LAW_LENS_CURRENT_CASE_FILE": str(workspace / "local-current-case"),
        })
        return env
    if library_path is not None:
        env["OPEN_LAW_LENS_LIBRARY_DB"] = str(Path(library_path).absolute())
    prior_brief_snapshot = workspace / "prior_briefs.sqlite3"
    if prior_brief_snapshot.is_file():
        env["OPEN_LAW_LENS_PRIOR_BRIEFS_DB"] = str(prior_brief_snapshot)
        env["OPEN_LAW_LENS_PRIOR_BRIEFS_DIR"] = str(workspace / "prior-brief-sources")
    return env


MARKDOWN_TOKEN_RE = re.compile(
    r"(\[([^\]\n]+)\]\(open-law-lens://prior-brief/([a-fA-F0-9]{16,64})\)"
    r"|\*\*((?:[^*\n]|\*[^*\n]+\*)+)\*\*|\*([^*\n]+)\*)"
)


BACKTICK_TOKEN_RE = re.compile(r"`([^`\n]+)`")
TERMINAL_DARK_FOREGROUND = "#f2f4f8"
TERMINAL_DARK_BACKGROUND = "#3d3d3d"
TERMINAL_LIGHT_FOREGROUND = "#20242c"
TERMINAL_LIGHT_BACKGROUND = "#f5f5f5"


def _rgba(spec: str) -> Gdk.RGBA:
    color = Gdk.RGBA()
    if not color.parse(spec):
        raise ValueError(f"Invalid color: {spec}")
    return color


def _apply_terminal_theme(terminal: Any) -> None:
    dark = Adw.StyleManager.get_default().get_dark()
    foreground = _rgba(TERMINAL_DARK_FOREGROUND if dark else TERMINAL_LIGHT_FOREGROUND)
    background = _rgba(TERMINAL_DARK_BACKGROUND if dark else TERMINAL_LIGHT_BACKGROUND)
    terminal.set_colors(foreground, background, [])
    terminal.set_color_background(background)
    terminal.set_color_foreground(foreground)
    terminal.set_clear_background(True)


@dataclass(frozen=True)
class ReaderMasthead:
    title: str
    metadata: str = ""


def _masthead_text(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _masthead_identity(value: str) -> str:
    return re.sub(r"[\W_]+", "", value.casefold())


def reader_masthead(title: object, metadata: object = "") -> ReaderMasthead:
    clean_title = _masthead_text(title)
    clean_metadata = _masthead_text(metadata)
    if not clean_title and clean_metadata:
        clean_title, clean_metadata = clean_metadata, ""
    if (
        clean_title
        and clean_metadata
        and _masthead_identity(clean_title) == _masthead_identity(clean_metadata)
    ):
        clean_metadata = ""
    return ReaderMasthead(clean_title, clean_metadata)


def case_reader_masthead(
    cluster: dict[str, Any],
    citation: FormattedCitation | None = None,
) -> ReaderMasthead:
    formatted = citation or format_official_california_citation(cluster)
    if formatted is not None:
        plain = _masthead_text(formatted.plain_text)
        short_title = _masthead_text(cluster_short_title(cluster))
        if plain.startswith(short_title) and (
            len(plain) == len(short_title)
            or plain[len(short_title)].isspace()
        ):
            remainder = plain[len(short_title) :].strip()
            reporter_citation = _masthead_text(cluster_citation_line(cluster))
            if (
                not remainder
                or remainder.startswith("(")
                or (reporter_citation and reporter_citation in remainder)
            ):
                return reader_masthead(short_title, remainder)
        metadata_start = plain.rfind(" (")
        if metadata_start > 0:
            return reader_masthead(
                plain[:metadata_start],
                plain[metadata_start + 1 :],
            )
        if plain:
            return reader_masthead(plain)
    return reader_masthead(cluster_title(cluster))


def statute_reader_masthead(statute: dict[str, Any]) -> ReaderMasthead:
    title = _masthead_text(statute.get("title"))
    citation = _masthead_text(statute.get("citation"))
    code_name = _masthead_text(statute.get("code_label"))
    section = _masthead_text(statute.get("section"))
    parsed = parse_statute_citation(citation) if citation else None
    if parsed is not None:
        section = section or parsed.section
        if not code_name:
            generated_title = statute_title(parsed)
            code_name = generated_title.rsplit(" section ", 1)[0]
    if not code_name and title:
        title_match = re.fullmatch(r"(.+?)\s+section\s+(.+)", title, flags=re.IGNORECASE)
        if title_match is not None:
            code_name = title_match.group(1)
            section = section or title_match.group(2)
    if code_name:
        return reader_masthead(code_name, f"§ {section}" if section else citation)
    if title:
        return reader_masthead(title, citation)
    return reader_masthead(citation)


def rule_reader_masthead(rule: dict[str, Any]) -> ReaderMasthead:
    title = _masthead_text(rule.get("title"))
    citation = _masthead_text(rule.get("citation"))
    rule_number = _masthead_text(rule.get("rule_number"))
    parsed = parse_rule_citation(citation) if citation else None
    if parsed is not None:
        rule_number = rule_number or parsed.rule_number
    if not rule_number and title:
        title_match = re.fullmatch(
            r"California Rules of Court,?\s+rule\s+([0-9.]+)",
            title,
            flags=re.IGNORECASE,
        )
        if title_match is not None:
            rule_number = title_match.group(1)
    if rule_number:
        return reader_masthead("California Rules of Court", f"Rule {rule_number}")
    if title:
        return reader_masthead(title, citation)
    return reader_masthead(citation)


def saved_answer_reader_masthead(
    answer: dict[str, Any],
    answer_entry: dict[str, Any],
) -> ReaderMasthead:
    workflow = (argument_analysis.AnalysisProvenance.from_payload(answer.get("argument_analysis"))
                or argument_analysis.PrepProvenance.from_payload(answer.get("brief_prep")))
    subtitle = answer.get("subtitle") or answer_entry.get("subtitle") or ""
    label = workflow.label if workflow else {
        'case': 'Research Cache answer', AGENT_MODE_AUTHORITY: 'This Document answer',
    }.get(str(answer.get('mode') or ''), '')
    return reader_masthead(
        answer.get("title") or answer_entry.get("title") or "Saved agent answer",
        " · ".join(filter(None, (label, subtitle))),
    )


def current_case_reader_masthead(case_name: str, document_title: str) -> ReaderMasthead:
    return reader_masthead(case_name or "Current Case", document_title)


def prior_brief_reader_masthead(brief: PriorBrief) -> ReaderMasthead:
    return reader_masthead(brief.title, us_long_date(brief.document_date))


@dataclass(frozen=True)
class CaseReaderPayload:
    generation: int
    cache_generation: int
    cluster_id: str
    cluster: dict[str, Any]
    opinion_ids: tuple[str, ...]
    text: str
    page_markers: list[PageMarker]
    style_spans: list[DisplayStyleSpan]
    italic_spans: list[CitationStyleSpan]
    cited_links: list[CitedCaseLink | StatuteLink | RuleLink | FootnoteLink]
    quality_eligible: bool
    quality_reason: str
    opinion_source: str
    source_provider: str
    source_url: str = ""
    pagination_mode: str = READER_PAGINATION_NONE
    slip_source_url: str = ""
    slip_case_number: str = ""
    authority: AuthoritySource | None = None
    opinion_ranges: tuple[tuple[int, int], ...] = ()
    footnotes: tuple[OpinionIndex, ...] = ()
    headings: tuple[tuple[int, int, int], ...] = ()
    history_token: int | None = None


@dataclass(frozen=True)
class EnactmentReaderPayload:
    authority: AuthoritySource
    data: dict[str, Any]


@dataclass(frozen=True, slots=True)
class DocumentReaderPayload:
    authority: AuthoritySource


AuthorityReaderPayload = CaseReaderPayload | EnactmentReaderPayload | DocumentReaderPayload
ReaderDisplay = CaseReaderPayload | Enactment | SavedAnswer | Brief | CurrentDocument | DocumentReaderPayload
READER_DIRECTIONS = ((-1, 'Back', 'Left', 'previous'), (1, 'Forward', 'Right', 'next'))


def build_enactment_authority(kind: str, data: dict[str, Any], *,
                              rendered: str | None = None) -> EnactmentReaderPayload | None:
    text = data.get('text')
    if not isinstance(text, str) or not text.strip():
        return None
    masthead = statute_reader_masthead(data) if kind == 'statute' else rule_reader_masthead(data)
    label = f'{masthead.title} {masthead.metadata}'.strip() or str(data.get('citation') or '')
    source = authority_source(
        kind, str(data.get(f'{kind}_id') or '').strip(), 'current-official-text', label,
        str(data.get('citation') or '').strip(),
        rendered if rendered is not None else smart_quote_display_text(normalize_malformed_quote_stacks(text)),
    )
    return EnactmentReaderPayload(source, dict(data)) if source else None


def _prior_brief_style_spans(brief: PriorBrief) -> list[DisplayStyleSpan]:
    return [
        DisplayStyleSpan(
            "heading" if heading.level == 1 else "brief-subheading",
            heading.start_offset,
            heading.end_offset,
        )
        for heading in brief.heading_spans
    ]


def _current_case_style_spans(
    document: FactPatternDocument,
) -> list[DisplayStyleSpan]:
    return [
        DisplayStyleSpan(
            "heading" if heading.level == 1 else "brief-subheading",
            heading.start_offset,
            heading.end_offset,
        )
        for heading in document.headings
    ]


def _normalize_current_case_document(
    document: FactPatternDocument,
) -> FactPatternDocument:
    display = normalize_display_quote_stacks(
        DisplayText(
            text=document.text,
            source_field="",
            page_markers=[],
            style_spans=[
                DisplayStyleSpan(
                    "socf-heading",
                    heading.start_offset,
                    heading.end_offset,
                )
                for heading in document.headings
            ],
        )
    )
    headings = tuple(
        FactPatternHeading(
            level=heading.level,
            text=display.text[span.start_offset:span.end_offset],
            start_offset=span.start_offset,
            end_offset=span.end_offset,
        )
        for heading, span in zip(
            document.headings,
            display.style_spans,
            strict=True,
        )
    )
    return FactPatternDocument(text=display.text, headings=headings)


@dataclass(frozen=True)
class PriorBriefPhraseGroup:
    brief: PriorBrief
    spans: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class LibrarySuggestionOpenResult:
    lookup_text: str
    cluster: dict[str, Any]
    cache_generation: int


@dataclass(frozen=True)
class AgentExternalUrlLink:
    url: str


@dataclass(frozen=True)
class LinkPressState:
    target: object
    x: float
    y: float


def strip_agent_legal_authority_backticks(text: str) -> str:
    def replace(match: re.Match[str]) -> str:
        content = match.group(1)
        if (
            cited_case_links(content)
            or cited_statute_links(content)
            or cited_rule_links(content)
            or citation_italic_spans(content)
        ):
            return content
        return match.group(0)

    return BACKTICK_TOKEN_RE.sub(replace, text)


def case_citation_context(cluster: dict[str, Any]) -> CitationContext:
    docket = cluster.get('docket')
    court = cluster.get('court_id') or cluster.get('court')
    if not court and isinstance(docket, dict):
        court = docket.get('court_id') or docket.get('court')
    if isinstance(court, dict):
        court = court.get('id') or court.get('resource_uri')
    court_id = str(court or '').rstrip('/').rsplit('/', 1)[-1]
    return CitationContext(california=(
        court_id in CALIFORNIA_CASE_COURT_IDS
        or any(re.search(r'\bCal\.', value) for value in cluster_citation_texts(cluster))
    ))


def build_case_reader_core(
    cluster: dict[str, Any],
    displays: list[DisplayText],
    *,
    generation: int = 0,
    cache_generation: int = 0,
    opinion_ids: tuple[str, ...] = (),
    displayed_opinion_ids: tuple[str, ...] = (),
    opinion_source: str = "",
    source_provider: str = "",
    source_url: str = "",
    pagination_mode: str = "",
    slip_source_url: str = "",
    slip_case_number: str = "",
    quality: OfficialPaginationQuality | None = None,
) -> CaseReaderPayload:
    text_parts: list[str] = []
    page_markers: list[PageMarker] = []
    style_spans: list[DisplayStyleSpan] = []
    text_length = 0
    opinion_ranges: list[tuple[int, int]] = []
    rendered_ids: list[str] = []
    rendered: list[DisplayText] = []
    for index, display in enumerate(displays):
        display = normalize_display_parenthesis_spacing(normalize_display_quote_stacks(display))
        if not display.text:
            continue
        if text_parts:
            text_parts.append("\n\n")
            text_length += 2
        base_offset = text_length
        text_parts.append(display.text)
        text_length += len(display.text)
        opinion_ranges.append((base_offset, text_length))
        rendered.append(display)
        rendered_ids.append(displayed_opinion_ids[index] if index < len(displayed_opinion_ids) else '')
        page_markers.extend(
            PageMarker(
                page_label=marker.page_label,
                marker_text=marker.marker_text,
                start_offset=base_offset + marker.start_offset,
                end_offset=base_offset + marker.end_offset,
                source_field=marker.source_field,
            )
            for marker in display.page_markers
        )
    headings = []
    text = smart_quote_display_text("".join(text_parts) or "No opinion text found.")
    quality = quality or official_pagination_quality(cluster, displays)
    resolved_pagination_mode = pagination_mode or (
        READER_PAGINATION_OFFICIAL if quality.eligible else READER_PAGINATION_NONE
    )
    provider = displayed_case_source_provider(cluster, explicit=source_provider)
    parts = official_citation_parts_from_cluster(cluster)
    opening = (int(parts[2]) if parts and parts[2].isdecimal()
               and resolved_pagination_mode == READER_PAGINATION_OFFICIAL else 0)
    indexes: list[OpinionIndex] = []
    for display, (start, end) in zip(rendered, opinion_ranges, strict=True):
        section = text[start:end]
        idx = build_opinion_index(replace(display, text=section), start, opening, provider)
        indexes.append(idx)
        excluded = [(note.body[0] - start, note.body[1] - start) for note in idx.notes]
        excluded.extend((a - start, b - start) for a, b in idx.marks)
        excluded.extend((n.start_offset, n.end_offset) for n in display.footnote_spans)
        excluded.extend((m.start_offset, m.end_offset) for m in display.page_markers)
        evidence = display.heading_evidence
        # Smart quotes change glyphs, not Unicode positions. Never rebase stale evidence.
        if (evidence and evidence.text == display.text and len(section) == len(display.text)
                and resolved_pagination_mode != READER_PAGINATION_SLIP):
            evidence = replace(evidence, text=section)
        else:
            evidence = None
        local = [s for s in display.style_spans if s.kind != 'heading']
        for heading in resolve_reader_headings(section, display.style_spans, evidence, excluded):
            headings.append((start + heading.start, start + heading.end, heading.level))
            kind = ('heading', 'heading-child', 'heading-deep')[min(heading.level, 3) - 1]
            local.extend(DisplayStyleSpan(kind, a, b) for a, b in heading.bold)
            if heading.separator:
                local.append(DisplayStyleSpan('heading-separator', *heading.separator))
        local.extend(closing_parenthesis_spans(section))
        style_spans.extend(DisplayStyleSpan(s.kind, start + s.start_offset, start + s.end_offset)
                           for s in local)
    citation = (format_published_slip_opinion_citation(cluster, case_number=slip_case_number)
                if resolved_pagination_mode == READER_PAGINATION_SLIP
                else format_official_california_citation(cluster))
    masthead = case_reader_masthead(cluster, citation)
    authority = authority_source(
        'case', cluster_id_from_cluster(cluster), f'{provider}:{resolved_pagination_mode}',
        masthead.title, masthead.metadata or cluster_citation_line(cluster) or slip_case_number, text,
        sections=tuple(opinion_ranges), opinion_ids=tuple(rendered_ids),
        markers=tuple((marker.start_offset, marker.end_offset) for marker in page_markers),
    )
    return CaseReaderPayload(
        generation=generation,
        cache_generation=cache_generation,
        cluster_id=cluster_id_from_cluster(cluster),
        cluster=cluster,
        opinion_ids=opinion_ids,
        text=text,
        page_markers=page_markers,
        style_spans=style_spans,
        italic_spans=[],
        cited_links=[],
        footnotes=tuple(indexes),
        headings=tuple(headings),
        quality_eligible=quality.eligible,
        quality_reason=quality.reason,
        opinion_source=opinion_source,
        source_provider=provider,
        opinion_ranges=tuple(opinion_ranges),
        authority=authority,
        source_url=source_url,
        pagination_mode=resolved_pagination_mode,
        slip_source_url=slip_source_url,
        slip_case_number=slip_case_number,
    )


def case_annotation(core: CaseReaderPayload) -> Annotation:
    return Annotation(core.text, case_citation_context(core.cluster), tuple(cluster_citation_texts(core.cluster)),
                      tuple(Section(idx.bounds, idx.occupied(), idx.links) for idx in core.footnotes))


def assemble_case(core: CaseReaderPayload, result: Decorations) -> CaseReaderPayload:
    return replace(core, italic_spans=list(result.italics), cited_links=list(result.links))


def build_case_reader_payload(cluster: dict[str, Any], displays: list[DisplayText], **options) -> CaseReaderPayload:
    core = build_case_reader_core(cluster, displays, **options)
    return assemble_case(core, case_annotation(core).run())


@dataclass
class _CaseRender:
    core: CaseReaderPayload
    request: object
    final: CaseReaderPayload | None = None
    styled: bool = False
    applying: bool = False
    warning: bool = False


def reader_continuation(callback):
    """A guarded result may synchronously select a sidebar row or start another load."""
    @wraps(callback)
    def resume(self, *args, **kwargs):
        previous = getattr(self, '_continuing_request', None)
        self._continuing_request = getattr(self, '_reader_request', None)
        try:
            return callback(self, *args, **kwargs)
        finally:
            self._continuing_request = previous
    return resume


def tag_batch(items, start, apply, *, limit=READER_RENDER_TAG_CHUNK_SIZE):
    deadline = time.monotonic() + .004
    end = min(start + limit, len(items))
    for index in range(start, end):
        apply(index, items[index])
        if time.monotonic() >= deadline:
            return index + 1
    return end


class DbusCommandsWindow(Adw.ApplicationWindow):
    def __init__(self, parent: "OpenLawLensWindow") -> None:
        super().__init__(application=parent.get_application(), title="D-Bus Commands")
        self.parent_window = parent
        self.set_transient_for(parent)
        self.set_default_size(900, 560)
        self.set_resizable(True)
        self._build_ui()

    def _build_ui(self) -> None:
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.add_css_class("flat")
        header.set_title_widget(
            Adw.WindowTitle(title="D-Bus Commands", subtitle="Run or copy Open Law Lens actions")
        )
        view.add_top_bar(header)

        page = Adw.PreferencesPage()
        intro = Adw.PreferencesGroup(
            title="How to use",
            description=(
                "Use Run to trigger an action inside Open Law Lens. "
                "Use Copy Command to place the GApplication call on your clipboard."
            ),
        )
        page.add(intro)

        for group_title, commands in DBUS_COMMAND_GROUPS:
            group = Adw.PreferencesGroup(title=group_title)
            group.add_css_class("list-stack")
            page.add(group)
            for command in commands:
                group.add(self._build_command_row(command))

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_child(page)
        view.set_content(scroller)
        self.set_content(view)

    def _build_command_row(self, command: DbusCommand) -> Adw.ActionRow:
        row = Adw.ActionRow(
            title=command.title,
            subtitle=f"{command.action_name} - {command.description}",
        )
        row.set_activatable(False)

        suffix = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)

        run_button = Gtk.Button(label="Run")
        run_button.add_css_class("suggested-action")
        run_button.add_css_class("flat")
        run_button.connect("clicked", self._on_run_clicked, command.action_name)
        suffix.append(run_button)

        copy_button = Gtk.Button(label="Copy Command")
        copy_button.add_css_class("flat")
        copy_button.add_css_class("link")
        copy_button.connect("clicked", self._on_copy_clicked, command.action_name)
        suffix.append(copy_button)

        row.add_suffix(suffix)
        return row

    def _on_run_clicked(self, _button: Gtk.Button, action_name: str) -> None:
        app = self.get_application()
        if app is None or app.lookup_action(action_name) is None:
            self.parent_window._set_status(f"Action not available: {action_name}")
            return
        app.activate_action(action_name, None)

    def _on_copy_clicked(self, _button: Gtk.Button, action_name: str) -> None:
        app = self.get_application()
        object_path = app.get_dbus_object_path() if app else None
        if object_path:
            command = dbus_action_command(action_name, object_path=object_path)
        else:
            command = dbus_action_command(action_name)
        display = Gdk.Display.get_default()
        if display:
            display.get_clipboard().set(command)
            self.parent_window._set_status("D-Bus command copied to clipboard.")


class CliCommandsWindow(Adw.ApplicationWindow):
    def __init__(self, parent: "OpenLawLensWindow") -> None:
        super().__init__(application=parent.get_application(), title="CLI Commands")
        self.parent_window = parent
        self.set_transient_for(parent)
        self.set_default_size(900, 560)
        self._build_ui()

    def _build_ui(self) -> None:
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.add_css_class("flat")
        header.set_title_widget(Adw.WindowTitle(title="CLI Commands"))
        view.add_top_bar(header)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.set_margin_top(16)
        outer.set_margin_bottom(16)
        outer.set_margin_start(16)
        outer.set_margin_end(16)

        intro = Gtk.Label(
            label=(
                "Run these from the OpenLawLens project directory. "
                "Extract commands print JSON by default; add --text to print only the authority text."
            ),
            xalign=0,
        )
        intro.set_wrap(True)
        outer.append(intro)

        command_list = Gtk.ListBox()
        command_list.add_css_class("boxed-list")
        command_list.set_selection_mode(Gtk.SelectionMode.NONE)
        for command in CLI_COMMANDS:
            row = Gtk.ListBoxRow()
            row.set_activatable(False)
            row.set_selectable(False)
            row.set_child(self._build_command_row(command))
            command_list.append(row)
        outer.append(command_list)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_child(outer)
        view.set_content(scroller)
        self.set_content(view)

    def _build_command_row(self, command: Any) -> Gtk.Widget:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        row.set_margin_top(10)
        row.set_margin_bottom(10)
        row.set_margin_start(12)
        row.set_margin_end(12)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        text_box.set_hexpand(True)

        title = Gtk.Label(label=command.title, xalign=0)
        title.add_css_class("heading")
        title.set_wrap(True)
        text_box.append(title)

        name = Gtk.Label(label=command.name, xalign=0)
        name.add_css_class("monospace")
        name.add_css_class("dim-label")
        name.set_selectable(True)
        text_box.append(name)

        description = Gtk.Label(label=command.description, xalign=0)
        description.set_wrap(True)
        description.set_selectable(True)
        text_box.append(description)

        example = Gtk.Label(label=command.example, xalign=0)
        example.add_css_class("monospace")
        example.set_wrap(True)
        example.set_selectable(True)
        text_box.append(example)

        row.append(text_box)

        copy_button = Gtk.Button(icon_name="edit-copy-symbolic")
        copy_button.add_css_class("flat")
        copy_button.set_tooltip_text(f"Copy {command.name} example")
        copy_button.set_valign(Gtk.Align.CENTER)
        copy_button.connect("clicked", self._on_copy_cli_command_clicked, command.example)
        row.append(copy_button)
        return row

    def _on_copy_cli_command_clicked(self, _button: Gtk.Button, command: str) -> None:
        display = Gdk.Display.get_default()
        if display is None:
            self.parent_window._set_status("Could not access clipboard.")
            return
        display.get_clipboard().set(command)
        self.parent_window._set_status("CLI command copied to clipboard.")


from .app_update import add_update_row, settings_draft
from .settings_session import SettingsSession, close_settings_before_parent


MODEL_PROFILE_LABELS = {"default": "Default", "quick": "Quick Review", "deep": "Deep Review"}
MODEL_PROFILE_KEYS = tuple(MODEL_PROFILE_LABELS)


class SettingsWindow(Adw.ApplicationWindow):
    def __init__(self, parent: "OpenLawLensWindow") -> None:
        super().__init__(application=parent.get_application())
        self.parent_window = parent
        self.set_title("Settings")
        self.set_default_size(900, 720)
        self.set_modal(False)
        config = load_config()
        self._loaded_config = config
        self._profile_drafts = {
            "default": config.agent_runtime_profile,
            "quick": config.quick_review_profile,
            "deep": config.deep_review_profile,
        }
        # An absent assignment uses Default; a task can have only one owner.
        self._task_assignments = {
            **dict.fromkeys(config.quick_review_tasks, "quick"),
            **dict.fromkeys(config.deep_review_tasks, "deep"),
        }
        self._editing_profile = "default"
        self._catalog_error = ""
        self._pi_model_options: list[PiModel | None] = []
        self._pi_thinking_options: list[str] = []
        self._pi_runtime_catalog: PiRuntimeCatalog | None = None
        self._pi_models_loading = True
        self._pi_model_generation = 0
        self._pi_model_applying = False
        self._pi_model_closed = False
        self._open_update_choosers = 0
        self.connect("close-request", self._on_settings_close_request)

        toolbar_view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title="Settings"))
        header.add_css_class("flat")
        save_button = Gtk.Button(label="Save")
        save_button.add_css_class("flat")
        save_button.connect("clicked", self._on_save_clicked)
        header.pack_end(save_button)
        toolbar_view.add_top_bar(header)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        root.set_margin_top(18)
        root.set_margin_bottom(12)
        root.set_margin_start(18)
        root.set_margin_end(18)
        root.set_vexpand(True)

        # Like Focus, every category is a row in ONE shared boxed list.
        # Creating a PreferencesGroup per row would instead make separate cards.
        categories_group = Adw.PreferencesGroup()
        categories_group.add_css_class("list-stack")
        categories_group.set_hexpand(True)
        root.append(categories_group)

        self.settings_categories: dict[str, Adw.ExpanderRow] = {}
        for title, subtitle in (
            ("General", "CourtListener and source locations"),
            ("Display", "Case view font and size"),
            ("Highlights", "Search matches and linked text"),
            ("Agent Model", "Default model and optional review profiles"),
        ):
            category = Adw.ExpanderRow(title=title, subtitle=subtitle)
            category.set_expanded(False)
            categories_group.add(category)
            self.settings_categories[title] = category
        skills_row = Adw.ActionRow(title="Research Skills")
        folder_button = Gtk.Button(valign=Gtk.Align.CENTER)
        folder_button.set_child(Gtk.Label(label="Open Folder"))
        folder_button.update_property([Gtk.AccessibleProperty.LABEL], ["Open Research Skills Folder"])
        folder_button.connect("clicked", self._on_open_research_skills)
        skills_row.add_suffix(folder_button)
        categories_group.add(skills_row)
        self._app_update = add_update_row(self, categories_group.add, lambda: self.parent_window, self._update_blocked)
        general = self.settings_categories["General"]
        display = self.settings_categories["Display"]
        highlights = self.settings_categories["Highlights"]

        self.token_row = self._build_token_row()
        self.token_row.set_text(config.courtlistener_token)
        general.add_row(self.token_row)

        reader_font_adjustment = Gtk.Adjustment(
            value=config.reader_font_size_pt,
            lower=8,
            upper=48,
            step_increment=1,
            page_increment=2,
        )
        self.reader_font_size_row = Adw.SpinRow(
            title="Case View Font Size (pt)",
            adjustment=reader_font_adjustment,
        )
        self.reader_font_size_row.set_digits(0)
        display.add_row(self.reader_font_size_row)

        self.reader_font_family_values = [name for name, _css in READER_FONT_FAMILY_OPTIONS]
        self.reader_font_family_row = Adw.ComboRow(title="Case View Font")
        self.reader_font_family_row.set_model(Gtk.StringList.new(self.reader_font_family_values))
        try:
            selected_index = self.reader_font_family_values.index(config.reader_font_family)
        except ValueError:
            selected_index = 0
        self.reader_font_family_row.set_selected(selected_index)
        display.add_row(self.reader_font_family_row)

        self.search_match_color_row, self.search_match_color_control = self._build_search_color_row(
            "Search Match Color", config.search_match_color
        )
        highlights.add_row(self.search_match_color_row)
        self.linked_text_color_row, self.linked_text_color_control = self._build_search_color_row(
            "Linked Text Color", config.linked_text_color
        )
        highlights.add_row(self.linked_text_color_row)

        self.concordance_row = Adw.EntryRow(title="Concordance file")
        self.concordance_row.set_text(config.concordance_file_path)
        self._add_concordance_row_buttons()
        general.add_row(self.concordance_row)

        self.prior_briefs_folder_row = Adw.EntryRow(title="Prior Briefs Folder")
        self.prior_briefs_folder_row.set_text(
            config.prior_briefs_folder or str(DEFAULT_PRIOR_BRIEFS_DIR)
        )
        choose_folder_button = Gtk.Button(icon_name="folder-open-symbolic")
        choose_folder_button.add_css_class("flat")
        choose_folder_button.set_tooltip_text("Choose Prior Briefs Folder")
        choose_folder_button.connect("clicked", self._on_choose_prior_briefs_folder)
        self.prior_briefs_folder_row.add_suffix(choose_folder_button)
        reset_folder_button = Gtk.Button(icon_name="view-refresh-symbolic")
        reset_folder_button.add_css_class("flat")
        reset_folder_button.set_tooltip_text("Use default Prior Briefs Folder")
        reset_folder_button.connect("clicked", self._on_reset_prior_briefs_folder)
        self.prior_briefs_folder_row.add_suffix(reset_folder_button)
        general.add_row(self.prior_briefs_folder_row)
        folder_hint = (
            "Save to apply; then Update Prior Brief Library. Includes ODT files "
            "in subfolders; original files stay in place."
        )
        override = os.environ.get("OPEN_LAW_LENS_PRIOR_BRIEFS_DIR")
        if override:
            folder_hint += f" Environment override currently takes precedence: {override}"
        self.prior_briefs_folder_hint = Gtk.Label(label=folder_hint, xalign=0, wrap=True)
        self.prior_briefs_folder_hint.add_css_class("dim-label")
        self.prior_briefs_folder_hint.set_margin_start(12)
        self.prior_briefs_folder_hint.set_margin_end(12)
        self.prior_briefs_folder_hint.set_margin_top(6)
        self.prior_briefs_folder_hint.set_margin_bottom(6)
        general.add_row(self.prior_briefs_folder_hint)

        appeal_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        appeal_box.set_margin_top(8)
        appeal_box.set_margin_bottom(8)
        appeal_box.set_margin_start(8)
        appeal_box.set_margin_end(8)

        file_label = Gtk.Label(label="Case Question Fact Pattern", xalign=0)
        appeal_box.append(file_label)
        fact_hint = Gtk.Label(
            label="ODT or PDF · Applies immediately to this window only; not saved. "
                  "Reset uses Current Case SOCF.",
            xalign=0, wrap=True,
        )
        fact_hint.add_css_class("dim-label")
        appeal_box.append(fact_hint)

        file_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.appeal_fact_pattern_entry = Gtk.Entry()
        self.appeal_fact_pattern_entry.set_hexpand(True)
        self.appeal_fact_pattern_entry.set_editable(False)
        self.appeal_fact_pattern_entry.set_placeholder_text("Current case SOCF ODT")
        file_row.append(self.appeal_fact_pattern_entry)
        choose_fact_button = Gtk.Button(icon_name="document-open-symbolic")
        choose_fact_button.add_css_class("flat")
        choose_fact_button.set_tooltip_text("Choose File — fact pattern")
        choose_fact_button.connect("clicked", self._on_choose_appeal_fact_pattern)
        file_row.append(choose_fact_button)
        reset_fact_button = Gtk.Button(icon_name="view-refresh-symbolic")
        reset_fact_button.add_css_class("flat")
        reset_fact_button.set_tooltip_text("Use current case SOCF")
        reset_fact_button.connect("clicked", self._on_reset_appeal_fact_pattern)
        file_row.append(reset_fact_button)
        appeal_box.append(file_row)

        general.add_row(appeal_box)
        self._refresh_appeal_fact_pattern_entry()
        self.settings_categories["Agent Model"].add_row(
            self._build_agent_model_settings_page()
        )

        self.status_label = Gtk.Label(label="", xalign=0, wrap=True)
        self.status_label.add_css_class("dim-label")
        # Feedback stays visible even when the long model category is expanded.
        feedback = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        feedback.set_margin_start(12)
        feedback.set_margin_end(12)
        feedback.set_margin_bottom(6)
        feedback.append(self.status_label)
        toolbar_view.add_bottom_bar(feedback)
        self.settings_scroller = Gtk.ScrolledWindow()
        self.settings_scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.settings_scroller.set_child(root)
        toolbar_view.set_content(self.settings_scroller)
        self.set_content(toolbar_view)
        self._session = SettingsSession(self, self._draft_snapshot,
            " The session-only fact-pattern selection takes effect immediately and is not undone.")
        self._load_pi_models()

    def _build_agent_model_settings_page(self) -> Gtk.Box:
        page_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        page_box.set_margin_top(12)
        page_box.set_margin_bottom(12)
        page_box.set_margin_start(12)
        page_box.set_margin_end(12)
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        description = Gtk.Label(
            label="Applies to new Agent sessions; existing sessions keep their selection.",
            xalign=0, wrap=True, hexpand=True,
        )
        description.add_css_class("dim-label")
        header.append(description)
        self.pi_model_refresh_button = Gtk.Button(icon_name="view-refresh-symbolic")
        self.pi_model_refresh_button.add_css_class("flat")
        self.pi_model_refresh_button.set_tooltip_text("Refresh available Pi models")
        self.pi_model_refresh_button.connect("clicked", self._on_refresh_pi_models)
        header.append(self.pi_model_refresh_button)
        page_box.append(header)

        self.profile_selector = Gtk.DropDown.new_from_strings(list(MODEL_PROFILE_LABELS.values()))
        self.profile_selector.update_property([Gtk.AccessibleProperty.LABEL], ["Edit profile"])
        self.profile_selector.set_tooltip_text("Choose the profile to edit")
        self.profile_selector.connect("notify::selected", self._switch_profile_editor)
        profile_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        profile_label = Gtk.Label(label="Edit profile", xalign=0)
        profile_label.set_mnemonic_widget(self.profile_selector)
        profile_header.append(profile_label)
        profile_header.append(self.profile_selector)
        page_box.append(profile_header)

        self.pi_model_row = Adw.ComboRow(
            title="Model", subtitle="Loading models authorized in Pi...",
        )
        self.pi_model_row.set_model(Gtk.StringList.new(["Loading Pi models..."]))
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", _setup_pi_model_list_item)
        factory.connect("bind", _bind_pi_model_list_item)
        self.pi_model_row.set_list_factory(factory)
        self.pi_model_row.set_sensitive(False)
        self.pi_model_row.connect("notify::selected", self._on_pi_model_selected)
        self.pi_thinking_row = Adw.ComboRow(
            title="Thinking Effort", subtitle="Loading the effective Pi default...",
        )
        self.pi_thinking_row.set_model(Gtk.StringList.new(["Loading..."]))
        self.pi_thinking_row.set_sensitive(False)
        self.pi_thinking_row.connect("notify::selected", self._on_pi_thinking_selected)
        # Match Adwaita preferences rows while retaining the ListBox parent
        # required for ComboRow activation.
        controls = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        controls.add_css_class("boxed-list")
        controls.append(self.pi_model_row)
        controls.append(self.pi_thinking_row)
        page_box.append(controls)
        self.profile_tasks_label = Gtk.Label(xalign=0, wrap=True)
        page_box.append(self.profile_tasks_label)
        self.task_checks: dict[str, Gtk.CheckButton] = {}
        for task in REVIEW_TASKS:
            check = Gtk.CheckButton()
            if task == AGENT_PROFILE_ROUTER:
                check.set_tooltip_text('Selects the most appropriate skill for a new Law question. '
                                       'Does not answer the question or handle follow-ups.')
            check.connect("toggled", self._on_review_task_toggled, task)
            self.task_checks[task] = check
            page_box.append(check)
        self._show_profile_tasks()
        return page_box

    def _show_profile_tasks(self) -> None:
        profile = self._editing_profile
        is_review = profile != "default"
        self.profile_tasks_label.set_text(
            f"Use {MODEL_PROFILE_LABELS[profile]} for" if is_review
            else "Default handles tasks without a model override."
        )
        self._pi_model_applying = True
        try:
            for task, check in self.task_checks.items():
                owner = self._task_assignments.get(task)
                other = f" ({MODEL_PROFILE_LABELS[owner]})" if owner and owner != profile else ""
                check.set_visible(is_review)
                check.set_label(REVIEW_TASKS[task] + other)
                check.set_active(owner == profile)
        finally:
            self._pi_model_applying = False

    def _on_review_task_toggled(self, check: Gtk.CheckButton, task: str) -> None:
        profile = self._editing_profile
        if self._pi_model_applying or self._pi_model_closed or profile == "default":
            return
        if check.get_active():
            self._task_assignments[task] = profile
        elif self._task_assignments.get(task) == profile:
            del self._task_assignments[task]
        self._show_profile_tasks()

    def _profile_draft(self) -> tuple[dict[str, PiAgentProfile | None], dict[str, str]]:
        return self._profile_drafts.copy(), self._task_assignments.copy()

    def _switch_profile_editor(self, selector: Gtk.DropDown, _param: object) -> None:
        index = selector.get_selected()
        if self._pi_model_closed or index >= len(MODEL_PROFILE_KEYS):
            return
        self._editing_profile = MODEL_PROFILE_KEYS[index]
        self._show_profile_tasks()
        self._show_pi_profile()

    def _draft_snapshot(self):
        return (self.token_row.get_text(), self.concordance_row.get_text(), self.prior_briefs_folder_row.get_text(),
                self.reader_font_size_row.get_value(), int(self.reader_font_family_row.get_selected()),
                self._search_color_value(self.search_match_color_control, DEFAULT_SEARCH_MATCH_COLOR),
                self._search_color_value(self.linked_text_color_control, DEFAULT_LINKED_TEXT_COLOR),
                self._profile_draft())

    def _on_open_research_skills(self, _button: Gtk.Button) -> None:
        folder = PROJECT_DIR / ".pi" / "skills"
        if not folder.is_dir():
            self.status_label.set_text(f"Research Skills folder not found: {folder}")
            return

        def finished(_source, result):
            try:
                Gio.AppInfo.launch_default_for_uri_finish(result)
            except GLib.Error as exc:
                self.status_label.set_text(f"Unable to open Research Skills: {exc.message}")

        try:
            Gio.AppInfo.launch_default_for_uri_async(folder.as_uri(), None, None, finished)
        except GLib.Error as exc:
            self.status_label.set_text(f"Unable to open Research Skills: {exc.message}")

    def _update_blocked(self):
        if settings_draft(self) or self._open_update_choosers:
            return "Save or discard Settings changes and close any chooser before restarting."
        return self.parent_window.app_update_blocked()

    def _on_settings_close_request(self, *_args: object) -> bool:
        if hasattr(self, "_session") and self._session.close_request():
            return True
        self._pi_model_closed = True
        self._pi_model_generation += 1
        return False

    def _selected_pi_model(self) -> PiModel | None:
        selected = int(self.pi_model_row.get_selected())
        if 0 <= selected < len(self._pi_model_options):
            return self._pi_model_options[selected]
        return None

    def _selected_pi_thinking(self) -> str:
        selected = int(self.pi_thinking_row.get_selected())
        if 0 <= selected < len(self._pi_thinking_options):
            return self._pi_thinking_options[selected]
        return ""

    def _selected_pi_profile(self) -> PiAgentProfile | None:
        return self._profile_drafts[self._editing_profile]

    def _record_pi_profile_edit(self) -> None:
        model = self._selected_pi_model()
        self._profile_drafts[self._editing_profile] = (
            PiAgentProfile(model.provider, model.model_id, self._selected_pi_thinking())
            if model is not None else None
        )

    def _pi_model_is_available(self, model: PiModel) -> bool:
        catalog = self._pi_runtime_catalog
        if catalog is None:
            return False
        return any(
            candidate.settings_key == model.settings_key
            for candidate in catalog.models
        )

    def _populate_pi_thinking_row(self, preferred: str) -> None:
        model = self._selected_pi_model()
        row = self.pi_thinking_row
        catalog = self._pi_runtime_catalog
        self._pi_model_applying = True
        try:
            if model is None:
                default = catalog.default_thinking_level if catalog is not None else "medium"
                self._pi_thinking_options = [""]
                label = ("Use app default" if self._editing_profile != "default"
                         else f"Use Pi default ({default.title()})")
                row.set_model(Gtk.StringList.new([label]))
                row.set_selected(0)
                row.set_sensitive(False)
                row.set_subtitle("Inherited together with the model.")
                return
            if not self._pi_model_is_available(model):
                configured = preferred or ""
                self._pi_thinking_options = [configured]
                row.set_model(Gtk.StringList.new([configured.title() if configured else "Use Pi default"]))
                row.set_selected(0)
                row.set_sensitive(False)
                row.set_subtitle("This configured model is unavailable; the value is preserved.")
                return
            requested = preferred or ""
            effective = clamp_pi_thinking_level(model, requested) if requested else ""
            levels = ["", *list(model.supported_thinking_levels or ("off",))]
            self._pi_thinking_options = levels
            row.set_model(Gtk.StringList.new([level.title() if level else "Use Pi default" for level in levels]))
            row.set_selected(levels.index(effective))
            row.set_sensitive(True)
            row.set_subtitle(
                f"{requested.title()} is unsupported by this model; Pi will use {effective.title()}."
                if effective != requested else (f"Passed to Pi as --thinking {effective}." if effective else "Inherit Pi reasoning; no app effort override.")
            )
        finally:
            self._pi_model_applying = False

    def _update_pi_model_subtitle(self) -> None:
        model = self._selected_pi_model()
        if model is None:
            self.pi_model_row.set_subtitle(
                "Uses the Default profile until you select a model." if self._editing_profile != "default"
                else "Uses the current Pi project and user defaults."
            )
        elif self._pi_model_is_available(model):
            self.pi_model_row.set_subtitle(f"{model.provider} / {model.model_id}")
        else:
            self.pi_model_row.set_subtitle(f"{model.provider} / {model.model_id} is currently unavailable.")

    def _on_pi_model_selected(self, _row: Adw.ComboRow, _parameter: object) -> None:
        if self._pi_model_applying or self._pi_model_closed or self._pi_runtime_catalog is None:
            return
        preferred = self._selected_pi_thinking()
        self._update_pi_model_subtitle()
        self._populate_pi_thinking_row(preferred)
        self._record_pi_profile_edit()

    def _on_pi_thinking_selected(self, _row: Adw.ComboRow, _parameter: object) -> None:
        if self._pi_model_applying or self._pi_model_closed or not self.pi_thinking_row.get_sensitive():
            return
        self._record_pi_profile_edit()
        thinking = self._selected_pi_thinking()
        self.pi_thinking_row.set_subtitle(f"Passed to Pi as --thinking {thinking}." if thinking
                                          else "Inherit Pi reasoning; no app effort override.")

    def _on_refresh_pi_models(self, _button: Gtk.Button) -> None:
        self._load_pi_models()

    def _load_pi_models(self) -> None:
        if self._pi_model_closed:
            return
        self._pi_models_loading = True
        self._pi_runtime_catalog = None
        self._pi_model_generation += 1
        generation = self._pi_model_generation
        self.pi_model_refresh_button.set_sensitive(False)
        self._show_pi_profile()

        def worker() -> None:
            try:
                catalog = available_pi_runtime_catalog()
                error = ""
            except PiRuntimeError as exc:
                catalog = None
                error = str(exc)
            GLib.idle_add(
                self._finish_pi_model_load,
                generation,
                catalog,
                error,
            )

        threading.Thread(
            target=worker,
            name="open-law-lens-pi-models",
            daemon=True,
        ).start()

    def _finish_pi_model_load(
        self,
        generation: int,
        catalog: PiRuntimeCatalog | None,
        error: str,
    ) -> bool:
        if self._pi_model_closed or generation != self._pi_model_generation:
            return False
        self.pi_model_refresh_button.set_sensitive(True)
        self._catalog_error = error
        self._pi_runtime_catalog = catalog if not error else None
        self._pi_models_loading = False
        self._show_pi_profile()
        return False

    def _show_pi_profile(self) -> None:
        # Paint the current draft, never the profile that happened to be open
        # when discovery started. Repainting does not commit displayed fallbacks.
        catalog = self._pi_runtime_catalog
        desired = self._selected_pi_profile()
        is_review = self._editing_profile != "default"
        fallback = "Use app default" if is_review else "Use Pi defaults"
        if catalog is None:
            self._pi_model_applying = True
            try:
                model = (
                    PiModel(provider=desired.provider, model_id=desired.model, name=desired.model)
                    if desired is not None else None
                )
                self._pi_model_options = [model]
                suffix = " (configured; unavailable)" if not self._pi_models_loading else ""
                label = model.label + suffix if model is not None else fallback
                self.pi_model_row.set_model(Gtk.StringList.new([label]))
                self.pi_model_row.set_selected(0)
                self.pi_model_row.set_sensitive(False)
                self.pi_model_row.set_subtitle(
                    "Loading models authorized in Pi..." if self._pi_models_loading
                    else self._catalog_error or "Pi models unavailable."
                )
                thinking = desired.thinking if desired else ""
                self._pi_thinking_options = [thinking]
                inherited = fallback if desired is None else "Use Pi default"
                self.pi_thinking_row.set_model(Gtk.StringList.new([thinking.title() if thinking else inherited]))
                self.pi_thinking_row.set_selected(0)
                self.pi_thinking_row.set_sensitive(False)
                self.pi_thinking_row.set_subtitle(
                    "Loading thinking capabilities..." if self._pi_models_loading
                    else ("The configured value is preserved." if desired else "Inherited together with the model.")
                )
            finally:
                self._pi_model_applying = False
            return

        available_keys = {model.settings_key for model in catalog.models}
        options: list[PiModel | None] = [None]
        labels = [
            f"Use Pi defaults ({catalog.default_model.label})"
            if not is_review and catalog.default_model else fallback
        ]
        if desired is not None and (desired.provider, desired.model) not in available_keys:
            unavailable = PiModel(provider=desired.provider, model_id=desired.model, name=desired.model)
            options.append(unavailable)
            labels.append(f"{unavailable.label} (configured; unavailable)")
        options.extend(catalog.models)
        labels.extend(model.label for model in catalog.models)
        selected_index = next((
            index for index, model in enumerate(options)
            if model and desired and model.settings_key == (desired.provider, desired.model)
        ), 0)
        self._pi_model_options = options
        self._pi_model_applying = True
        try:
            self.pi_model_row.set_model(Gtk.StringList.new(labels))
            self.pi_model_row.set_selected(selected_index)
            self.pi_model_row.set_sensitive(True)
        finally:
            self._pi_model_applying = False
        self._update_pi_model_subtitle()
        self._populate_pi_thinking_row(desired.thinking if desired else "")

    def _build_token_row(self) -> Adw.EntryRow:
        password_row_cls = getattr(Adw, "PasswordEntryRow", None)
        if password_row_cls is not None:
            return password_row_cls(title="CourtListener API Token")
        row = Adw.EntryRow(title="CourtListener API Token")
        try:
            row.set_input_purpose(Gtk.InputPurpose.PASSWORD)
        except AttributeError:
            pass
        set_visibility = getattr(row, "set_visibility", None)
        if callable(set_visibility):
            set_visibility(False)
        return row

    def _refresh_appeal_fact_pattern_entry(self) -> None:
        if self.parent_window._appeal_fact_pattern_path_override is not None:
            self.appeal_fact_pattern_entry.set_text(
                str(self.parent_window._appeal_fact_pattern_path_override)
            )
            return
        try:
            path = current_case_socf_odt()
        except CurrentCaseError as exc:
            self.appeal_fact_pattern_entry.set_text("")
            self.appeal_fact_pattern_entry.set_placeholder_text(str(exc))
            return
        self.appeal_fact_pattern_entry.set_text(str(path))
        self.appeal_fact_pattern_entry.set_placeholder_text("Current case SOCF ODT")

    def _on_choose_appeal_fact_pattern(self, _button: Gtk.Button) -> None:
        file_dialog_cls = getattr(Gtk, "FileDialog", None)
        if file_dialog_cls is None:
            self.status_label.set_text("File chooser is unavailable in this GTK version.")
            return
        dialog = file_dialog_cls(title="Choose fact pattern")
        self._open_update_choosers += 1
        dialog.open(self, None, self._on_appeal_fact_pattern_chosen)

    def _on_appeal_fact_pattern_chosen(self, dialog: Any, result: Gio.AsyncResult) -> None:
        self._open_update_choosers = max(0, self._open_update_choosers - 1)
        try:
            file = dialog.open_finish(result)
        except GLib.Error:
            return
        if file is None:
            return
        path = file.get_path()
        if path:
            self.parent_window._appeal_fact_pattern_path_override = Path(path)
            self.appeal_fact_pattern_entry.set_text(path)

    def _on_reset_appeal_fact_pattern(self, _button: Gtk.Button) -> None:
        self.parent_window._appeal_fact_pattern_path_override = None
        self._refresh_appeal_fact_pattern_entry()

    @staticmethod
    def _build_search_color_row(title: str, color: str) -> tuple[Gtk.Widget, Gtk.Widget]:
        rgba = Gdk.RGBA()
        rgba.parse(color)
        dialog_cls = getattr(Gtk, "ColorDialog", None)
        button_cls = getattr(Gtk, "ColorDialogButton", None)
        if dialog_cls is not None and button_cls is not None:
            row = Adw.ActionRow(title=title)
            dialog = dialog_cls()
            dialog.set_with_alpha(False)
            control = button_cls.new(dialog)
        elif hasattr(Gtk, "ColorButton"):
            row = Adw.ActionRow(title=title)
            control = Gtk.ColorButton()
            control.set_use_alpha(False)
        else:
            entry = Adw.EntryRow(title=title)
            entry.set_text(color)
            return entry, entry
        control.add_css_class("flat")
        control.set_rgba(rgba)
        row.add_suffix(control)
        row.set_activatable_widget(control)
        return row, control

    @staticmethod
    def _search_color_value(control: Gtk.Widget, default: str) -> str:
        if hasattr(control, "get_rgba"):
            rgba = control.get_rgba()
            if rgba is not None:
                return normalize_search_color(
                    "#{:02x}{:02x}{:02x}".format(
                        *(round(channel * 255) for channel in (rgba.red, rgba.green, rgba.blue))
                    ), default
                )
        if hasattr(control, "get_text"):
            return normalize_search_color(control.get_text(), default)
        return default

    def _on_save_clicked(self, _button: Gtk.Button) -> None:
        token = self.token_row.get_text().strip()
        concordance_path = self.concordance_row.get_text().strip()
        previous_config = self._loaded_config
        folder = self.prior_briefs_folder_row.get_text().strip()
        if folder == str(DEFAULT_PRIOR_BRIEFS_DIR):
            folder = ""
        folder_changed = folder != previous_config.prior_briefs_folder
        if folder_changed and folder:
            try:
                path = Path(folder).expanduser()
                if not path.is_absolute() or not path.is_dir() or not os.access(path, os.R_OK | os.X_OK):
                    raise ValueError("Folder must exist, be readable, and have an absolute path.")
                folder = str(path.resolve())
            except (OSError, RuntimeError, ValueError) as exc:
                self.status_label.set_text(f"Unable to set Prior Briefs Folder: {exc}")
                return
        selected_font_family_index = int(self.reader_font_family_row.get_selected())
        if 0 <= selected_font_family_index < len(self.reader_font_family_values):
            reader_font_family = self.reader_font_family_values[selected_font_family_index]
        else:
            reader_font_family = previous_config.reader_font_family
        profiles, assignments = self._profile_draft()
        profile_changes = dict(
            agent_runtime_profile=profiles["default"],
            quick_review_profile=profiles["quick"],
            quick_review_tasks=frozenset(task for task, owner in assignments.items() if owner == "quick"),
            deep_review_profile=profiles["deep"],
            deep_review_tasks=frozenset(task for task, owner in assignments.items() if owner == "deep"),
        )
        profile_changed = any(getattr(previous_config, key) != value for key, value in profile_changes.items())
        # Keep the loaded revision and all settings that this editor does not expose.
        config = replace(
            previous_config,
            courtlistener_token=token,
            concordance_file_path=concordance_path,
            prior_briefs_folder=folder,
            reader_font_size_pt=coerce_reader_font_size(
                int(round(self.reader_font_size_row.get_value()))
            ),
            reader_font_family=normalize_reader_font_family(reader_font_family),
            search_match_color=self._search_color_value(
                self.search_match_color_control, DEFAULT_SEARCH_MATCH_COLOR
            ),
            linked_text_color=self._search_color_value(
                self.linked_text_color_control, DEFAULT_LINKED_TEXT_COLOR
            ),
            **profile_changes,
        )
        try:
            save_config(config)
        except OSError as exc:
            self.status_label.set_text(f"Unable to save settings: {exc}")
            return
        self._loaded_config = config
        self.prior_briefs_folder_row.set_text(folder or str(DEFAULT_PRIOR_BRIEFS_DIR))
        self._session.accept()
        try:
            self.parent_window.reload_settings()
        except Exception:
            self.status_label.set_text("Settings saved, but the main view could not refresh. Close and reopen the main view when convenient.")
            return
        messages = ["Settings saved."]
        if folder_changed:
            messages.append("Use Update Prior Brief Library to index the selected folder.")
        if profile_changed:
            messages.append("Agent model changes apply to new sessions.")
        self.status_label.set_text(" ".join(messages))

    def _on_choose_prior_briefs_folder(self, _button: Gtk.Button) -> None:
        file_dialog_cls = getattr(Gtk, "FileDialog", None)
        if file_dialog_cls is None:
            self.status_label.set_text("Folder chooser is unavailable in this GTK version.")
            return
        dialog = file_dialog_cls(title="Choose Prior Briefs Folder")
        try:
            initial = Path(self.prior_briefs_folder_row.get_text()).expanduser()
            if initial.is_dir():
                dialog.set_initial_folder(Gio.File.new_for_path(str(initial)))
        except (OSError, RuntimeError, ValueError):
            pass
        self._open_update_choosers += 1
        dialog.select_folder(self, None, self._on_prior_briefs_folder_chosen)

    def _on_prior_briefs_folder_chosen(self, dialog: Any, result: Gio.AsyncResult) -> None:
        self._open_update_choosers = max(0, self._open_update_choosers - 1)
        try:
            file = dialog.select_folder_finish(result)
        except GLib.Error:
            return
        if file is not None and (path := file.get_path()):
            self.prior_briefs_folder_row.set_text(path)

    def _on_reset_prior_briefs_folder(self, _button: Gtk.Button) -> None:
        self.prior_briefs_folder_row.set_text(str(DEFAULT_PRIOR_BRIEFS_DIR))

    def _add_concordance_row_buttons(self) -> None:
        add_suffix = getattr(self.concordance_row, "add_suffix", None)
        if not callable(add_suffix):
            return
        choose_button = Gtk.Button(icon_name="document-open-symbolic")
        choose_button.add_css_class("flat")
        choose_button.set_tooltip_text("Choose concordance file")
        choose_button.connect("clicked", self._on_choose_concordance_file)
        add_suffix(choose_button)

        clear_button = Gtk.Button(icon_name="edit-clear-symbolic")
        clear_button.add_css_class("flat")
        clear_button.set_tooltip_text("Clear concordance file")
        clear_button.connect("clicked", self._on_clear_concordance_file)
        add_suffix(clear_button)

    def _on_choose_concordance_file(self, _button: Gtk.Button) -> None:
        file_dialog_cls = getattr(Gtk, "FileDialog", None)
        if file_dialog_cls is None:
            self.status_label.set_text("File chooser is unavailable in this GTK version.")
            return
        dialog = file_dialog_cls(title="Choose concordance file")
        self._open_update_choosers += 1
        dialog.open(self, None, self._on_concordance_file_chosen)

    def _on_concordance_file_chosen(self, dialog: Any, result: Gio.AsyncResult) -> None:
        self._open_update_choosers = max(0, self._open_update_choosers - 1)
        try:
            file = dialog.open_finish(result)
        except GLib.Error:
            return
        if file is None:
            return
        path = file.get_path()
        if path:
            self.concordance_row.set_text(path)

    def _on_clear_concordance_file(self, _button: Gtk.Button) -> None:
        self.concordance_row.set_text("")


@dataclass(frozen=True)
class ResearchCacheGroup:
    key: str
    label: str
    item_types: tuple[str, ...]
    css_class: str
    light: str
    dark: str


RESEARCH_CACHE_GROUPS = (
    ResearchCacheGroup("statutes", "Statutes", ("statute", "rule"), "cache-statutes", "#2C7A70", "#79B9AA"),
    ResearchCacheGroup("case_law", "Case Law", ("case",), "cache-case-law", "#3F6696", "#8EB3D8"),
    ResearchCacheGroup("prior_brief", "Prior Briefing", ("prior_brief",), "cache-prior-brief", "#8A6944", "#C8AC84"),
    ResearchCacheGroup("agent_answer", "Saved Answers", ("agent_answer",), "cache-answers", "#78618F", "#B6A1CD"),
    ResearchCacheGroup("argument_analysis", argument_analysis.FEATURE_LABEL, ("argument_analysis", "brief_prep"),
                       "cache-argument-analysis", "#A43E60", "#F0A0B9"),
)


def research_cache_group(item_type: str) -> ResearchCacheGroup:
    return next(group for group in RESEARCH_CACHE_GROUPS if item_type in group.item_types)


# GTK 4.14: use named theme colors and classes, not newer CSS variables/media queries.
# Checkbox boundaries need an inset shadow in Libadwaita; 68% is the first
# whole-percent neutral opacity passing 3:1 against both the row and checked fill.
# HC's theme-selected white/blue pair is only 3.77:1 in Libadwaita 1.5;
# a 10% black mix preserves its theme hue while reaching 4.51:1 for text.
RESEARCH_CACHE_CSS = """
list.research-cache row.cache-section-header {
  margin: 12px 2px 4px; padding: 8px; border-radius: 6px;
  border-left: 4px solid; color: @window_fg_color;
}
list.research-cache row.cache-section-header:first-child { margin-top: 4px; }
list.research-cache row.cache-section-header label { color: @window_fg_color; }
list.research-cache label.cache-section-label { font-weight: 600; }
list.research-cache row.case-cache-row {
  border-left: 4px solid; color: @window_fg_color;
}
list.research-cache row.case-cache-row label { color: @window_fg_color; }
list.research-cache row.case-cache-row label.dim-label {
  color: alpha(@window_fg_color, 0.85); opacity: 1;
}
list.research-cache row.case-cache-row:selected {
  outline: 1px solid alpha(@window_fg_color, 0.65); outline-offset: -1px;
}
list.research-cache row.case-cache-row:focus-visible {
  outline: 2px solid @window_fg_color; outline-offset: -2px;
}
list.research-cache row.case-cache-row:hover button.cache-row-remove-button,
list.research-cache row.case-cache-row:selected button.cache-row-remove-button,
list.research-cache button.cache-row-remove-button:focus-visible {
  color: alpha(@window_fg_color, 0.65);
}
""" + "\n".join(
    f"""
list.research-cache{mode}:not(.cache-high-contrast) row.{group.css_class} {{ border-left-color: {color}; }}
list.research-cache{mode}:not(.cache-high-contrast) row.case-cache-row.{group.css_class} {{
  background-color: alpha({color}, {ordinary});
}}
list.research-cache{mode}:not(.cache-high-contrast) row.case-cache-row.{group.css_class}:hover:not(:selected) {{
  background-color: alpha({color}, {hover});
}}
list.research-cache{mode}:not(.cache-high-contrast) row.case-cache-row.{group.css_class}:selected {{
  background-color: alpha({color}, {selected});
}}
list.research-cache{mode}:not(.cache-high-contrast) row.cache-section-header.{group.css_class} {{
  background-color: alpha({color}, {heading});
}}
"""
    for group in RESEARCH_CACHE_GROUPS
    for mode, color, ordinary, heading, hover, selected in (
        (":not(.cache-dark)", group.light, "0.10", "0.21", "0.16", "0.23"),
        (".cache-dark", group.dark, "0.16", "0.30", "0.23", "0.31"),
    )
) + """
list.research-cache.cache-high-contrast row.cache-section-header {
  background-color: transparent; border: 1px solid @window_fg_color;
  border-left-width: 4px;
}
list.research-cache.cache-high-contrast row.case-cache-row {
  background-color: transparent; border-left-color: @window_fg_color;
}
list.research-cache.cache-high-contrast row.case-cache-row:hover:not(:selected) {
  background-color: transparent;
}
list.research-cache.cache-high-contrast row.case-cache-row:selected {
  background-color: mix(@theme_selected_bg_color, black, 0.10);
  color: @theme_selected_fg_color;
  border-left-color: @theme_selected_fg_color;
  outline-color: @theme_selected_fg_color;
}
list.research-cache.cache-high-contrast row.case-cache-row label.dim-label {
  color: @window_fg_color;
}
list.research-cache.cache-high-contrast row.case-cache-row:selected label,
list.research-cache.cache-high-contrast row.case-cache-row:selected label.dim-label {
  color: @theme_selected_fg_color;
}
list.research-cache.cache-high-contrast row.case-cache-row:focus-visible {
  outline: 2px solid @window_fg_color; outline-offset: -2px;
}
list.research-cache.cache-high-contrast row.case-cache-row:selected:focus-visible {
  outline-color: @theme_selected_fg_color;
}
list.research-cache.cache-high-contrast row.case-cache-row button.cache-row-remove-button {
  color: inherit;
}
"""


class OpenLawLensWindow(Adw.ApplicationWindow, ReaderFind):
    def __init__(self, app: Adw.Application) -> None:
        super().__init__(application=app)
        self.client = CourtListenerClient.default()
        self.prior_briefs = PriorBriefLibrary.default()
        self._clusters: list[dict[str, Any]] = []
        self._selected_cluster: dict[str, Any] | None = None
        self._statutes: list[dict[str, Any]] = []
        self._selected_statute: dict[str, Any] | None = None
        self._rules: list[dict[str, Any]] = []
        self._selected_rule: dict[str, Any] | None = None
        self._agent_answers: list[dict[str, Any]] = []
        self._prior_brief_entries: list[dict[str, Any]] = []
        self._selected_agent_answer: dict[str, Any] | None = None
        self._selected_prior_brief: PriorBrief | None = None
        self._suppress_sidebar_selection_lookup = False
        self._current_case_name = ""
        self._current_case_socf_path: Path | None = None
        self._current_case_error = ""
        self._current_case_context_list: Gtk.ListBox | None = None
        self._current_case_context_row: Gtk.ListBoxRow | None = None
        self._current_case_context_title: Gtk.Label | None = None
        self._current_case_context_subtitle: Gtk.Label | None = None
        self._current_case_documents: tuple[CurrentCaseDocument, ...] = ()
        self._current_case_document_list: Gtk.ListBox | None = None
        self._agent_terminal: Any | None = None
        self._agent_pid: int | None = None
        self._agent_session_widget: Gtk.Widget | None = None
        self._agent_answer_scroller: Gtk.ScrolledWindow | None = None
        self._agent_answer_buffer: Gtk.TextBuffer | None = None
        self._agent_answer_view: Gtk.TextView | None = None
        self._agent_answer_content_height = AGENT_ANSWER_MIN_HEIGHT
        self._agent_answer_layout_width = -1
        self._agent_answer_layout_idle_id: int | None = None
        self._agent_answer_button: Gtk.ToggleButton | None = None
        self._agent_session_button: Gtk.ToggleButton | None = None
        self._agent_save_answer_button: Gtk.Button | None = None
        self._agent_output_toggle_button: Gtk.Button | None = None
        self._agent_output_header: Gtk.Widget | None = None
        self._agent_subview_strip: Gtk.Widget | None = None
        self._agent_ask_row: Gtk.Box | None = None
        self._agent_followup_entry: Gtk.Entry | None = None
        self._agent_followup_endpoint: FollowUpEndpoint | None = None
        self._agent_followup_runtime_dir: Path | None = None
        self._agent_followup_generation = 0
        self._agent_followup_pending = False
        self._agent_followup_draft = ""
        self._agent_followup_live_mode = ""
        self._agent_answer_turn_count = 0
        self._agent_answer_eligible = False
        self._agent_waiting_after_turn = -1
        self._agent_answer_snapshot = PiSessionSnapshot()
        self._agent_answer_failure_status = ""
        self._composer_spinner: Gtk.Spinner | None = None
        self._composer_message_label: Gtk.Label | None = None
        self._agent_request_generation = 0
        self._agent_request_pending = False
        self._agent_requests_closed = False
        self._routing_generation: int | None = None
        self._law_session: law_session.LawSession | None = None
        self._agent_brief_snapshot: PriorBriefLibrary | None = None
        self._filing_browser_open = False
        self._argument_analysis_filing_choice: tuple[Gtk.Box, Path] | None = None
        self._argument_analysis_dialog: Gtk.FileChooserNative | Adw.MessageDialog | None = None
        self._composer_message_is_error = False
        self._brief_search_summary_box: Gtk.Widget | None = None
        self._brief_search_previous_button: Gtk.Button | None = None
        self._brief_search_next_button: Gtk.Button | None = None
        self._agent_subview_name = AGENT_SUBVIEW_ANSWER
        self._agent_subview_toggle_guard = False
        self._agent_active = False
        self._agent_failure_visible = False
        self._agent_output_collapsed = False
        self._agent_workspace_path: Path | None = None
        self._agent_session_log_path: Path | None = None
        self._agent_answer_poll_id: int | None = None
        self._agent_answer_generation = 0
        self._agent_answer_working = False
        self._agent_answer_finishing = False
        self._agent_answer_recheck = False
        self._agent_answer_render_id: int | None = None
        self._agent_last_answer_text = ""
        self._agent_saved_answer_text: str | None = None
        self._agent_last_question = ""
        self._agent_search_output_visible = False
        self._agent_search_query = ""
        self._agent_search_results: list[CourtListenerSearchResult] = []
        self._agent_search_next_url = ""
        self._agent_search_heading = ""
        self._agent_search_scope_text = ""
        self._agent_cited_by_published_only = True
        self._agent_cited_by_total_count = 0
        self._agent_panel_height = AGENT_PANEL_MIN_HEIGHT
        self._agent_mode = AGENT_MODE_GENERAL
        self._selected_agent_mode = AGENT_MODE_GENERAL
        self._brief_search_groups: list[PriorBriefPhraseGroup] = []
        self._brief_search_brief_index = -1
        self._brief_search_match_index = -1
        self._brief_search_total_matches = 0
        self._brief_search_query = ""
        self._brief_search_warning = ""
        self._case_search_origin: dict[str, Any] | None = None
        self._last_case_payload: CaseReaderPayload | None = None
        self._rendered_case: CaseReaderPayload | None = None
        self._reader_authority_view: AuthorityReaderPayload | None = None
        self._reader_authority_jump: tuple[int, AuthorityIdentity, AuthorityQuoteAnchor] | None = None
        self._reader_saved_authority_links: dict[Gtk.TextTag, AuthorityQuoteAnchor] = {}
        self._reader_saved_authority_origin: AuthorityReaderPayload | None = None
        self._reader_find_verified_quote = False
        self._agent_authority_view: AuthorityReaderPayload | None = None
        self._agent_authority_qa: AuthorityQA | None = None
        self._brief_search_generation = 0
        self._rendering_brief_search_hit = False
        self._case_agent_text_sources: list[CaseTextSource] = []
        self._agent_link_tags: list[Gtk.TextTag] = []
        self._agent_link_lookup: dict[Gtk.TextTag, QuoteTarget | AuthorityQuoteAnchor] = {}
        self._agent_citation_link_lookup: dict[Gtk.TextTag, CitedCaseLink | FootnoteLink] = {}
        self._agent_statute_link_lookup: dict[Gtk.TextTag, StatuteLink] = {}
        self._agent_rule_link_lookup: dict[Gtk.TextTag, RuleLink] = {}
        self._agent_external_url_link_lookup: dict[Gtk.TextTag, AgentExternalUrlLink] = {}
        self._agent_search_link_lookup: dict[Gtk.TextTag, CourtListenerSearchResult] = {}
        self._agent_search_next_link_tags: set[Gtk.TextTag] = set()
        self._agent_search_action_link_lookup: dict[Gtk.TextTag, str] = {}
        self._agent_search_highlight_tags: list[Gtk.TextTag] = []
        self._agent_motion_controller: Gtk.EventControllerMotion | None = None
        self._agent_click_gesture: Gtk.GestureClick | None = None
        self._agent_link_press: LinkPressState | None = None
        self._reader_text = ""
        self._reader_position_key: tuple[str, str] | None = None
        self._history = ReaderHistory[ReaderDisplay]()
        self._dispatching_history = False
        self._restoring_visit: tuple[int, int] | None = None
        self._replay_serial = 0
        self._reader_page_markers: list[PageMarker] = []
        self._reader_highlight_tag: Gtk.TextTag | None = None
        self._reader_saved_highlight_tag: Gtk.TextTag | None = None
        self._reader_find_tag: Gtk.TextTag | None = None
        self._reader_find_current_tag: Gtk.TextTag | None = None
        self._reader_brief_search_tag: Gtk.TextTag | None = None
        self._reader_brief_search_current_tag: Gtk.TextTag | None = None
        self._reader_find_bar: Gtk.Widget | None = None
        self._reader_find_entry: Gtk.Entry | None = None
        self._reader_find_count_label: Gtk.Label | None = None
        self._reader_find_matches: list[tuple[int, int]] = []
        self._reader_find_index = -1
        self._reader_busy_box: Gtk.Widget | None = None
        self._reader_busy_spinner: Gtk.Spinner | None = None
        self._reader_busy_label: Gtk.Label | None = None
        self._reader_heading_tag: Gtk.TextTag | None = None
        self._reader_brief_subheading_tag: Gtk.TextTag | None = None
        self._reader_citation_italic_tag: Gtk.TextTag | None = None
        self._reader_citation_link_tags: list[Gtk.TextTag] = []
        self._shared_link_generation: int | None = None
        self._reader_citation_link_lookup: dict[Gtk.TextTag, CitedCaseLink | FootnoteLink] = {}
        self._reader_statute_link_lookup: dict[Gtk.TextTag, StatuteLink] = {}
        self._reader_rule_link_lookup: dict[Gtk.TextTag, RuleLink] = {}
        self._reader_prior_brief_link_tags: list[Gtk.TextTag] = []
        self._reader_prior_brief_link_lookup: dict[Gtk.TextTag, QuoteTarget] = {}
        self._reader_citation_motion_controller: Gtk.EventControllerMotion | None = None
        self._reader_citation_click_gesture: Gtk.GestureClick | None = None
        self._reader_link_press: LinkPressState | None = None
        self._reader_header_citation: FormattedCitation | None = None
        self._reader_display_cluster: dict[str, Any] | None = None
        self._active_research_set_id: int | None = None
        self._active_research_set_name = ""
        self._active_research_set_dirty = False
        self._research_set_label: Gtk.Label | None = None
        self._research_sets_menu_button: Gtk.MenuButton | None = None
        self.reader_clipboard_button: Gtk.Button | None = None
        self.reader_subsequent_treatment_button: Gtk.Button | None = None
        self.reader_find_paginated_button: Gtk.Button | None = None
        self._browser_recovery_running = False
        self._browser_recovery_query = ""
        self._browser_recovery_citation = ""
        self._browser_recovery_reader_generation = 0
        self._browser_recovery_case_name = ""
        self._browser_recovery_transient_notice = False
        self._browser_recovery_can_view_current = True
        self._browser_recovery_cache_generation: int | None = None
        self._browser_recovery_cancel_requested = False
        self._browser_recovery_cancel_button: Gtk.Button | None = None
        self._find_paginated_manual_retry = False
        self._reader_highlight_button: Gtk.Button | None = None
        self._reader_has_official_pagination = False
        self._reader_pagination_mode = READER_PAGINATION_NONE
        self._reader_slip_source_url = ""
        self._reader_slip_case_number = ""
        self._case_load_generation = 0
        self._reader_processes = ReaderProcesses()
        self._reader_request = object()
        self._case_render: _CaseRender | None = None
        self._shared_render_generation: int | None = None
        self._find_visible = set()
        self._reader_shutdown_signal = self.get_application().connect('shutdown', self._shutdown_reader)
        self._research_cache_generation = 0
        self._last_lookup_text = ""
        self._external_lookup_window: Gtk.Window | None = None
        self._external_lookup_query: str = ""
        self._external_lookup_source_entry: Gtk.Entry | None = None
        self._active_lookup_case_name_hint = ""
        self._pending_auto_scholar_cluster_id = ""
        self._pending_auto_scholar_query = ""
        self._pending_quote_target: QuoteTarget | None = None
        self._settings_window: SettingsWindow | None = None
        self._appeal_fact_pattern_path_override: Path | None = None
        self._dbus_commands_window: DbusCommandsWindow | None = None
        self._cli_commands_window: CliCommandsWindow | None = None
        self._shortcuts_window: Gtk.ShortcutsWindow | None = None
        self._case_suggestions: list[CaseSuggestion] = []
        self._case_suggestions_loaded = False
        self._case_completion_matches: list[CaseSuggestion] = []
        self._case_completion_selected_index = 0
        self._case_completion_results_scroller: Gtk.ScrolledWindow | None = None
        self._case_completion_list_box: Gtk.ListBox | None = None
        self._case_completion_changing = False
        self._case_completion_click_gesture: Gtk.GestureClick | None = None
        self._case_suggestion_refresh_pending = False
        self._css_provider: Gtk.CssProvider | None = None
        self._toast_overlay: Adw.ToastOverlay | None = None
        self._active_toast: Adw.Toast | None = None

        self.set_title(APP_NAME)
        self.set_default_size(1260, 860)
        self._install_css()
        self._install_actions()
        self.set_content(self._build_ui())
        self.connect("close-request", self._on_window_close_request)
        self.connect("notify::is-active", self._on_window_active_changed)
        self._restore_active_research_set()
        self._load_cached_cases()
        self.add_tick_callback(self._on_window_tick)

    def _watch_research_cache_appearance(self) -> None:
        manager = Adw.StyleManager.get_default()
        window_ref = weakref.ref(self)

        def changed(style: Adw.StyleManager, _pspec: Any = None) -> None:
            window = window_ref()
            if window is not None:
                for name, enabled in (("cache-dark", style.get_dark()),
                                      ("cache-high-contrast", style.get_high_contrast())):
                    if enabled:
                        window.case_list.add_css_class(name)
                    else:
                        window.case_list.remove_css_class(name)

        handlers = [manager.connect("notify::" + prop, changed)
                    for prop in ("dark", "high-contrast")]

        def disconnect(_window: Gtk.Window) -> None:
            for handler in handlers:
                manager.disconnect(handler)
            handlers.clear()

        self.connect("destroy", disconnect)
        changed(manager)

    def _install_actions(self) -> None:
        for step, name, _, _icon in READER_DIRECTIONS:
            action = Gio.SimpleAction.new('reader_' + name.lower(), None)
            action.set_enabled(False)
            action.connect('activate', self._traverse_reader, step)
            self.add_action(action)
        settings = Gio.SimpleAction.new("settings", None)
        settings.connect("activate", self._on_open_settings)
        self.add_action(settings)
        clear_cache = Gio.SimpleAction.new("clear_cache", None)
        clear_cache.connect("activate", self._on_clear_cache)
        self.add_action(clear_cache)
        update_brief_library = Gio.SimpleAction.new("update_brief_library", None)
        update_brief_library.connect("activate", self._on_update_brief_library)
        self.add_action(update_brief_library)
        save_research_set = Gio.SimpleAction.new("save_research_set", None)
        save_research_set.connect("activate", self._on_save_research_set)
        self.add_action(save_research_set)
        open_research_set = Gio.SimpleAction.new("open_research_set", None)
        open_research_set.connect("activate", self._on_open_research_set)
        self.add_action(open_research_set)
        show_dbus_commands = Gio.SimpleAction.new("show_dbus_commands", None)
        show_dbus_commands.connect("activate", self._on_show_dbus_commands)
        self.add_action(show_dbus_commands)
        show_cli_commands = Gio.SimpleAction.new("show_cli_commands", None)
        show_cli_commands.connect("activate", self._on_show_cli_commands)
        self.add_action(show_cli_commands)
        assess_appeal_issue = Gio.SimpleAction.new("assess_appeal_issue", None)
        assess_appeal_issue.connect("activate", self._on_assess_appeal_issue)
        self.add_action(assess_appeal_issue)
        focus_citation = Gio.SimpleAction.new("focus_citation", None)
        focus_citation.connect("activate", self._on_focus_citation)
        self.add_action(focus_citation)
        focus_law_question = Gio.SimpleAction.new("focus_law_question", None)
        focus_law_question.connect("activate", self._on_focus_law_question)
        self.add_action(focus_law_question)
        focus_brief_search = Gio.SimpleAction.new("focus_brief_search", None)
        focus_brief_search.connect("activate", self._on_focus_brief_search)
        self.add_action(focus_brief_search)
        show_shortcuts = Gio.SimpleAction.new("show_shortcuts", None)
        show_shortcuts.connect("activate", self._on_show_shortcuts)
        self.add_action(show_shortcuts)
        open_official_search = Gio.SimpleAction.new("open_official_search", None)
        open_official_search.connect("activate", self._on_open_official_search)
        self.add_action(open_official_search)
        import_official_text = Gio.SimpleAction.new("import_official_text", None)
        import_official_text.connect("activate", self._on_import_official_text)
        self.add_action(import_official_text)

    def _install_css(self) -> None:
        provider = self._css_provider or Gtk.CssProvider()
        config = load_config()
        provider.load_from_data(
            f"""
            .case-reader-frame {{
              background-color: {READER_BG};
              border-radius: 8px;
              padding: 8px;
            }}
            .case-reader-frame > scrolledwindow,
            .case-reader-frame > scrolledwindow > viewport {{
              background-color: {READER_BG};
            }}
            button.reader-history {{
                color: {READER_FG}; background-color: transparent;
                min-width: 24px; min-height: 24px; padding: 0; margin: 0;
                border: none; box-shadow: none; border-radius: 5px;
            }}
            button.reader-history:disabled {{ color: {READER_MASTHEAD_SOURCE_FG}; opacity: 1; }}
            button.reader-history:hover {{ background-color: alpha(currentColor, 0.09); }}
            button.reader-history:focus-visible {{ outline: 2px solid currentColor; outline-offset: -2px; }}
            grid.reader-masthead {{
              background-color: {READER_MASTHEAD_BG};
              border-bottom: 1px solid {READER_MASTHEAD_DIVIDER};
              padding: 8px 12px;
            }}
            label.reader-masthead-title {{
              color: {READER_FG};
              background-color: transparent;
              font-size: {READER_MASTHEAD_TITLE_FONT_SIZE_PT}pt;
              font-weight: 600;
            }}
            label.reader-masthead-metadata {{
              color: {READER_MASTHEAD_METADATA_FG};
              background-color: transparent;
              font-size: {READER_MASTHEAD_METADATA_FONT_SIZE_PT}pt;
              font-weight: normal;
            }}
            label.reader-masthead-source {{
              color: {READER_MASTHEAD_SOURCE_FG};
              background-color: transparent;
              font-size: {READER_MASTHEAD_SOURCE_FONT_SIZE_PT}pt;
              font-weight: normal;
            }}
            button.reader-masthead-action-button {{
              color: {READER_FG};
              background-color: transparent;
              background-image: none;
              border: none;
              box-shadow: none;
              padding: 4px;
              min-width: 28px;
              min-height: 28px;
            }}
            button.reader-masthead-action-button:hover {{
              background-color: alpha(#000000, 0.06);
            }}
            button.reader-masthead-action-button:active {{
              background-color: alpha(#000000, 0.10);
            }}
            textview.case-reader {{
              color: {READER_FG};
              background-color: {READER_BG};
              font-family: {reader_font_css(config.reader_font_family)};
              font-size: {config.reader_font_size_pt}pt;
              line-height: 1.25;
            }}
            textview.case-reader text {{
              color: {READER_FG};
              background-color: {READER_BG};
            }}
            .agent-terminal-frame {{
              border-radius: 8px;
              background-color: @window_bg_color;
              background-image: none;
              border: none;
              box-shadow: none;
            }}
            .agent-terminal {{
              border-radius: 8px;
              padding: 8px;
              background-color: @window_bg_color;
              background-image: none;
              color: @window_fg_color;
            }}
            .answer-table {{
              border-top: 1px solid alpha(currentColor, 0.35);
              border-left: 1px solid alpha(currentColor, 0.35);
            }}
            .answer-table > frame {{
              border: none;
              border-radius: 0;
              border-right: 1px solid alpha(currentColor, 0.35);
              border-bottom: 1px solid alpha(currentColor, 0.35);
            }}
            .agent-answer-view {{
              background: transparent;
              color: {AGENT_ANSWER_TEXT_COLOR};
              font-size: {AGENT_ANSWER_FONT_SIZE_PT}pt;
              line-height: {AGENT_ANSWER_LINE_HEIGHT};
            }}
            .ai-output-frame {{
              background-color: {AGENT_AI_PANEL_BG_COLOR};
              border-radius: 8px;
              padding: 8px;
            }}
            box.agent-ask-bar {{
              min-height: 34px;
            }}
            box.research-composer {{
              padding: 2px;
            }}
            label.composer-message {{
              min-height: 20px;
              font-size: 0.88rem;
              color: alpha(@window_fg_color, 0.62);
            }}
            label.composer-message.error {{
              color: @error_color;
            }}
            box.agent-output-header {{
              margin-top: 2px;
            }}
            label.law-badge {{
              font-size: 0.85rem;
              font-weight: 500;
              border-radius: 999px;
              padding: 2px 8px;
              margin-left: 6px;
            }}
            label.law-badge.research {{
              background-color: alpha(@blue_3, 0.13);
              color: mix(@window_fg_color, @blue_3, 0.43);
            }}
            label.law-badge.authority {{
              background-color: alpha(@green_4, 0.13);
              color: mix(@window_fg_color, @green_4, 0.43);
            }}
            label.law-badge.briefs {{
              background-color: alpha(@purple_3, 0.13);
              color: mix(@window_fg_color, @purple_3, 0.43);
            }}
            .no-bold {{
              font-weight: normal;
            }}
            box.focus-pill-group > button.focus-pill-segment {{
              min-width: 28px;
              min-height: 28px;
              padding: 4px 8px;
              margin: 0;
              border: none;
              box-shadow: none;
              background-image: none;
            }}
            button.focus-ai-view-active,
            button.focus-ai-view-active:hover,
            button.focus-ai-view-active:active {{
              background-color: alpha(@window_fg_color, 0.08);
              color: @window_fg_color;
              background-image: none;
              box-shadow: none;
            }}
            button.focus-ai-view-active image {{
              color: @window_fg_color;
            }}
            .case-list-frame {{
              border-radius: 8px;
              background: transparent;
            }}
            .case-list-frame > viewport {{
              background: transparent;
            }}
            list.case-list {{
              background-color: @window_bg_color;
              border-radius: 8px;
            }}
            list.case-list row.case-cache-row {{
              border-radius: 6px;
              margin: 1px 2px;
              background-color: transparent;
            }}
            list.case-list row.case-cache-row > box {{
              border-radius: 6px;
            }}
            list.case-list row.case-cache-row:hover {{
              background-color: alpha(@window_fg_color, 0.06);
            }}
            list.case-list row:selected {{
              background-color: alpha(@window_fg_color, 0.08);
              color: @window_fg_color;
            }}
            list.case-list row:selected label {{
              color: @window_fg_color;
            }}
            list.research-set-menu {{
              background-color: transparent;
            }}
            list.research-set-menu row {{
              background-color: transparent;
              border-radius: 6px;
              margin: 0;
            }}
            list.research-set-menu row > box {{
              padding: 0;
            }}
            list.research-set-menu row:hover {{
              background-color: transparent;
            }}
            button.case-row-icon-button {{
              min-width: 24px;
              min-height: 24px;
              padding: 2px;
              border-radius: 6px;
              color: alpha(@window_fg_color, 0.45);
            }}
            button.case-row-icon-button:hover {{
              background-color: alpha(@window_fg_color, 0.08);
              color: alpha(@window_fg_color, 0.75);
            }}
            button.cache-row-remove-button {{
              background-color: transparent;
              color: alpha(@window_fg_color, 0.14);
            }}
            list.case-list row.case-cache-row:hover button.cache-row-remove-button,
            list.case-list row.case-cache-row:selected button.cache-row-remove-button,
            button.cache-row-remove-button:focus-visible {{
              color: alpha(@window_fg_color, 0.52);
            }}
            button.cache-row-remove-button:hover {{
              background-color: alpha(@window_fg_color, 0.08);
              color: alpha(@window_fg_color, 0.78);
            }}
            label.cache-section-label {{
              font-weight: 600;
            }}
            .case-completion-results {{
              background: transparent;
              border: none;
              box-shadow: none;
            }}
            .case-completion-results > viewport {{
              background: transparent;
            }}
            list.case-completion-list {{
              min-width: 260px;
              padding: 2px;
              background-color: transparent;
            }}
            .case-completion-row {{
              border-radius: 4px;
              padding: 3px 6px;
            }}
            .case-completion-row label {{
              font-size: 0.92rem;
            }}
            box.reader-find-chip {{
              background-color: alpha(@window_bg_color, 0.96);
              border: 1px solid alpha(@window_fg_color, 0.14);
              border-radius: 8px;
              padding: 4px;
              box-shadow: 0 2px 8px alpha(@window_fg_color, 0.16);
            }}
            entry.reader-find-entry {{
              min-width: 220px;
            }}
            label.reader-find-count {{
              min-width: 44px;
              font-size: 0.86rem;
              color: alpha(@window_fg_color, 0.72);
            }}
            box.reader-busy-chip {{
              background-color: alpha(@window_bg_color, 0.96);
              border: 1px solid alpha(@window_fg_color, 0.14);
              border-radius: 8px;
              padding: 8px 12px;
              box-shadow: 0 2px 8px alpha(@window_fg_color, 0.16);
            }}
            label.reader-busy-label {{
              font-size: 0.9rem;
              color: alpha(@window_fg_color, 0.72);
            }}
            """.encode("utf-8") + (RESEARCH_CACHE_CSS + OUTLINE_CSS).encode("utf-8")
        )
        if self._css_provider is None and (display := Gdk.Display.get_default()):
            Gtk.StyleContext.add_provider_for_display(
                display,
                provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
            )
        self._css_provider = provider

    def _build_ui(self) -> Gtk.Widget:
        toolbar_view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title=APP_NAME))
        header.pack_end(self._build_menu_button())
        toolbar_view.add_top_bar(header)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        root.set_margin_top(10)
        root.set_margin_bottom(10)
        root.set_margin_start(10)
        root.set_margin_end(10)
        self._install_case_completion_click_away(root)
        self._install_reader_find_key_controller(root)

        # A horizontal Box misreports minimum vs natural height while the
        # masthead changes rows at narrow allocations. Keep the same two columns.
        main = Gtk.Grid(column_spacing=8, hexpand=True, vexpand=True)
        main.attach(self._build_sidebar(), 0, 0, 1, 1)
        main.attach(self._build_right_side(), 1, 0, 1, 1)
        root.append(main)

        toast_overlay = Adw.ToastOverlay()
        toast_overlay.set_child(root)
        self._toast_overlay = toast_overlay
        toolbar_view.set_content(toast_overlay)
        return toolbar_view

    def _build_menu_button(self) -> Gtk.MenuButton:
        menu = Gio.Menu()
        for entries in (
            (("Update Prior Brief Library", "win.update_brief_library"),),
            (
                ("Settings", "win.settings"),
                ("Keyboard Shortcuts", "win.show_shortcuts"),
            ),
            (
                ("CLI Commands", "win.show_cli_commands"),
                ("D-Bus Commands", "win.show_dbus_commands"),
            ),
        ):
            section = Gio.Menu()
            for label, action in entries:
                section.append(label, action)
            menu.append_section(None, section)
        button = Gtk.MenuButton(icon_name="open-menu-symbolic")
        button.set_tooltip_text("Menu")
        button.set_menu_model(menu)
        return button

    def _build_sidebar(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_size_request(320, -1)
        box.set_hexpand(False)
        box.set_halign(Gtk.Align.START)

        input_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        input_row.set_hexpand(True)

        self.citation_entry = Gtk.Entry()
        self.citation_entry.set_hexpand(True)
        self.citation_entry.set_width_chars(18)
        self.citation_entry.set_max_width_chars(24)
        self.citation_entry.set_placeholder_text("Citation or case name")
        self.citation_entry.connect("activate", self._on_lookup_clicked)
        self.citation_entry.connect("changed", self._on_citation_entry_changed)
        key_controller = Gtk.EventControllerKey()
        key_controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        key_controller.connect("key-pressed", self._on_citation_entry_key_pressed)
        self.citation_entry.add_controller(key_controller)
        focus_controller = Gtk.EventControllerFocus()
        focus_controller.connect("leave", self._on_case_completion_focus_leave)
        self.citation_entry.add_controller(focus_controller)
        input_row.append(self.citation_entry)

        box.append(input_row)
        box.append(self._build_case_completion_results())

        box.append(self._build_current_case_context())
        box.append(self._build_research_cache_header())

        self.case_list = Gtk.ListBox()
        self.case_list.add_css_class("research-cache")
        self._watch_research_cache_appearance()
        self.case_list.add_css_class("case-list")
        self.case_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.case_list.set_sort_func(self._sort_research_cache_rows)
        self.case_list.connect("row-selected", self._on_case_selected)

        scroller = Gtk.ScrolledWindow()
        scroller.add_css_class("case-list-frame")
        scroller.set_overflow(Gtk.Overflow.HIDDEN)
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_child(self.case_list)
        scroller.set_vexpand(True)
        box.append(scroller)
        return box

    def _build_current_case_context(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_hexpand(True)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        header.set_hexpand(True)

        heading = Gtk.Label(label="Current Case", xalign=0)
        heading.add_css_class("heading")
        heading.set_hexpand(True)
        header.append(heading)

        refresh_button = Gtk.Button(icon_name="view-refresh-symbolic")
        refresh_button.add_css_class("flat")
        refresh_button.add_css_class("case-row-icon-button")
        refresh_button.set_tooltip_text("Refresh Current Case documents")
        refresh_button.set_valign(Gtk.Align.CENTER)
        refresh_button.connect("clicked", self._on_refresh_current_case_clicked)
        header.append(refresh_button)

        box.append(header)

        list_box = Gtk.ListBox()
        list_box.add_css_class("case-list")
        list_box.set_selection_mode(Gtk.SelectionMode.SINGLE)
        list_box.connect("row-activated", self._on_current_case_context_activated)

        row = Gtk.ListBoxRow()
        row.set_selectable(True)
        row.set_activatable(True)
        row.add_css_class("case-cache-row")

        row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        row_box.set_margin_top(8)
        row_box.set_margin_bottom(8)
        row_box.set_margin_start(8)
        row_box.set_margin_end(8)

        icon = Gtk.Image(icon_name="text-x-generic-symbolic")
        icon.set_valign(Gtk.Align.START)
        row_box.append(icon)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text_box.set_hexpand(True)
        title = Gtk.Label(label="Current Case", xalign=0)
        title.set_wrap(True)
        text_box.append(title)
        subtitle = Gtk.Label(label="Statement of Case and Facts", xalign=0)
        subtitle.add_css_class("dim-label")
        subtitle.set_wrap(True)
        text_box.append(subtitle)
        row_box.append(text_box)

        row.set_child(row_box)
        list_box.append(row)
        box.append(list_box)

        document_list = Gtk.ListBox()
        document_list.add_css_class("case-list")
        document_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        document_list.set_visible(False)
        document_list.connect(
            "row-activated",
            self._on_current_case_document_activated,
        )
        box.append(document_list)

        self._current_case_context_list = list_box
        self._current_case_context_row = row
        self._current_case_context_title = title
        self._current_case_context_subtitle = subtitle
        self._current_case_document_list = document_list
        self._refresh_current_case_context()
        return box

    def _build_current_case_document_row(
        self,
        document: CurrentCaseDocument,
    ) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.set_selectable(True)
        row.set_activatable(True)
        row.add_css_class("case-cache-row")
        setattr(row, "_open_law_lens_current_case_document", document)

        row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        row_box.set_margin_top(8)
        row_box.set_margin_bottom(8)
        row_box.set_margin_start(8)
        row_box.set_margin_end(8)

        icon = Gtk.Image(icon_name="text-x-generic-symbolic")
        icon.set_valign(Gtk.Align.START)
        row_box.append(icon)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text_box.set_hexpand(True)
        title = Gtk.Label(label=document.title, xalign=0)
        title.set_wrap(True)
        text_box.append(title)
        subtitle = Gtk.Label(label=document.relative_path.as_posix(), xalign=0)
        subtitle.add_css_class("dim-label")
        subtitle.set_wrap(True)
        subtitle.set_tooltip_text(str(document.path))
        text_box.append(subtitle)
        row_box.append(text_box)

        row.set_child(row_box)
        return row

    def _sync_current_case_document_rows(
        self,
        case_name: str,
        case_dir: Path | None = None,
    ) -> None:
        list_box = self._current_case_document_list
        if list_box is None:
            return
        documents: tuple[CurrentCaseDocument, ...] = ()
        if case_name:
            try:
                resolved_dir = case_dir or resolve_case_dir(case_name)
                documents = find_current_case_documents(resolved_dir)
            except (CurrentCaseError, OSError):
                documents = ()
        if hasattr(self, '_history') and hasattr(self, 'reader_header_box'):
            valid = {('current_case_document', f'{case_name}:{d.relative_path.as_posix()}') for d in documents}
            if self._current_case_socf_path:
                valid.add(('socf', case_name))
            self._prune_reader(lambda key: key[0] in {'socf', 'current_case_document'} and key not in valid)
        if documents == self._current_case_documents:
            list_box.set_visible(bool(documents))
            return

        selected_row = list_box.get_selected_row()
        selected = (
            getattr(selected_row, "_open_law_lens_current_case_document", None)
            if selected_row is not None
            else None
        )
        selected_path = selected.path if isinstance(selected, CurrentCaseDocument) else None

        child = list_box.get_first_child()
        while child is not None:
            next_child = child.get_next_sibling()
            list_box.remove(child)
            child = next_child

        selected_replacement: Gtk.ListBoxRow | None = None
        for document in documents:
            row = self._build_current_case_document_row(document)
            list_box.append(row)
            if document.path == selected_path:
                selected_replacement = row
        self._current_case_documents = documents
        list_box.set_visible(bool(documents))
        if selected_replacement is not None:
            list_box.select_row(selected_replacement)

    def _build_research_cache_header(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        box.set_hexpand(True)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        header.set_hexpand(True)

        heading = Gtk.Label(label="Research Cache", xalign=0)
        heading.add_css_class("heading")
        heading.set_hexpand(True)
        header.append(heading)

        save_button = Gtk.Button(icon_name="document-save-symbolic")
        save_button.add_css_class("flat")
        save_button.add_css_class("case-row-icon-button")
        save_button.set_action_name("win.save_research_set")
        save_button.set_tooltip_text("Save Research Set")
        save_button.set_valign(Gtk.Align.CENTER)
        header.append(save_button)

        open_button = Gtk.MenuButton(icon_name="folder-open-symbolic")
        open_button.add_css_class("flat")
        open_button.add_css_class("case-row-icon-button")
        open_button.set_tooltip_text("Open Research Set")
        open_button.set_valign(Gtk.Align.CENTER)
        self._research_sets_menu_button = open_button
        OpenLawLensWindow._refresh_research_sets_menu(self)
        header.append(open_button)

        clear_button = Gtk.Button(icon_name="edit-clear-symbolic")
        clear_button.add_css_class("flat")
        clear_button.add_css_class("case-row-icon-button")
        clear_button.set_action_name("win.clear_cache")
        clear_button.set_tooltip_text("Clear Research Cache")
        clear_button.set_valign(Gtk.Align.CENTER)
        header.append(clear_button)

        self._research_set_label = Gtk.Label(label="", xalign=0)
        self._research_set_label.add_css_class("dim-label")
        # Status/name changes must not increase the sidebar's preferred width.
        self._research_set_label.set_wrap(True)
        self._research_set_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self._research_set_label.set_max_width_chars(1)
        self._research_set_label.set_visible(False)
        box.append(header)
        box.append(self._research_set_label)
        return box

    def _refresh_research_sets_menu(self) -> None:
        button = getattr(self, "_research_sets_menu_button", None)
        if button is None:
            return
        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        box.set_margin_top(3)
        box.set_margin_bottom(3)
        box.set_margin_start(3)
        box.set_margin_end(3)

        client = getattr(self, "client", None)
        if client is None:
            research_sets: list[ResearchSet] = []
        else:
            research_sets = client.library.list_research_sets()
        if not research_sets:
            empty = Gtk.Label(label="No saved research sets.", xalign=0)
            empty.add_css_class("dim-label")
            empty.set_margin_top(6)
            empty.set_margin_bottom(6)
            empty.set_margin_start(6)
            empty.set_margin_end(6)
            box.append(empty)
        else:
            list_box = Gtk.ListBox()
            list_box.add_css_class("research-set-menu")
            list_box.set_selection_mode(Gtk.SelectionMode.NONE)
            for research_set in research_sets:
                list_box.append(OpenLawLensWindow._build_research_set_row(self, research_set, popover))
            box.append(list_box)

        popover.set_child(box)
        button.set_popover(popover)

    def _build_case_completion_results(self) -> Gtk.Widget:
        scroller = Gtk.ScrolledWindow()
        scroller.add_css_class("case-completion-results")
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_max_content_height(220)
        scroller.set_propagate_natural_height(True)
        scroller.set_visible(False)

        list_box = Gtk.ListBox()
        list_box.add_css_class("case-completion-list")
        list_box.set_selection_mode(Gtk.SelectionMode.SINGLE)
        list_box.connect("row-activated", self._on_case_completion_row_activated)
        focus_controller = Gtk.EventControllerFocus()
        focus_controller.connect("leave", self._on_case_completion_focus_leave)
        list_box.add_controller(focus_controller)
        scroller.set_child(list_box)

        self._case_completion_results_scroller = scroller
        self._case_completion_list_box = list_box
        return scroller

    def _refresh_case_suggestion_index(self, *, force: bool = False) -> None:
        if self._case_suggestions_loaded and not force:
            return
        self._case_suggestions = self._load_case_suggestion_index()
        self._case_suggestions_loaded = True

    def _load_case_suggestion_index(self) -> list[CaseSuggestion]:
        configured_path = concordance_file_path()
        concordance_suggestions: list[CaseSuggestion] = []
        if configured_path is not None:
            concordance_suggestions = [
                *load_concordance_case_suggestions(configured_path),
                *load_concordance_statute_suggestions(configured_path),
                *load_concordance_rule_suggestions(configured_path),
            ]
        # Publish the inexpensive concordance before parsing saved opinions.
        # Both callbacks run on GTK; the expensive library scan stays here in
        # the worker and must never be repeated by the Enter handler.
        GLib.idle_add(self._publish_concordance_suggestions, concordance_suggestions)
        library_suggestions = case_suggestions_from_library(self.client.library)
        return merge_case_suggestions(
            concordance_suggestions,
            library_suggestions,
        )

    def _refresh_case_suggestion_index_async(self, *, force: bool = False) -> None:
        if self._case_suggestion_refresh_pending:
            return
        if self._case_suggestions_loaded and not force:
            return
        self._case_suggestion_refresh_pending = True
        self._start_background_worker(
            self._load_case_suggestion_index,
            on_success=self._finish_case_suggestion_index_refresh,
            on_error=lambda _exc: self._finish_case_suggestion_index_refresh(self._case_suggestions),
        )

    def _case_suggestion_index_worker(self) -> None:
        try:
            suggestions = self._load_case_suggestion_index()
        except Exception:
            GLib.idle_add(self._finish_case_suggestion_index_refresh, self._case_suggestions)
            return
        GLib.idle_add(self._finish_case_suggestion_index_refresh, suggestions)

    def _citation_entry_has_focus(self) -> bool:
        # GTK4 focuses the GtkText child, not necessarily its GtkEntry wrapper.
        focused = self.get_focus()
        while focused is not None:
            if focused is self.citation_entry:
                return True
            focused = focused.get_parent()
        return False

    def _publish_concordance_suggestions(self, suggestions: list[CaseSuggestion]) -> bool:
        self._case_suggestions = merge_case_suggestions(suggestions, self._case_suggestions)
        if self._citation_entry_has_focus():
            self._show_case_completion(matching_case_suggestions(
                self.citation_entry.get_text().strip(), self._case_suggestions,
            ))
        return False

    def _finish_case_suggestion_index_refresh(self, suggestions: list[CaseSuggestion]) -> bool:
        self._case_suggestions = suggestions
        self._case_suggestions_loaded = True
        self._case_suggestion_refresh_pending = False
        if self._citation_entry_has_focus():
            query = self.citation_entry.get_text().strip()
            self._show_case_completion(matching_case_suggestions(query, self._case_suggestions))
        return False

    def _on_citation_entry_changed(self, _entry: Gtk.Entry) -> None:
        if self._case_completion_changing:
            return
        if not self._case_suggestions_loaded:
            self._refresh_case_suggestion_index_async()
        query = self.citation_entry.get_text().strip()
        matches = matching_case_suggestions(query, self._case_suggestions)
        self._show_case_completion(matches)

    def _on_citation_entry_key_pressed(
        self,
        _controller: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        _state: Gdk.ModifierType,
    ) -> bool:
        if (
            self._case_completion_results_scroller is None
            or not self._case_completion_results_scroller.get_visible()
        ):
            return False
        if keyval == Gdk.KEY_Down:
            self._move_case_completion_selection(1)
            return True
        if keyval == Gdk.KEY_Up:
            self._move_case_completion_selection(-1)
            return True
        if keyval in {Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_Tab}:
            return self._apply_case_completion_selection()
        if keyval == Gdk.KEY_Escape:
            self._hide_case_completion()
            return True
        return False

    def _show_case_completion(self, matches: list[CaseSuggestion]) -> None:
        entry_had_focus = self.citation_entry.has_focus()
        self._case_completion_matches = matches
        self._case_completion_selected_index = 0
        if self._case_completion_results_scroller is None or self._case_completion_list_box is None:
            return
        while row := self._case_completion_list_box.get_row_at_index(0):
            self._case_completion_list_box.remove(row)
        if not matches:
            self._hide_case_completion()
            if entry_had_focus:
                self.citation_entry.grab_focus()
            return
        for index, suggestion in enumerate(matches):
            row = Gtk.ListBoxRow()
            row.set_selectable(True)
            row.set_activatable(True)
            row.add_css_class("case-completion-row")
            row._open_law_lens_case_suggestion_index = index

            title = Gtk.Label(label=suggestion.label, xalign=0)
            title.set_ellipsize(Pango.EllipsizeMode.END)
            title.set_tooltip_text(suggestion.label)
            row.set_child(title)
            self._case_completion_list_box.append(row)
        first_row = self._case_completion_list_box.get_row_at_index(0)
        if first_row is not None:
            self._case_completion_list_box.select_row(first_row)
        self._case_completion_results_scroller.set_visible(True)
        if entry_had_focus:
            self.citation_entry.grab_focus()

    def _hide_case_completion(self) -> None:
        if self._case_completion_results_scroller is not None:
            self._case_completion_results_scroller.set_visible(False)

    def _on_case_completion_focus_leave(self, _controller: Gtk.EventControllerFocus) -> None:
        GLib.idle_add(self._hide_case_completion_if_focus_outside)

    def _hide_case_completion_if_focus_outside(self) -> bool:
        if (
            self._case_completion_results_scroller is None
            or not self._case_completion_results_scroller.get_visible()
        ):
            return False
        focused = self.get_focus()
        if focused is not None and self._case_completion_contains_widget(focused):
            return False
        self._hide_case_completion()
        return False

    def _case_completion_contains_widget(self, widget: Gtk.Widget) -> bool:
        candidates = [
            self.citation_entry,
            self._case_completion_results_scroller,
            self._case_completion_list_box,
        ]
        current: Gtk.Widget | None = widget
        while current is not None:
            if any(current is candidate for candidate in candidates if candidate is not None):
                return True
            current = current.get_parent()
        return False

    def _install_case_completion_click_away(self, widget: Gtk.Widget) -> None:
        click = Gtk.GestureClick()
        click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        click.connect("pressed", self._on_case_completion_root_pressed)
        widget.add_controller(click)
        self._case_completion_click_gesture = click

    def _on_case_completion_root_pressed(
        self,
        gesture: Gtk.GestureClick,
        _n_press: int,
        x: float,
        y: float,
    ) -> None:
        if (
            self._case_completion_results_scroller is None
            or not self._case_completion_results_scroller.get_visible()
        ):
            return
        widget = gesture.get_widget()
        if widget is None:
            return
        picked = widget.pick(x, y, Gtk.PickFlags.DEFAULT)
        if picked is not None and self._case_completion_contains_widget(picked):
            return
        self._hide_case_completion()

    def _move_case_completion_selection(self, direction: int) -> None:
        if not self._case_completion_matches or self._case_completion_list_box is None:
            return
        count = len(self._case_completion_matches)
        self._case_completion_selected_index = (self._case_completion_selected_index + direction) % count
        row = self._case_completion_list_box.get_row_at_index(self._case_completion_selected_index)
        if row is not None:
            self._case_completion_list_box.select_row(row)

    def _on_case_completion_row_activated(self, _list_box: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
        index = getattr(row, "_open_law_lens_case_suggestion_index", None)
        if isinstance(index, int):
            self._case_completion_selected_index = index
        self._apply_case_completion_selection()

    def _apply_case_completion_selection(self) -> bool:
        if not self._case_completion_matches:
            return False
        index = max(0, min(self._case_completion_selected_index, len(self._case_completion_matches) - 1))
        suggestion = self._case_completion_matches[index]
        self._case_completion_changing = True
        try:
            self.citation_entry.set_text("")
            self.citation_entry.set_position(-1)
        finally:
            self._case_completion_changing = False
        self._hide_case_completion()
        self.citation_entry.grab_focus()
        self._open_case_suggestion(suggestion)
        return True

    def _open_case_suggestion(self, suggestion: CaseSuggestion) -> None:
        if suggestion.authority_type == "statute":
            self._start_statute_lookup(suggestion.lookup_text)
            return
        if suggestion.authority_type == "rule":
            self._start_rule_lookup(suggestion.lookup_text)
            return
        if suggestion.cluster_id:
            OpenLawLensWindow._begin_reader_change(self)
            self._case_load_generation += 1
            generation = self._case_load_generation
            self._set_status(f"Opening {suggestion.lookup_text} from Library...")
            self._set_reader_busy(True, "Opening from Library...")
            cache_generation = self._research_cache_generation
            thread = self._update_thread(
                target=self._library_case_suggestion_worker,
                args=(suggestion, cache_generation, generation),
                daemon=True,
            )
            thread.start()
            return
        self._start_lookup(suggestion.lookup_text)

    def _library_case_suggestion_worker(
        self,
        suggestion: CaseSuggestion,
        cache_generation: int,
        generation: int,
    ) -> None:
        def finish(cluster: dict[str, Any] | None, error: str = '') -> bool:
            if generation != self._case_load_generation or cache_generation != self._research_cache_generation:
                return False
            if error:
                return self._apply_error(error)
            if cluster is None:
                return self._start_lookup_from_idle(suggestion.lookup_text)
            return self._finish_library_case_suggestion_open(
                LibrarySuggestionOpenResult(suggestion.lookup_text, cluster, cache_generation),
            )

        try:
            cluster = self.client.library.read_cluster(suggestion.cluster_id)
        except Exception as exc:
            GLib.idle_add(finish, None, f"Unable to open {suggestion.lookup_text}: {exc}")
        else:
            GLib.idle_add(finish, cluster)

    @reader_continuation
    def _start_lookup_from_idle(self, lookup_text: str) -> bool:
        self._start_lookup(lookup_text)
        return False

    @reader_continuation
    def _finish_library_case_suggestion_open(self, result: LibrarySuggestionOpenResult) -> bool:
        if result.cache_generation != self._research_cache_generation:
            return False
        cluster_id = self.client.cache.upsert_cluster(result.cluster)
        if not cluster_id:
            self._start_lookup(result.lookup_text)
            return False
        self._set_sidebar_clusters(self.client.cached_clusters(), select_cluster_id=cluster_id)
        self._refresh_case_suggestion_index_async(force=True)
        if self.case_list.get_selected_row() is None:
            OpenLawLensWindow._new_reader_request(self)
            self._set_reader_busy(False)
            self._set_status(f"Library: cached {result.lookup_text}, but could not select the case.")
        else:
            self._set_status(f"Library: opened {result.lookup_text}.")
        return False

    def _lookup_text_from_entry(self, entry_text: str) -> str:
        # A fully qualified enactment is already deterministic. Do not wait for
        # unrelated opinion parsing or let a partial suggestion resolve it to
        # a different section. Use only the current in-memory index otherwise.
        if parse_statute_citation(entry_text) is not None or parse_rule_citation(entry_text) is not None:
            return entry_text
        self._refresh_case_suggestion_index_async()
        return resolve_case_lookup_text(entry_text, self._case_suggestions) or entry_text

    def _build_right_side(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_hexpand(True)
        box.set_vexpand(True)
        box.set_halign(Gtk.Align.FILL)
        box.append(self._build_agent_box())

        self.reader_buffer = Gtk.TextBuffer()
        self.reader_buffer.connect("mark-set", self._on_reader_selection_changed)
        self._reader_heading_tag = self.reader_buffer.create_tag(
            "reader-opinion-heading",
            weight=Pango.Weight.BOLD,
            scale=1.08,
            pixels_above_lines=10,
            pixels_below_lines=4,
            foreground="#000000",
        )
        self._authority_tags = {
            'heading-child': self.reader_buffer.create_tag(
                'reader-child', weight=Pango.Weight.BOLD, pixels_above_lines=5, pixels_below_lines=2),
            'heading-deep': self.reader_buffer.create_tag(
                'reader-deep', weight=Pango.Weight.BOLD, pixels_above_lines=3, pixels_below_lines=1),
            'heading-separator': self.reader_buffer.create_tag('reader-separator', scale=0.12),
            'closing-space': self.reader_buffer.create_tag('reader-closing-space', scale=0.03),
            'closing-boundary': self.reader_buffer.create_tag('reader-closing-boundary', allow_breaks=False),
            'subdivision': self.reader_buffer.create_tag('reader-subdivision', weight=Pango.Weight.BOLD),
        }
        self._reader_brief_subheading_tag = self.reader_buffer.create_tag(
            "reader-brief-subheading",
            weight=Pango.Weight.BOLD,
            scale=1.0,
            pixels_above_lines=7,
            pixels_below_lines=3,
            foreground="#000000",
        )
        self.page_marker_tag = self.reader_buffer.create_tag(
            "page-marker",
            weight=Pango.Weight.SEMIBOLD,
            foreground=READER_PAGE_MARKER_FG,
            background=READER_NEUTRAL_HIGHLIGHT_BG,
            scale=READER_PAGE_MARKER_SCALE,
        )
        self._reader_page_marker_star_tag = self.reader_buffer.create_tag(
            "page-marker-hidden-star",
            invisible=True,
        )
        self._reader_citation_italic_tag = self.reader_buffer.create_tag(
            "reader-citation-italic",
            style=Pango.Style.ITALIC,
        )
        reader_colors = load_config()
        self._reader_highlight_tag = self.reader_buffer.create_tag(
            "agent-quote-highlight",
            background=reader_colors.linked_text_color,
        )
        self._reader_saved_highlight_tag = self.reader_buffer.create_tag(
            "reader-saved-highlight",
            background="#fff0a6",
            foreground="#1f1f1f",
        )
        self._reader_find_tag = self.reader_buffer.create_tag(
            "reader-find-match",
            background=reader_colors.search_match_color,
        )
        self._reader_find_current_tag = self.reader_buffer.create_tag(
            "reader-find-current-match",
            background=reader_colors.search_match_color,
            weight=Pango.Weight.BOLD,
        )
        self._reader_brief_search_tag = self.reader_buffer.create_tag(
            "reader-brief-search-match",
            background=reader_colors.search_match_color,
        )
        self._reader_brief_search_current_tag = self.reader_buffer.create_tag(
            "reader-brief-search-current-match",
            background=reader_colors.search_match_color,
            weight=Pango.Weight.BOLD,
        )
        self.reader_header_box = Gtk.Grid(column_spacing=6, row_spacing=3)
        self._compact_header = False
        self.reader_header_box.add_tick_callback(self._layout_reader_header)
        self.reader_header_box.add_css_class("reader-masthead")
        self.reader_header_box.set_hexpand(True)
        self.reader_header_box.set_visible(False)

        self.reader_header_leading_spacer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                                                    valign=Gtk.Align.START, spacing=1)
        self.reader_header_leading_spacer.set_hexpand(False)
        self.reader_header_box.attach(self.reader_header_leading_spacer, 0, 0, 1, 1)

        self.reader_header_center_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=3,
        )
        self.reader_header_center_box.set_hexpand(True)

        self.reader_header_label = Gtk.Label(label="", xalign=0.5)
        self.reader_header_label.add_css_class("reader-masthead-title")
        self.reader_header_label.set_wrap(True)
        self.reader_header_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.reader_header_label.set_justify(Gtk.Justification.CENTER)
        self.reader_header_label.set_selectable(True)
        self.reader_header_label.set_hexpand(True)
        self.reader_header_center_box.append(self.reader_header_label)

        self.reader_header_metadata_label = Gtk.Label(label="", xalign=0.5)
        self.reader_header_metadata_label.add_css_class("reader-masthead-metadata")
        self.reader_header_metadata_label.set_wrap(True)
        self.reader_header_metadata_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.reader_header_metadata_label.set_justify(Gtk.Justification.CENTER)
        self.reader_header_metadata_label.set_hexpand(True)
        self.reader_header_metadata_label.set_visible(False)
        self.reader_header_center_box.append(self.reader_header_metadata_label)

        self.reader_source_label = Gtk.Label(label="", xalign=0)
        self.reader_source_label.add_css_class("reader-masthead-source")
        self.reader_source_label.set_single_line_mode(True)
        self.reader_source_label.set_halign(Gtk.Align.START)
        self.reader_source_label.set_valign(Gtk.Align.START)
        self.reader_source_label.set_hexpand(False)
        self.reader_source_label.set_can_target(True)
        # Keep an empty line above navigation even when there is no source.
        self.reader_header_leading_spacer.append(self.reader_source_label)
        self.reader_navigation_row = Gtk.Box(halign=Gtk.Align.START)
        for _, name, key, icon in READER_DIRECTIONS:
            image = Gtk.Image(icon_name=f'go-{icon}-symbolic', pixel_size=16)
            button = Gtk.Button(child=image, action_name='win.reader_' + name.lower(),
                                tooltip_text=f'{name} (Alt+{key})', valign=Gtk.Align.CENTER)
            button.update_property([Gtk.AccessibleProperty.LABEL], [name])
            button.add_css_class('flat')
            button.add_css_class('reader-history')
            self.reader_navigation_row.append(button)
        self.reader_header_leading_spacer.append(self.reader_navigation_row)
        self.reader_header_box.attach(self.reader_header_center_box, 1, 0, 1, 1)

        self.reader_header_action_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.reader_header_action_box.set_halign(Gtk.Align.END)
        self.reader_header_action_box.set_valign(Gtk.Align.CENTER)
        self.reader_header_action_box.set_hexpand(True)
        # Balance columns, not the action row itself: when source text is wider,
        # the row must still sit at the far right of its balanced column.
        self.reader_header_trailing_spacer = Gtk.Box()
        self.reader_header_trailing_spacer.set_hexpand(False)
        self.reader_header_trailing_spacer.append(self.reader_header_action_box)
        self.reader_header_box.attach(self.reader_header_trailing_spacer, 2, 0, 1, 1)

        self.reader_header_size_group = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        self.reader_header_size_group.add_widget(self.reader_header_leading_spacer)
        self.reader_header_size_group.add_widget(self.reader_header_trailing_spacer)

        self.reader_clipboard_button = self._build_reader_clipboard_button()
        self.reader_header_action_box.append(self.reader_clipboard_button)
        self.case_briefs_button = Gtk.Button(icon_name="folder-saved-search-symbolic")
        self.case_briefs_button.add_css_class("reader-masthead-action-button")
        self.case_briefs_button.set_tooltip_text("Find in Prior Briefs")
        self.case_briefs_button.update_property([Gtk.AccessibleProperty.LABEL], ["Find in Prior Briefs"])
        self.case_briefs_button.set_visible(False)
        self.case_briefs_button.connect("clicked", self._find_case_in_briefs)
        self.reader_header_action_box.append(self.case_briefs_button)

        self.reader_subsequent_treatment_button = Gtk.Button(icon_name="citation-tree-symbolic")
        self.reader_subsequent_treatment_button.add_css_class("reader-masthead-action-button")
        self.reader_subsequent_treatment_button.set_tooltip_text("Analyze subsequent treatment")
        self.reader_subsequent_treatment_button.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Analyze subsequent treatment"]
        )
        self.reader_subsequent_treatment_button.set_valign(Gtk.Align.CENTER)
        self.reader_subsequent_treatment_button.set_visible(False)
        self.reader_subsequent_treatment_button.connect(
            "clicked",
            self._on_later_treatment_clicked,
        )
        self.reader_header_action_box.append(self.reader_subsequent_treatment_button)

        self.reader_find_paginated_button = Gtk.Button(icon_name="edit-find-symbolic")
        self.reader_find_paginated_button.add_css_class("reader-masthead-action-button")
        self.reader_find_paginated_button.set_tooltip_text("Find paginated copy")
        self.reader_find_paginated_button.set_valign(Gtk.Align.CENTER)
        self.reader_find_paginated_button.set_visible(False)
        self.reader_find_paginated_button.connect("clicked", self._on_find_paginated_copy_clicked)
        self.reader_header_action_box.append(self.reader_find_paginated_button)

        self.reader_save_prior_brief_button = Gtk.Button(icon_name="document-save-symbolic")
        self.reader_save_prior_brief_button.add_css_class("reader-masthead-action-button")
        self.reader_save_prior_brief_button.set_tooltip_text("Save original ODT as...")
        self.reader_save_prior_brief_button.set_visible(False)
        self.reader_save_prior_brief_button.connect(
            "clicked",
            self._on_save_prior_brief_clicked,
        )
        self.reader_header_action_box.append(self.reader_save_prior_brief_button)

        self.reader_cache_prior_brief_button = Gtk.Button(icon_name="bookmark-new-symbolic")
        self.reader_cache_prior_brief_button.add_css_class("reader-masthead-action-button")
        self.reader_cache_prior_brief_button.set_tooltip_text(
            "Add prior brief to Research Cache"
        )
        self.reader_cache_prior_brief_button.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Add prior brief to Research Cache"]
        )
        self.reader_cache_prior_brief_button.set_visible(False)
        self.reader_cache_prior_brief_button.connect(
            "clicked",
            self._on_cache_prior_brief_clicked,
        )
        self.reader_header_action_box.append(self.reader_cache_prior_brief_button)

        self.reader_view = Gtk.TextView(buffer=self.reader_buffer)
        self.reader_view.set_editable(False)
        self.reader_view.set_cursor_visible(False)
        self.reader_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.reader_view.set_left_margin(22)
        self.reader_view.set_right_margin(22)
        self.reader_view.set_top_margin(18)
        self.reader_view.set_bottom_margin(18)
        self.reader_view.add_css_class("case-reader")
        self._install_reader_find_key_controller(self.reader_view)
        self._install_reader_citation_link_controllers()

        reader_scroller = Gtk.ScrolledWindow()
        reader_scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        reader_scroller.set_hexpand(True)
        reader_scroller.set_vexpand(True)
        reader_scroller.set_child(self.reader_view)
        adjustment = reader_scroller.get_vadjustment()
        adjustment.connect('value-changed', self._queue_find_paint)
        adjustment.connect('changed', self._queue_find_paint)
        self.reader_view.connect('notify::width', self._queue_find_paint)
        self._reader_outline = ReaderOutline(self, reader_scroller)

        frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        frame.add_css_class("case-reader-frame")
        frame.set_hexpand(True)
        frame.set_vexpand(True)
        frame.set_halign(Gtk.Align.FILL)
        frame.append(self.reader_header_box)
        self.case_briefs_bar = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
        self.case_briefs_bar.set_visible(False)
        self.case_briefs_count = Gtk.Label()
        self.case_briefs_bar.append(self.case_briefs_count)
        for label, direction in (("Previous", -1), ("Next", 1)):
            button = Gtk.Button(label=label)
            button.connect("clicked", lambda _, d=direction: self._move_brief_search_match(d))
            self.case_briefs_bar.append(button)
        back = Gtk.Button(label="Back to case")
        back.connect("clicked", self._back_from_case_briefs)
        self.case_briefs_bar.append(back)
        frame.append(self.case_briefs_bar)
        find_overlay = Gtk.Overlay()
        find_overlay.set_child(reader_scroller)
        find_bar = self._build_reader_find_bar()
        find_overlay.add_overlay(find_bar)

        def reserve_find_space(bar, _param):
            # Keep the overlay anchored, but don't hide the first match under
            # it in a narrow reader (including at scroll offset zero).
            height = bar.measure(Gtk.Orientation.VERTICAL, -1).natural if bar.get_visible() else 0
            reader_scroller.set_margin_top(height)

        find_bar.connect('notify::visible', reserve_find_space)
        frame.append(find_overlay)
        reader_overlay = Gtk.Overlay()
        reader_overlay.set_hexpand(True)
        reader_overlay.set_vexpand(True)
        reader_overlay.set_child(frame)
        reader_overlay.add_overlay(self._build_reader_busy_indicator())
        box.append(reader_overlay)
        self.reader_buffer.set_text("")
        return box

    def _build_reader_busy_indicator(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        box.add_css_class("reader-busy-chip")
        box.set_halign(Gtk.Align.CENTER)
        box.set_valign(Gtk.Align.CENTER)
        box.set_can_target(False)
        box.set_visible(False)

        spinner = Gtk.Spinner()
        spinner.set_size_request(18, 18)
        box.append(spinner)

        label = Gtk.Label(label="Loading...", xalign=0)
        label.add_css_class("reader-busy-label")
        label.set_accessible_role(Gtk.AccessibleRole.STATUS)
        box.append(label)

        cancel = Gtk.Button(label="Cancel")
        cancel.add_css_class("flat")
        cancel.set_tooltip_text("Cancel Scholar recovery")
        cancel.connect("clicked", self._on_browser_recovery_cancel_clicked)
        cancel.set_visible(False)
        box.append(cancel)
        self._browser_recovery_cancel_button = cancel

        self._reader_busy_box = box
        self._reader_busy_spinner = spinner
        self._reader_busy_label = label
        return box

    def _build_reader_find_bar(self) -> Gtk.Widget:
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        bar.add_css_class("reader-find-chip")
        bar.set_halign(Gtk.Align.END)
        bar.set_valign(Gtk.Align.START)
        bar.set_margin_top(10)
        bar.set_margin_end(10)
        bar.set_visible(False)

        entry = Gtk.Entry()
        entry.add_css_class("reader-find-entry")
        entry.set_placeholder_text("Find in case")
        entry.connect("changed", self._on_reader_find_entry_changed)
        entry.connect("activate", self._on_reader_find_entry_activate)
        key_controller = Gtk.EventControllerKey()
        key_controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        key_controller.connect("key-pressed", self._on_reader_find_entry_key_pressed)
        entry.add_controller(key_controller)
        bar.append(entry)

        count = Gtk.Label(label="0/0")
        count.add_css_class("reader-find-count")
        count.set_xalign(0.5)
        bar.append(count)

        previous_button = Gtk.Button(icon_name="go-up-symbolic")
        previous_button.add_css_class("flat")
        previous_button.set_tooltip_text("Previous match")
        previous_button.connect("clicked", self._on_reader_find_previous_clicked)
        bar.append(previous_button)

        next_button = Gtk.Button(icon_name="go-down-symbolic")
        next_button.add_css_class("flat")
        next_button.set_tooltip_text("Next match")
        next_button.connect("clicked", self._on_reader_find_next_clicked)
        bar.append(next_button)

        close_button = Gtk.Button(icon_name="window-close-symbolic")
        close_button.add_css_class("flat")
        close_button.set_tooltip_text("Close find")
        close_button.connect("clicked", self._on_reader_find_close_clicked)
        bar.append(close_button)

        self._reader_find_bar = bar
        self._reader_find_entry = entry
        self._reader_find_count_label = count
        return bar

    def _publish_reader_authority(self, view: AuthorityReaderPayload | None) -> None:
        self._reader_link_press = None
        # A case can have a reader even without an ID suitable for This Document.
        self._rendered_case = view if isinstance(view, CaseReaderPayload) and view.text == self._reader_text else None
        source = view.authority if view is not None else None
        self._reader_authority_view = view if source is not None and source.text == self._reader_text else None

    def _set_reader_busy(self, busy: bool, text: str = "Loading...") -> None:
        if busy:
            OpenLawLensWindow._publish_reader_authority(self, None)
        if outline := getattr(self, '_reader_outline', None):
            outline.busy(busy)
        if self._reader_busy_box is None or self._reader_busy_spinner is None:
            return
        if self._reader_busy_label is not None:
            self._reader_busy_label.set_text(text)
        self._reader_busy_box.set_visible(busy)
        if busy:
            self._reader_busy_spinner.start()
        else:
            self._reader_busy_spinner.stop()

    def _build_agent_box(self) -> Gtk.Widget:
        frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        frame.add_css_class("ai-output-frame")
        frame.set_hexpand(True)
        frame.set_vexpand(False)
        frame.set_halign(Gtk.Align.FILL)

        frame.append(self._build_agent_ask_bar())
        frame.append(self._build_agent_output_header())

        self._agent_answer_buffer = Gtk.TextBuffer()
        self._agent_answer_view = Gtk.TextView(buffer=self._agent_answer_buffer)
        self._agent_answer_view.set_editable(False)
        self._agent_answer_view.set_cursor_visible(False)
        self._agent_answer_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self._agent_answer_view.set_left_margin(12)
        self._agent_answer_view.set_right_margin(12)
        self._agent_answer_view.set_top_margin(10)
        self._agent_answer_view.set_bottom_margin(10)
        self._agent_answer_view.add_css_class("agent-answer-view")
        self._install_agent_answer_link_controllers()
        answer_scroller = Gtk.ScrolledWindow()
        answer_scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        answer_scroller.set_propagate_natural_height(False)
        answer_scroller.set_min_content_height(AGENT_ANSWER_MIN_HEIGHT)
        answer_scroller.set_max_content_height(AGENT_ANSWER_MIN_HEIGHT)
        answer_scroller.set_size_request(-1, AGENT_ANSWER_MIN_HEIGHT)
        answer_scroller.set_child(self._agent_answer_view)
        self._agent_answer_scroller = answer_scroller
        frame.append(answer_scroller)

        if Vte is None:
            # Missing terminal support is explained only when an Agent task is requested.
            placeholder = Gtk.Box()
            self._agent_session_widget = placeholder
            frame.append(placeholder)
            self._set_agent_subview(AGENT_SUBVIEW_ANSWER)
            return frame

        terminal_frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        terminal_frame.add_css_class("agent-terminal-frame")
        terminal_frame.set_hexpand(True)
        terminal_frame.set_vexpand(False)
        terminal_frame.set_halign(Gtk.Align.FILL)
        terminal_frame.set_overflow(Gtk.Overflow.HIDDEN)

        Adw.StyleManager.get_default().connect(
            "notify::dark", self._on_agent_terminal_style_changed,
        )
        self._install_terminal(terminal_frame)
        frame.append(terminal_frame)
        self._agent_session_widget = terminal_frame
        self._set_agent_subview(AGENT_SUBVIEW_ANSWER)
        return frame

    def _install_terminal(self, terminal_frame: Gtk.Box) -> None:
        terminal = Vte.Terminal()
        terminal.set_hexpand(True)
        terminal.set_vexpand(True)
        terminal.add_css_class("agent-terminal")
        terminal.set_scrollback_lines(10_000)
        _apply_terminal_theme(terminal)
        key_controller = Gtk.EventControllerKey()
        key_controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        key_controller.connect("key-pressed", self._on_agent_terminal_key_pressed)
        terminal.add_controller(key_controller)
        terminal.connect("child-exited", self._on_agent_exited)
        terminal_frame.append(terminal)
        self._agent_terminal = terminal

    def _build_agent_ask_bar(self) -> Gtk.Widget:
        composer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        composer.add_css_class("research-composer")
        composer.set_hexpand(True)

        message_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, visible=False)
        self._composer_message_row = message_row
        spinner = Gtk.Spinner()
        spinner.set_size_request(16, 16)
        spinner.set_visible(False)
        message_row.append(spinner)
        message = Gtk.Label(label="", xalign=0)
        message.add_css_class("composer-message")
        message.set_wrap(True)
        message.set_hexpand(True)
        message.set_accessible_role(Gtk.AccessibleRole.STATUS)
        message_row.append(message)

        search_summary = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        search_summary.set_visible(False)
        previous_button = Gtk.Button(icon_name="go-up-symbolic")
        previous_button.add_css_class("flat")
        previous_button.set_tooltip_text("Previous brief-search match (Ctrl+Shift+G)")
        previous_button.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Previous brief-search match"]
        )
        previous_button.connect(
            "clicked", lambda _button: self._move_brief_search_match(-1)
        )
        search_summary.append(previous_button)
        next_button = Gtk.Button(icon_name="go-down-symbolic")
        next_button.add_css_class("flat")
        next_button.set_tooltip_text("Next brief-search match (Ctrl+G)")
        next_button.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Next brief-search match"]
        )
        next_button.connect(
            "clicked", lambda _button: self._move_brief_search_match(1)
        )
        search_summary.append(next_button)
        message_row.append(search_summary)
        composer.append(message_row)
        self._argument_analysis_choice_slot = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, visible=False)
        self._composer_spinner = spinner
        self._composer_message_label = message
        self._brief_search_summary_box = search_summary
        self._brief_search_previous_button = previous_button
        self._brief_search_next_button = next_button

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        bar = Gtk.Box(spacing=6)
        home = self._composer_home = Gtk.Button(icon_name='go-home-symbolic', visible=False)
        home.add_css_class('flat')
        home.set_tooltip_text('Home — return to Law')
        home.update_property([Gtk.AccessibleProperty.LABEL], ['Home'])
        home.connect('clicked', self._on_composer_choice, AGENT_MODE_GENERAL)
        bar.append(home)
        menu = self._agent_mode_menu = Gtk.MenuButton(always_show_arrow=True)
        menu.add_css_class('flat')
        popover = Gtk.Popover()
        items = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        popover.set_child(items)
        menu.set_popover(popover)
        for mode in (*QUERY_MODE_PRESENTATION, None):
            label = QUERY_MODE_LABELS[mode] if mode else argument_analysis.FEATURE_LABEL
            description = (QUERY_MODE_PRESENTATION[mode]['description'] if mode else
                           FILING_TASK_DESCRIPTION)
            item = Gtk.Button(label=label)
            item.add_css_class('flat')
            item.get_child().set_xalign(0)
            item.set_tooltip_text(description)
            item.update_property([Gtk.AccessibleProperty.DESCRIPTION], [description])
            item.connect('clicked', self._on_composer_choice, mode)
            items.append(item)
        bar.append(menu)
        bar.append(row)
        row.add_css_class("agent-ask-bar")
        row.set_hexpand(True)
        row.set_homogeneous(True)
        self._agent_ask_row = row
        self.agent_question_entry = Gtk.Entry()
        self.agent_question_entry.set_hexpand(True)
        self.agent_question_entry.set_width_chars(1)
        self.agent_question_entry.update_property(
            [Gtk.AccessibleProperty.LABEL], ["New Agent question"]
        )
        self.agent_question_entry.connect("activate", self._on_agent_launch)
        self.agent_question_entry.connect("changed", self._on_agent_question_changed)
        row.append(self.agent_question_entry)
        self._agent_followup_entry = Gtk.Entry()
        self._agent_followup_entry.set_hexpand(True)
        self._agent_followup_entry.set_width_chars(1)
        self._agent_followup_entry.set_placeholder_text("Follow up…")
        self._agent_followup_entry.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Agent follow-up question"]
        )
        self._agent_followup_entry.connect(
            "activate", self._on_agent_followup_activate
        )
        self._agent_followup_entry.connect("changed", self._on_agent_followup_changed)
        row.append(self._agent_followup_entry)
        composer.append(bar)
        composer.append(self._argument_analysis_choice_slot)

        self._set_agent_mode(AGENT_MODE_GENERAL)
        return composer

    def _on_composer_choice(self, button: Gtk.Button, mode: str | None) -> None:
        self._agent_mode_menu.popdown()
        if mode is None:
            self._on_argument_analysis_clicked(button)
            return
        self._set_agent_mode(mode)
        self._focus_entry_and_select_text(self.agent_question_entry)

    def _build_agent_output_header(self) -> Gtk.Widget:
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        header.add_css_class("agent-output-header")
        header.set_hexpand(True)

        tabs = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        tabs.add_css_class("focus-pill-group")
        self._agent_answer_button = self._build_agent_subview_button(
            "Answer", AGENT_SUBVIEW_ANSWER, "Show the latest linked Agent final answer"
        )
        tabs.append(self._agent_answer_button)
        self._agent_session_button = self._build_agent_subview_button(
            "Terminal", AGENT_SUBVIEW_SESSION, "Inspect the embedded Pi session"
        )
        self._agent_session_button.set_sensitive(Vte is not None)
        tabs.append(self._agent_session_button)
        self._law_badge = Gtk.Label(visible=False, valign=Gtk.Align.CENTER)
        tabs.append(self._law_badge)
        tabs.set_hexpand(True)
        header.append(tabs)
        self._agent_subview_strip = tabs

        self._agent_save_answer_button = Gtk.Button(label="Save")
        self._agent_save_answer_button.add_css_class("flat")
        self._agent_save_answer_button.add_css_class("no-bold")
        self._agent_save_answer_button.set_valign(Gtk.Align.CENTER)
        self._agent_save_answer_button.set_tooltip_text("Save final answer to Research Cache")
        self._agent_save_answer_button.set_sensitive(False)
        self._agent_save_answer_button.connect("clicked", self._on_save_agent_answer_clicked)
        header.append(self._agent_save_answer_button)

        collapse_button = Gtk.Button(label="Hide")
        collapse_button.add_css_class("flat")
        collapse_button.add_css_class("no-bold")
        collapse_button.set_valign(Gtk.Align.CENTER)
        collapse_button.set_tooltip_text("Hide Agent output")
        collapse_button.connect("clicked", self._on_agent_output_toggle_clicked)
        header.append(collapse_button)
        self._agent_output_toggle_button = collapse_button
        self._agent_output_header = header
        return header

    def _set_law_badge(self, task: str | None, request: AgentRequest) -> None:
        if task is None:
            self._law_badge.set_visible(False)
            self._law_badge.set_label('')
            self._law_badge.set_tooltip_text(None)
            return
        label, _ = LAW_BADGES[task]
        tooltip = law_badge_tooltip(task, request)
        self._law_badge.set_css_classes(['law-badge', label.lower()])
        self._law_badge.set_label(label)
        self._law_badge.set_tooltip_text(tooltip)
        self._law_badge.update_property([Gtk.AccessibleProperty.DESCRIPTION], [tooltip])
        self._law_badge.set_visible(True)

    def _build_reader_clipboard_button(self) -> Gtk.Button:
        button = Gtk.Button(icon_name=READER_CLIPBOARD_ICON)
        button.add_css_class("reader-masthead-action-button")
        button.set_tooltip_text("Copy citation")
        button.set_valign(Gtk.Align.CENTER)
        button.set_sensitive(False)
        button.connect("clicked", self._on_copy_reader_clipboard_clicked)
        return button

    def _build_agent_subview_button(
        self,
        label: str,
        subview_name: str,
        tooltip: str,
    ) -> Gtk.ToggleButton:
        button = Gtk.ToggleButton(label=label)
        button.add_css_class("flat")
        button.add_css_class("no-bold")
        button.add_css_class("focus-pill-segment")
        button.set_tooltip_text(tooltip)
        button.connect("toggled", self._on_agent_subview_button_toggled, subview_name)
        return button

    def _scope_presentation(self, mode: str | None = None) -> dict[str, str]:
        return QUERY_MODE_PRESENTATION.get(
            mode or self._selected_agent_mode,
            QUERY_MODE_PRESENTATION[AGENT_MODE_GENERAL],
        )

    def _set_composer_message(
        self,
        text: str,
        *,
        busy: bool = False,
        error: bool = False,
        search_summary: bool = False,
    ) -> None:
        # A rejected preflight keeps the previous output and its original badge.
        if getattr(self, '_law_badge', None) is not None and self._law_badge.get_label():
            routing = self._routing_generation == self._agent_request_generation
            self._law_badge.set_visible(not (routing and self._agent_request_pending))
        self._composer_message_row.set_visible(bool(text) or search_summary)
        label = self._composer_message_label
        spinner = self._composer_spinner
        if label is not None:
            label.set_text(text)
            if error:
                label.add_css_class("error")
            else:
                label.remove_css_class("error")
        self._composer_message_is_error = error
        if spinner is not None:
            spinner.set_visible(busy)
            if busy:
                spinner.start()
            else:
                spinner.stop()
        if self._brief_search_summary_box is not None:
            self._brief_search_summary_box.set_visible(search_summary)

    def _set_composer_idle(self) -> None:
        if getattr(self, "_agent_answer_finishing", False):
            self._set_composer_message("Preparing final answer…", busy=True)
            return
        if (
            getattr(self, "_agent_active", False)
            and (not getattr(self, "_agent_last_answer_text", "").strip()
                 or not getattr(self, "_agent_answer_eligible", False))
        ):
            self._set_composer_message("Agent is running…", busy=True)
            return
        self._set_composer_message("")

    def _set_composer_busy(self, text: str) -> None:
        self._set_composer_message(text, busy=True)

    def _set_composer_error(self, text: str) -> None:
        self._set_composer_message(text, error=True)

    def _show_toast(self, text: str, *, error: bool = False) -> None:
        if not text or self._toast_overlay is None:
            return
        if self._active_toast is not None:
            self._active_toast.dismiss()
        toast = Adw.Toast(title=GLib.markup_escape_text(text))
        toast.set_timeout(8 if error else 3)
        self._active_toast = toast
        toast.connect("dismissed", self._on_toast_dismissed, toast)
        self._toast_overlay.add_toast(toast)

    def _on_toast_dismissed(self, _toast: Adw.Toast, active: Adw.Toast) -> None:
        if self._active_toast is active:
            self._active_toast = None

    def _set_status(self, text: str) -> None:
        """Compatibility dispatcher for legacy call sites; no message history is kept."""
        if not text:
            return
        if text in task_prerequisites.MESSAGES.values() or text == "Settings changed. Submit the question again.":
            self._set_composer_error(text)
            return
        lower = text.casefold()
        if any(
            phrase in lower
            for phrase in (
                "embedded terminal is unavailable",
                "fact pattern file not found",
                "legal question to assess",
                "speech question file",
                "agent wrapper not found",
            )
        ):
            self._set_composer_error(text)
            return
        if lower.startswith("match "):
            self._set_composer_message(text, search_summary=True)
            return
        if lower.startswith("no prior briefs contain"):
            self._set_composer_message(text)
            return
        if lower.startswith("prior brief library:"):
            self._set_composer_idle()
            self._show_toast(text)
            return
        if any(word in lower for word in ("agent", "prior brief", "this authority")):
            if lower.startswith(("unable", "enter", "mark ", "no ", "selected ")) or " failed " in lower:
                self._set_composer_error(text)
            elif lower.startswith(("preparing", "updating", "auto-searching", "started")):
                self._set_composer_busy(text)
            elif "session ended" in lower:
                self._set_composer_idle()
            elif "final answer mirrored" in lower:
                self._set_composer_idle()
            else:
                self._set_composer_message(text)
            return
        if lower.startswith(("loading ", "looking up ", "opening ", "searching ", "fetching ")):
            self._set_reader_busy(True, text)
            return
        if lower.startswith(("loaded ", "opened ")):
            return
        error = lower.startswith(("unable", "could not", "failed", "no ", "not "))
        self._show_toast(text, error=error)

    def _update_thread(self, *, target, args=(), **kwargs):
        # Keep update guards active until the worker has queued its final GTK
        # callback, including workers that produce no visible busy spinner.
        pending = getattr(self, "_update_workers", None)
        if pending is None:
            pending = self._update_workers = set()
        token = object()
        pending.add(token)

        def finished():
            pending.discard(token)
            return False

        def work():
            try:
                target(*args)
            finally:
                GLib.idle_add(finished)

        return threading.Thread(target=work, **kwargs)

    def _start_background_worker(
        self,
        worker: Callable[[], Any],
        *,
        on_success: Callable[[Any], Any] | None = None,
        on_error: Callable[[BaseException], Any] | None = None,
        handled_exceptions: tuple[type[BaseException], ...] = (Exception,),
    ) -> threading.Thread:
        thread = self._update_thread(
            target=self._background_worker,
            args=(worker, on_success, on_error, handled_exceptions),
            daemon=True,
        )
        thread.start()
        return thread

    def _background_worker(
        self,
        worker: Callable[[], Any],
        on_success: Callable[[Any], Any] | None,
        on_error: Callable[[BaseException], Any] | None,
        handled_exceptions: tuple[type[BaseException], ...],
    ) -> None:
        try:
            result = worker()
        except handled_exceptions as exc:
            callback = on_error or (lambda error: self._apply_error(str(error)))
            GLib.idle_add(callback, exc)
            return
        if on_success is not None:
            GLib.idle_add(on_success, result)

    def app_update_blocked(self) -> str | None:
        if (getattr(self, '_case_render', None) or getattr(self, '_shared_render_generation', None)
                or getattr(self, "_update_workers", None)
                or getattr(self, "_prior_brief_save_dialogs", 0)
                or self._browser_recovery_running
                or self._case_suggestion_refresh_pending or getattr(self, "_agent_request_pending", False)
                or self._agent_active or self._agent_followup_pending or self._agent_answer_finishing
                or self._agent_answer_working or getattr(self, "_argument_analysis_dialog", None) is not None
                or getattr(self, "_argument_analysis_filing_choice", None) is not None):
            return "Wait for Agent, filing review, browser recovery, and background work to finish before restarting."
        if self._has_unsaved_agent_answer() or self._agent_followup_draft or any(
            entry is not None and entry.get_text() for entry in (self.agent_question_entry, self._agent_followup_entry)
        ):
            return "Save your answer and finish any question or follow-up draft before restarting."
        if self._active_research_set_dirty:
            return "Save the pending research set changes before restarting."
        if any(window not in (self, self._settings_window) and window.get_visible()
               for window in self.get_application().get_windows()):
            return "Close other Open Law Lens windows before restarting."
        return None

    def _shutdown_reader(self, *_args) -> None:
        if self._reader_processes.extraction.closed:
            return
        self.get_application().disconnect(self._reader_shutdown_signal)
        self._case_load_generation += 1
        self._reader_request = object()
        self._case_render = self._shared_render_generation = None
        self._cancel_find_work()
        self._find_buffer = None
        self._reader_processes.close()

    def _on_window_close_request(self, _window: Gtk.Window) -> bool:
        self._agent_request_generation = getattr(self, "_agent_request_generation", 0) + 1
        self._agent_request_pending = False
        if getattr(self, "_argument_analysis_filing_choice", None) is not None:
            self._discard_argument_analysis_filing_choice()
        if close_settings_before_parent(self.get_application()):
            return True
        self._agent_requests_closed = True
        if getattr(self, '_law_session', None) is not None:
            self._stop_agent()
        OpenLawLensWindow._publish_reader_authority(self, None)
        if outline := getattr(self, '_reader_outline', None):
            outline.clear()
        if getattr(self, '_case_search_origin', None):
            self._clear_brief_search_session()
        if hasattr(self, '_reader_processes'):
            self._shutdown_reader()
        else:
            self._case_load_generation = getattr(self, '_case_load_generation', 0) + 1
        self._stop_agent_answer_polling()
        self._capture_current_reader_position()
        if history := getattr(self, '_history', None):
            history.reset()
            self._brief_search_generation += 1
        if self._agent_answer_layout_idle_id is not None:
            GLib.source_remove(self._agent_answer_layout_idle_id)
            self._agent_answer_layout_idle_id = None
        return False

    def _on_window_active_changed(self, _window: Gtk.Window, _param: Any) -> None:
        if not self.is_active():
            return
        self._refresh_current_case_context()

    def _refresh_current_case_context(self) -> CurrentCaseSocf | None:
        try:
            resolved = current_case_socf()
        except CurrentCaseError as exc:
            try:
                case_name = read_current_case()
            except CurrentCaseError:
                case_name = ""
            self._current_case_name = case_name
            self._current_case_socf_path = None
            self._current_case_error = str(exc)
            sync_documents = getattr(self, "_sync_current_case_document_rows", None)
            if sync_documents is not None:
                sync_documents(case_name)
            if self._current_case_context_title is not None:
                self._current_case_context_title.set_text(case_name or "Current Case")
            if self._current_case_context_subtitle is not None:
                self._current_case_context_subtitle.set_text(
                    "Optional integration not configured" if standalone() and not case_name else "SOCF unavailable"
                )
                self._current_case_context_subtitle.set_tooltip_text(str(exc))
            return None

        previous = getattr(self, '_current_case_socf_path', None)
        if previous and previous != resolved.path and hasattr(self, 'reader_header_box'):
            OpenLawLensWindow._prune_reader(self, lambda key: key[0] == 'socf' or (
                key[0] == 'current_case_document' and self._current_case_name != resolved.case_name))
        self._current_case_name = resolved.case_name
        self._current_case_socf_path = resolved.path
        self._current_case_error = ""
        sync_documents = getattr(self, "_sync_current_case_document_rows", None)
        if sync_documents is not None:
            sync_documents(resolved.case_name, resolved.case_dir)
        if self._current_case_context_title is not None:
            self._current_case_context_title.set_text(resolved.case_name)
        if self._current_case_context_subtitle is not None:
            self._current_case_context_subtitle.set_text("Statement of Case and Facts")
            self._current_case_context_subtitle.set_tooltip_text(str(resolved.path))
        return resolved

    def _on_current_case_context_activated(
        self,
        _list_box: Gtk.ListBox,
        row: Gtk.ListBoxRow | None,
    ) -> None:
        if row is None or getattr(self, '_suppress_sidebar_selection_lookup', False):
            return
        self.case_list.unselect_all()
        document_list = getattr(self, "_current_case_document_list", None)
        if document_list is not None:
            document_list.unselect_all()
        self._open_current_case_socf()

    def _on_current_case_document_activated(
        self,
        _list_box: Gtk.ListBox,
        row: Gtk.ListBoxRow | None,
    ) -> None:
        if row is None or getattr(self, '_suppress_sidebar_selection_lookup', False):
            return
        document = getattr(row, "_open_law_lens_current_case_document", None)
        if not isinstance(document, CurrentCaseDocument):
            return
        self.case_list.unselect_all()
        context_list = getattr(self, "_current_case_context_list", None)
        if context_list is not None:
            context_list.unselect_all()
        self._open_current_case_document(document)

    def _on_refresh_current_case_clicked(self, _button: Gtk.Button) -> None:
        self.case_list.unselect_all()
        document_list = getattr(self, "_current_case_document_list", None)
        if document_list is not None:
            document_list.unselect_all()
        if (
            self._current_case_context_list is not None
            and self._current_case_context_row is not None
        ):
            self._current_case_context_list.select_row(self._current_case_context_row)
        self._open_current_case_socf()

    def _open_current_case_socf(self) -> None:
        resolved = self._refresh_current_case_context()
        if resolved is None:
            self._set_status(self._current_case_error or "Current-case SOCF is unavailable.")
            return
        OpenLawLensWindow._begin_reader_change(self)
        self._set_reader_position_key("socf", resolved.case_name)
        self._case_load_generation += 1
        generation = self._case_load_generation
        self._selected_cluster = None
        self._selected_statute = None
        self._selected_rule = None
        self._selected_agent_answer = None
        self._selected_prior_brief = None
        self._reader_has_official_pagination = False
        self._reader_pagination_mode = READER_PAGINATION_NONE
        self._reader_slip_source_url = ""
        self._reader_slip_case_number = ""
        self._reader_page_markers = []
        self._clear_reader_citation_links()
        masthead = current_case_reader_masthead(
            resolved.case_name,
            "Statement of Case and Facts",
        )
        self._set_reader_header(masthead.title, None, None, masthead.metadata)
        self._reader_text = ""
        self.reader_buffer.set_text("")
        self._set_reader_busy(True, "Loading current-case SOCF...")
        self._set_status("Loading current-case SOCF...")
        self._update_thread(
            target=self._current_case_socf_worker,
            args=(resolved, generation),
            daemon=True,
        ).start()

    def _open_current_case_document(self, document: CurrentCaseDocument) -> None:
        OpenLawLensWindow._begin_reader_change(self)
        case_name = self._current_case_name or "Current Case"
        position_id = f"{case_name}:{document.relative_path.as_posix()}"
        self._set_reader_position_key("current_case_document", position_id)
        self._case_load_generation += 1
        generation = self._case_load_generation
        self._selected_cluster = None
        self._selected_statute = None
        self._selected_rule = None
        self._selected_agent_answer = None
        self._selected_prior_brief = None
        self._reader_has_official_pagination = False
        self._reader_pagination_mode = READER_PAGINATION_NONE
        self._reader_slip_source_url = ""
        self._reader_slip_case_number = ""
        self._reader_page_markers = []
        self._clear_reader_citation_links()
        masthead = current_case_reader_masthead(case_name, document.title)
        self._set_reader_header(masthead.title, None, None, masthead.metadata)
        self._reader_text = ""
        self.reader_buffer.set_text("")
        self._set_reader_busy(True, f"Loading {document.title}...")
        self._set_status(f"Loading {document.title}...")
        self._update_thread(
            target=self._current_case_document_worker,
            args=(document, generation),
            daemon=True,
        ).start()

    def _current_case_document_worker(
        self,
        document: CurrentCaseDocument,
        generation: int,
    ) -> None:
        try:
            text = document.path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            GLib.idle_add(
                self._apply_current_case_document_error,
                document,
                str(exc),
                generation,
            )
            return
        GLib.idle_add(
            self._finish_current_case_document_load,
            document,
            text,
            generation,
        )

    def _finish_current_case_document_load(
        self,
        document: CurrentCaseDocument,
        text: str,
        generation: int,
    ) -> bool:
        if generation != self._case_load_generation:
            return False
        self._set_reader_text(text, kind='report', apply_markdown=True)
        if hasattr(self, '_history'):
            name = self._current_case_name or 'Current Case'
            self._commit_reader(('current_case_document', f'{name}:{document.relative_path.as_posix()}'),
                                CurrentDocument(name, document.title, text))
        self._set_status(f"Loaded {document.title}.")
        return False

    def _apply_current_case_document_error(
        self,
        document: CurrentCaseDocument,
        message: str,
        generation: int,
    ) -> bool:
        if generation != self._case_load_generation:
            return False
        self._set_reader_busy(False)
        self._reader_text = ""
        OpenLawLensWindow._new_reader_request(self)
        self.reader_buffer.set_text(message)
        self._set_status(f"Unable to load {document.title}: {message}")
        return False

    def _current_case_socf_worker(self, resolved: CurrentCaseSocf, generation: int) -> None:
        try:
            document = extract_fact_pattern_document(resolved.path)
        except (FactPatternError, OSError) as exc:
            GLib.idle_add(self._apply_current_case_socf_error, str(exc), generation)
            return
        GLib.idle_add(
            self._finish_current_case_socf_load,
            resolved,
            document,
            generation,
        )

    def _finish_current_case_socf_load(
        self,
        resolved: CurrentCaseSocf,
        document: FactPatternDocument,
        generation: int,
    ) -> bool:
        if generation != self._case_load_generation:
            return False
        document = _normalize_current_case_document(document)
        OpenLawLensWindow._display_socf_text(self, document)
        if hasattr(self, '_history'):
            self._commit_reader(('socf', resolved.case_name), CurrentDocument(
                resolved.case_name, 'Statement of Case and Facts', document))
        self._set_status(f"Loaded the current-case SOCF for {resolved.case_name}.")
        return False

    def _display_socf_text(self, document: FactPatternDocument) -> None:
        self._set_reader_text(
            document.text,
            kind='socf', heading_levels=tuple(h.level for h in document.headings),
            style_spans=_current_case_style_spans(document),
        )

    def _apply_current_case_socf_error(self, message: str, generation: int) -> bool:
        if generation != self._case_load_generation:
            return False
        self._set_reader_busy(False)
        self._reader_text = ""
        OpenLawLensWindow._new_reader_request(self)
        if self._pending_quote_target is not None and self._pending_quote_target.authority_type == "socf":
            self._pending_quote_target = None
        self.reader_buffer.set_text(message)
        self._set_status(f"Unable to load current-case SOCF: {message}")
        return False

    def _reset_reader(self) -> None:
        self._history.reset()
        self._clear_brief_search_session()
        self._pending_auto_scholar_cluster_id = self._pending_auto_scholar_query = ''
        self._clear_display()

    def _clear_display(self) -> None:
        OpenLawLensWindow._new_reader_request(self)
        self._case_load_generation += 1
        self._pending_quote_target = self._reader_authority_jump = None
        self._selected_cluster = self._selected_statute = self._selected_rule = None
        self._selected_agent_answer = self._selected_prior_brief = None
        self._clear_reader_position_key()
        self._clear_reader_citation_links()
        self._reader_text = ''
        self._set_reader_header('')
        self.reader_buffer.set_text('')
        self._set_reader_busy(False)
        self._sync_reader_history()

    def _prune_reader(self, remove: Callable[[Key], bool]) -> None:
        history = getattr(self, '_history', None)
        if history is None:
            return
        active = self._reader_position_key
        visible = history.current if not history.displaced else history.pending
        history.prune(remove)
        if (active and remove(active)) or (visible and remove(visible.key)):
            self._clear_brief_search_session()
            self._clear_display()
        elif self._case_search_origin and remove(('case', cluster_id_from_cluster(self._case_search_origin))):
            self._clear_brief_search_session()
            self._last_case_payload = None
        self._sync_reader_history()

    def _sync_reader_history(self) -> None:
        for step, name, _, _icon in READER_DIRECTIONS:
            self.lookup_action('reader_' + name.lower()).set_enabled(self._history.target(step) is not None)
        self.reader_header_box.set_visible(bool(self.reader_header_label.get_text() or self._history.visits))

    def _new_reader_request(self) -> None:
        self._reader_request = object()
        self._case_render = self._shared_render_generation = None
        self._find_buffer = None
        if getattr(self, '_reader_find_bar', None) is not None:
            self._close_reader_find(clear_entry=True)

    def _begin_reader_change(self) -> None:
        # Traversal and guarded result dispatch already own the request.
        if getattr(self, '_dispatching_history', False):
            return
        continuing = getattr(self, '_continuing_request', None)
        if continuing is not None and continuing is self._reader_request:
            if getattr(self, '_find_buffer', None) is not None:
                self._invalidate_find_buffer()
            return
        OpenLawLensWindow._new_reader_request(self)
        if capture := getattr(self, '_capture_current_reader_position', None):
            capture()
        if history := getattr(self, '_history', None):
            history.begin()
            if not self._rendering_brief_search_hit:
                self._brief_search_generation += 1
            self._reader_authority_jump = None
            self._saved_authority_jump_request = None
            self._sync_reader_history()

    def _commit_reader(self, key: Key, display: ReaderDisplay, token: int | None = None,
                       *, restore: bool = True) -> None:
        history = self._history
        replay = history.pending
        if not self._reader_text.strip() or not history.commit(
                key, display, history.token if token is None else token):
            return
        self._sync_reader_history()
        self._select_reader_row(key, display)
        if replay is not None and restore:
            self._restoring_visit = history.token, self._reader_navigation
            GLib.idle_add(self._restore_visit, self._case_load_generation, history.token,
                          self._reader_navigation, replay.position, 0)

    def _select_reader_row(self, key: Key, display: ReaderDisplay) -> None:
        previous = self._suppress_sidebar_selection_lookup
        self._suppress_sidebar_selection_lookup = True
        try:
            self.case_list.unselect_all()
            for listing in (self._current_case_context_list, self._current_case_document_list):
                if listing is not None:
                    listing.unselect_all()
            if isinstance(display, CurrentDocument):
                if display.case_name != self._current_case_name:
                    return
                if key[0] == 'socf' and self._current_case_context_list is not None:
                    self._current_case_context_list.select_row(self._current_case_context_row)
                elif listing := self._current_case_document_list:
                    for row in listing:
                        doc = getattr(row, '_open_law_lens_current_case_document', None)
                        if doc and key[1] == f'{display.case_name}:{doc.relative_path.as_posix()}':
                            listing.select_row(row)
                            break
            elif not (isinstance(display, DocumentReaderPayload)
                      or isinstance(display, Brief) and not display.persistent):
                self.case_list.select_row(self._research_cache_authority_row(*key))
        finally:
            self._suppress_sidebar_selection_lookup = previous

    def _traverse_reader(self, _action: Gio.SimpleAction, _parameter: GLib.Variant | None, step: int) -> None:
        history = self._history
        if history.target(step) is None:
            return
        self._capture_current_reader_position()
        OpenLawLensWindow._new_reader_request(self)
        visit = history.traverse(step)
        assert visit is not None
        self._sync_reader_history()
        self._pending_quote_target = self._reader_authority_jump = None
        self._saved_authority_jump_request = None
        self._pending_auto_scholar_cluster_id = self._pending_auto_scholar_query = ''
        self._clear_brief_search_session()
        self._dispatching_history = True
        try:
            self._replay_reader(visit.key, visit.display)
        finally:
            self._dispatching_history = False
            self._replay_serial = self._reader_navigation

    def _replay_reader(self, key: Key, display: ReaderDisplay) -> None:
        if isinstance(display, CaseReaderPayload):
            generation = self._begin_case_load(display.cluster)
            self._start_reader_payload_render(replace(
                display, generation=generation, cache_generation=-1, history_token=self._history.token))
        elif isinstance(display, Enactment):
            opener = self._open_statute_in_reader if key[0] == 'statute' else self._open_rule_in_reader
            opener(display.data)
        elif isinstance(display, SavedAnswer):
            self._display_agent_answer(key[1], display.answer, display.entry)
        elif isinstance(display, Brief):
            self._display_prior_brief(display.brief, persist_position=display.persistent)
        elif isinstance(display, DocumentReaderPayload):
            self._display_snapshot(display)
        else:
            self._selected_cluster = self._selected_statute = self._selected_rule = None
            self._selected_agent_answer = self._selected_prior_brief = None
            self._reader_has_official_pagination = False
            self._reader_pagination_mode = READER_PAGINATION_NONE
            self._set_reader_position_key(*key)
            self._set_reader_header(display.case_name, subtitle=display.title)
            if isinstance(display.content, str):
                self._set_reader_text(display.content, kind='report', apply_markdown=True)
            else:
                self._display_socf_text(display.content)
            self._commit_reader(key, display)
            self._set_status(f'Loaded {display.title}.')

    def _restore_visit(self, generation: int, token: int, serial: int, anchor: Position, attempt: int) -> bool:
        if (generation != self._case_load_generation or token != self._history.token
                or serial != self._reader_navigation):
            return False
        view = self.reader_view
        adj = view.get_vadjustment()
        offset = max(0, min(anchor.offset, self.reader_buffer.get_char_count()))
        line = view.get_iter_location(self.reader_buffer.get_iter_at_offset(offset))
        desired = adj.get_value() + line.y - view.get_visible_rect().y - anchor.displacement
        adj.set_value(max(adj.get_lower(), min(desired, adj.get_upper() - adj.get_page_size())))
        if attempt + 1 < READER_SCROLL_MAX_ATTEMPTS:
            GLib.timeout_add(READER_SCROLL_RETRY_MS, self._restore_visit,
                             generation, token, serial, anchor, attempt + 1)
        else:
            self._restoring_visit = None
        return False

    def _capture_current_reader_position(self) -> None:
        key = self._reader_position_key
        history = getattr(self, '_history', None)
        # During rapid traversal the buffer may still contain only a partial
        # render, or have its adjustment at zero awaiting layout.
        if history and (history.displaced or self._restoring_visit == (
                history.token, getattr(self, '_reader_navigation', 0))):
            return
        if not self._reader_text:
            return
        view = getattr(self, "reader_view", None)
        if view is None:
            return
        visible = view.get_visible_rect()
        iter_result = view.get_iter_at_position(int(visible.x), int(visible.y))
        if not isinstance(iter_result, tuple) or len(iter_result) < 2:
            return
        # GTK returns False when the point is in the TextView margin, but the
        # accompanying iterator still identifies the nearest text position.
        iter_ = iter_result[1]
        if iter_ is None:
            return
        if history:
            history.capture(Position(iter_.get_offset(), view.get_iter_location(iter_).y - visible.y))
        if key is not None:
            self.client.cache.set_reader_position(key[0], key[1], iter_.get_offset())

    def _set_reader_position_key(self, item_type: str, authority_id: str) -> None:
        clean_id = str(authority_id or "").strip()
        self._reader_position_key = (item_type, clean_id) if clean_id else None
        update_button = getattr(self, "_update_reader_highlight_button", None)
        if update_button is not None:
            update_button()

    def _clear_reader_position_key(self) -> None:
        self._reader_position_key = None
        update_button = getattr(self, "_update_reader_highlight_button", None)
        if update_button is not None:
            update_button()

    def _schedule_reader_position_restore(self) -> None:
        key = self._reader_position_key
        history = getattr(self, '_history', None)
        if key is None or self._pending_quote_target is not None or (history and history.pending):
            return
        offset = self.client.cache.reader_position(key[0], key[1])
        if offset is None:
            return
        generation = self._case_load_generation
        GLib.idle_add(self._restore_reader_position, key, generation, offset,
                      getattr(self, '_reader_navigation', 0))

    def _restore_reader_position(
        self,
        key: tuple[str, str],
        generation: int,
        offset: int,
        serial: int = 0,
    ) -> bool:
        if (
            serial != getattr(self, '_reader_navigation', 0)
            or generation != self._case_load_generation
            or key != self._reader_position_key
            or self._pending_quote_target is not None
            or generation == getattr(self, '_authority_quote_position_generation', None)
            or not self._reader_text
        ):
            return False
        clean_offset = max(0, min(offset, self.reader_buffer.get_char_count()))
        iter_ = self.reader_buffer.get_iter_at_offset(clean_offset)
        self.reader_view.scroll_to_iter(iter_, 0.0, True, 0.0, 0.0)
        return False

    def _set_reader_text(
        self,
        text: str,
        page_markers: list[PageMarker] | None = None,
        style_spans: list[DisplayStyleSpan] | None = None,
        *,
        apply_markdown: bool = False,
        rendered_snapshot: bool = False,
        kind: str = '',
        heading_levels: tuple[int, ...] = (),
        citation_context: CitationContext | None = None,
        excluded_case_citations: tuple[str, ...] = (),
    ) -> bool:
        self._case_load_generation = getattr(self, '_case_load_generation', 0) + 1
        OpenLawLensWindow._publish_reader_authority(self, None)
        outline = getattr(self, '_reader_outline', None)
        if outline:
            outline.clear()
        context = replace(citation_context or CitationContext(california=True),
                          declaration_source=text)
        if (
            getattr(self, "_brief_search_groups", [])
            and not getattr(self, "_rendering_brief_search_hit", False)
        ):
            self._clear_brief_search_session()
        if page_markers or style_spans:
            display = normalize_display_quote_stacks(
                DisplayText(
                    text=text,
                    source_field="",
                    page_markers=list(page_markers or []),
                    style_spans=list(style_spans or []),
                )
            )
            text = display.text
            page_markers = display.page_markers
            style_spans = display.style_spans
        elif not rendered_snapshot:
            text = normalize_malformed_quote_stacks(text)
        markdown_spans: list[tuple[int, int, str]] = []
        if apply_markdown:
            text, markdown_spans, _offset_map = self._render_markdown_text(text)
        if not rendered_snapshot:
            text = smart_quote_display_text(text)
        self._set_reader_busy(False)
        if hasattr(self, '_invalidate_find_buffer'):
            self._invalidate_find_buffer()
        self._reader_text = text
        self._reader_page_markers = list(page_markers or [])
        if not page_markers:
            self._reader_pagination_mode = READER_PAGINATION_NONE
            self._reader_slip_source_url = ""
            self._reader_slip_case_number = ""
        self._clear_reader_citation_links()
        self.reader_buffer.set_text(text)
        self._update_reader_clipboard_button()
        if page_markers:
            for marker in page_markers:
                self._apply_reader_page_marker(marker, text)
        for span in style_spans or []:
            self._apply_reader_style_span(span, len(text))
        self._apply_reader_markdown_spans(markdown_spans)
        self._apply_reader_prior_brief_links(text, markdown_spans)
        install_tables(getattr(self, 'reader_view', None), markdown_spans)
        if outline and kind and text.strip():
            headings = tuple((span.start_offset, span.end_offset, level)
                             for span, level in zip(style_spans or (), heading_levels))
            if apply_markdown:
                headings = tuple((a, b, int(tag[-1])) for a, b, tag in markdown_spans
                                 if tag in ('heading1', 'heading2', 'heading3', 'heading4'))
            outline.publish(OutlineSource(
                self._reader_text, kind,
                titles=(self.reader_header_label.get_text(), self.reader_header_metadata_label.get_text()),
                headings=headings,
                tables=tuple((t.start, t.end) for t in table_layouts(markdown_spans)),
                pages=tuple((m.start_offset, m.end_offset, m.page_label, m.marker_text)
                            for m in self._reader_page_markers),
            ))
        generation = self._case_load_generation
        occupied = tuple((a, b) for a, b, kind in markdown_spans
                         if kind.startswith('prior_brief:'))
        occupied += tuple(match.span(1) for match in PRIOR_BRIEF_MARKDOWN_LINK_RE.finditer(text))

        if hasattr(self, '_reader_text_ready') and text.strip():
            self._reader_text_ready()
        job = Annotation(text, context, excluded_case_citations, occupied=occupied,
                         writer_notes=kind in {'socf', 'brief'})
        request = getattr(self, '_reader_request', None)
        replay = rendered_snapshot or getattr(self, '_dispatching_history', False)
        processes = None if replay else getattr(self, '_reader_processes', None)
        self._shared_render_generation = generation

        def current():
            return generation == self._case_load_generation and request is getattr(self, '_reader_request', None)

        def failed() -> bool:
            if current():
                self._shared_render_generation = None
                self._show_toast('Some reader formatting is unavailable.')
            return False

        def prepare_links() -> None:
            try:
                if not current():
                    return
                result = processes.run(job, current) if processes else job.run()
                if not processes:
                    result.validate(len(text))
            except CancelledError:
                return
            except Exception:
                GLib.idle_add(failed)
                return
            if current():
                GLib.idle_add(self._apply_shared_reader_link_chunk, generation, text, result.links, 0,
                              result.italics, request)
        self._update_thread(target=prepare_links, daemon=True).start()
        apply_highlights = getattr(self, "_apply_saved_reader_highlights", None)
        if apply_highlights is not None:
            apply_highlights()
        if self._pending_quote_target is not None:
            target = self._pending_quote_target
            self._pending_quote_target = None
            self._highlight_reader_quote_target(target)
        else:
            schedule_restore = getattr(self, "_schedule_reader_position_restore", None)
            if schedule_restore is not None:
                schedule_restore()
        update_paginated = getattr(self, "_update_find_paginated_copy_button", None)
        if update_paginated is not None:
            update_paginated()
        # Only successful document loads supply a recognized kind. Capture exactly
        # the text the reader shows, after Markdown and typography conversions.
        if source := reader_document(kind, text):
            OpenLawLensWindow._publish_reader_authority(self, DocumentReaderPayload(source))
        return False

    def _apply_shared_reader_link_chunk(
        self,
        generation: int,
        text: str,
        links: tuple[CitedCaseLink | StatuteLink | RuleLink | FootnoteLink, ...],
        index: int,
        italics: tuple[CitationStyleSpan, ...] = (),
        request: object | None = None,
    ) -> bool:
        if (generation != self._case_load_generation or text is not self._reader_text
                or request is not getattr(self, '_reader_request', None)):
            return False
        self._shared_link_generation = generation
        if index < len(italics) and getattr(self, '_reader_citation_italic_tag', None) is not None:
            end = tag_batch(italics, index, self._apply_reader_italic)
            GLib.idle_add(self._apply_shared_reader_link_chunk, generation, text, links, end, italics, request)
            return False
        end = tag_batch(links, max(0, index - len(italics)), self._apply_reader_authority_link)
        if end < len(links):
            GLib.idle_add(self._apply_shared_reader_link_chunk, generation, text, links, end + len(italics),
                          italics, request)
        else:
            self._shared_render_generation = None
        return False

    def _apply_reader_authority_link(
        self, index: int, link: CitedCaseLink | StatuteLink | RuleLink | FootnoteLink,
    ) -> None:
        if isinstance(link, StatuteLink):
            self._apply_reader_statute_link(index, link)
        elif isinstance(link, RuleLink):
            self._apply_reader_rule_link(index, link)
        else:
            self._apply_reader_citation_link(index, link)

    def _apply_reader_page_marker(self, marker: PageMarker, text: str) -> None:
        start = max(0, min(marker.start_offset, len(text)))
        end = max(start, min(marker.end_offset, len(text)))
        if start == end:
            return
        self.reader_buffer.apply_tag(
            self.page_marker_tag,
            self.reader_buffer.get_iter_at_offset(start),
            self.reader_buffer.get_iter_at_offset(end),
        )

        marker_text = text[start:end]
        canonical_match = re.fullmatch(r"\[\*(\d{1,5})\]", marker_text)
        star_tag = getattr(self, "_reader_page_marker_star_tag", None)
        if (
            star_tag is None
            or canonical_match is None
            or marker_text != marker.marker_text
            or canonical_match.group(1) != marker.page_label.strip()
        ):
            return
        self.reader_buffer.apply_tag(
            star_tag,
            self.reader_buffer.get_iter_at_offset(start + 1),
            self.reader_buffer.get_iter_at_offset(start + 2),
        )

    def _apply_reader_style_span(
        self,
        span: DisplayStyleSpan,
        text_length: int,
    ) -> None:
        if span.kind == "heading":
            heading_tag = getattr(self, "_reader_heading_tag", None)
        elif span.kind == "brief-subheading":
            heading_tag = getattr(self, "_reader_brief_subheading_tag", None)
        else:
            heading_tag = getattr(self, '_authority_tags', {}).get(span.kind)
        if heading_tag is None:
            return
        start = max(0, min(span.start_offset, text_length))
        end = max(start, min(span.end_offset, text_length))
        if start == end:
            return
        self.reader_buffer.apply_tag(
            heading_tag,
            self.reader_buffer.get_iter_at_offset(start),
            self.reader_buffer.get_iter_at_offset(end),
        )

    def _case_load_is_current(self, generation: int, cluster_id: str) -> bool:
        if generation != self._case_load_generation:
            return False
        selected_cluster_id = cluster_id_from_cluster(self._selected_cluster or {})
        return not cluster_id or cluster_id == selected_cluster_id

    def _stage_case(self, cluster: dict[str, Any], displays: list[DisplayText], **options) -> None:
        """Called inside the update-tracked retrieval/preparation thread."""
        generation = options['generation']
        request = self._reader_request

        def current():
            return request is self._reader_request and generation == self._case_load_generation

        if not current():
            return
        try:
            core = build_case_reader_core(cluster, displays, **options)
        except Exception:
            if current():
                GLib.idle_add(self._apply_case_error, cluster_id_from_cluster(cluster),
                              'Unable to prepare opinion text.', generation)
            return
        if not current():
            return
        render = _CaseRender(core, request)
        # Register the render before its result callback, even on an immediate reply.
        GLib.idle_add(self._start_reader_payload_render, core, render, priority=GLib.PRIORITY_HIGH_IDLE)
        try:
            annotations = self._reader_processes.run(case_annotation(core), current)
        except CancelledError:
            return
        except Exception:
            annotations = None
        if current():
            GLib.idle_add(self._annotations_received, render, annotations)

    def _render_current(self, payload: CaseReaderPayload) -> bool:
        if not self._case_load_is_current(payload.generation, payload.cluster_id):
            return False
        if payload.history_token is not None and payload.history_token != self._history.token:
            return False
        render = self._case_render
        return (render is not None and render.request is self._reader_request
                and (payload is render.core or payload is render.final))

    def _annotations_received(self, render: _CaseRender, result: Decorations | None) -> bool:
        if self._case_render is not render or not self._render_current(render.core) or render.final is not None:
            return False
        render.warning = result is None
        if result is None:
            result = Decorations(tuple(link for idx in render.core.footnotes for link in idx.links), ())
        render.final = assemble_case(render.core, result)
        self._join_case_render(render)
        return False

    def _join_case_render(self, render: _CaseRender) -> None:
        if render.styled and render.final is not None and not render.applying:
            render.applying = True
            GLib.idle_add(self._apply_reader_payload_italic_chunk, render.final, 0)

    def _start_reader_payload_render(self, payload: CaseReaderPayload, render: _CaseRender | None = None) -> bool:
        if not self._case_load_is_current(payload.generation, payload.cluster_id):
            return False
        if payload.history_token is not None and payload.history_token != self._history.token:
            return False
        request = getattr(self, '_reader_request', None)
        if render is not None and render.request is not request:
            return False
        self._case_render = render or _CaseRender(payload, request, final=payload)
        OpenLawLensWindow._publish_reader_authority(self, None)
        if outline := getattr(self, '_reader_outline', None):
            outline.clear()
        if payload.cache_generation == self._research_cache_generation and payload.opinion_ids:
            self.client.cache.update_case_opinions(
                payload.cluster,
                list(payload.opinion_ids),
                mark_dirty=False,
            )
        if hasattr(self, '_invalidate_find_buffer'):
            self._invalidate_find_buffer()
        self._reader_text = ""
        self._reader_page_markers = list(payload.page_markers)
        self._reader_has_official_pagination = False
        self._reader_pagination_mode = payload.pagination_mode
        self._reader_slip_source_url = payload.slip_source_url
        self._reader_slip_case_number = payload.slip_case_number
        if payload.pagination_mode == READER_PAGINATION_SLIP:
            formatted = format_published_slip_opinion_citation(
                payload.cluster,
                case_number=payload.slip_case_number,
            )
            if formatted is not None:
                masthead = case_reader_masthead(payload.cluster, formatted)
                self._set_reader_header(
                    masthead.title,
                    formatted,
                    payload.cluster,
                    masthead.metadata,
                )
        self._reader_source_url = payload.source_url
        set_source_provider = getattr(self, "_set_reader_source_provider", None)
        if set_source_provider is not None:
            set_source_provider(payload.source_provider)
        self._clear_reader_citation_links()
        self.reader_buffer.set_text("")
        self._update_reader_clipboard_button()
        self._render_navigation = getattr(self, '_reader_navigation', 0)
        if payload.history_token is not None:
            self._replay_serial = self._render_navigation
        GLib.idle_add(self._insert_reader_payload_text_chunk, payload, 0)
        return False

    def _insert_reader_payload_text_chunk(self, payload: CaseReaderPayload, offset: int) -> bool:
        if not self._render_current(payload):
            return False
        end = min(offset + READER_RENDER_TEXT_CHUNK_SIZE, len(payload.text))
        if end > offset:
            self.reader_buffer.insert(
                self.reader_buffer.get_end_iter(),
                payload.text[offset:end],
            )
        if end < len(payload.text):
            GLib.idle_add(self._insert_reader_payload_text_chunk, payload, end)
            return False
        if self.reader_buffer.get_char_count() != len(payload.text):
            return self._apply_case_error(payload.cluster_id, 'Unable to display opinion text.', payload.generation)
        self._reader_text = payload.text
        self._set_reader_busy(False)
        if payload.opinion_ranges:
            self._reader_text_ready()
        GLib.idle_add(self._apply_reader_payload_page_marker_chunk, payload, 0)
        return False

    def _apply_reader_payload_page_marker_chunk(self, payload: CaseReaderPayload, index: int) -> bool:
        if not self._render_current(payload):
            return False
        end_index = tag_batch(payload.page_markers, index,
                              lambda _, marker: self._apply_reader_page_marker(marker, payload.text), limit=125)
        if end_index < len(payload.page_markers):
            GLib.idle_add(self._apply_reader_payload_page_marker_chunk, payload, end_index)
            return False
        GLib.idle_add(self._apply_reader_payload_style_chunk, payload, 0)
        return False

    def _apply_reader_payload_style_chunk(
        self,
        payload: CaseReaderPayload,
        index: int,
    ) -> bool:
        if not self._render_current(payload):
            return False
        end_index = tag_batch(payload.style_spans, index,
                              lambda _, span: self._apply_reader_style_span(span, len(payload.text)))
        if end_index < len(payload.style_spans):
            GLib.idle_add(self._apply_reader_payload_style_chunk, payload, end_index)
            return False
        self._case_render.styled = True
        self._join_case_render(self._case_render)
        return False

    def _apply_reader_payload_italic_chunk(self, payload: CaseReaderPayload, index: int) -> bool:
        if not self._render_current(payload):
            return False
        if self._reader_citation_italic_tag is None:
            GLib.idle_add(self._apply_reader_payload_link_chunk, payload, 0)
            return False
        end_index = tag_batch(payload.italic_spans, index, self._apply_reader_italic)
        if end_index < len(payload.italic_spans):
            GLib.idle_add(self._apply_reader_payload_italic_chunk, payload, end_index)
            return False
        GLib.idle_add(self._apply_reader_payload_link_chunk, payload, 0)
        return False

    def _apply_reader_payload_link_chunk(self, payload: CaseReaderPayload, index: int) -> bool:
        if not self._render_current(payload):
            return False
        end_index = tag_batch(payload.cited_links, index, self._apply_reader_authority_link)
        if end_index < len(payload.cited_links):
            GLib.idle_add(self._apply_reader_payload_link_chunk, payload, end_index)
            return False
        GLib.idle_add(self._finish_reader_payload_render, payload)
        return False

    def _finish_reader_payload_render(self, payload: CaseReaderPayload) -> bool:
        render = self._case_render
        if not render or render.final is not payload or not self._render_current(payload):
            return False
        self._case_render = None
        restore = self._render_navigation == self._reader_navigation
        if payload.history_token is not None:
            restore = self._replay_serial == self._reader_navigation
        if (outline := getattr(self, '_reader_outline', None)) and payload.opinion_ranges:
            outline.publish(OutlineSource(
                self._reader_text, 'case', opinions=payload.opinion_ranges,
                headings=payload.headings,
                pages=tuple((m.start_offset, m.end_offset, m.page_label, m.marker_text)
                            for m in payload.page_markers),
            ))
        apply_highlights = getattr(self, "_apply_saved_reader_highlights", None)
        if apply_highlights is not None:
            apply_highlights()
        if self._pending_quote_target is not None:
            target = self._pending_quote_target
            self._pending_quote_target = None
            self._highlight_reader_quote_target(target)
        else:
            schedule_restore = getattr(self, "_schedule_reader_position_restore", None)
            if restore and schedule_restore is not None:
                schedule_restore()
        if hasattr(self, '_history') and payload.text != 'No opinion text found.':
            identity = payload.cluster_id or payload.slip_case_number or sha256(payload.text.encode()).hexdigest()
            retained = payload
            if 'source_html' in payload.cluster:
                retained = replace(payload, cluster={k: v for k, v in payload.cluster.items() if k != 'source_html'})
            self._commit_reader(('case', identity), retained, payload.history_token, restore=restore)
        if payload.history_token is not None:
            payload = replace(payload, history_token=None)
        self._last_case_payload = payload
        self._set_reader_busy(False)
        OpenLawLensWindow._publish_reader_authority(self, payload)
        self._finish_case_quality_status(
            payload.cluster_id,
            payload.quality_eligible,
            payload.quality_reason,
            payload.opinion_source,
            payload.pagination_mode,
            payload.cache_generation,
            cluster=payload.cluster,
        )
        if render.warning and payload.generation == self._case_load_generation:
            self._show_toast('Some reader formatting is unavailable.')
        jump = getattr(self, '_reader_authority_jump', None)
        if jump is not None and jump[0] == payload.generation:
            self._reader_authority_jump = None
            self._show_authority_quote(jump[1], jump[2])
        return False

    def _set_reader_header(
        self,
        text: str,
        citation: FormattedCitation | None = None,
        cluster: dict[str, Any] | None = None,
        subtitle: str = "",
    ) -> None:
        OpenLawLensWindow._publish_reader_authority(self, None)
        if outline := getattr(self, '_reader_outline', None):
            outline.clear()
        masthead = reader_masthead(text, subtitle)
        header = masthead.title
        if getattr(self, '_case_search_origin', None) and not self._rendering_brief_search_hit:
            self._clear_brief_search_session()
        if hasattr(self, 'case_briefs_button'):
            self.case_briefs_button.set_visible(bool(cluster))
        if not getattr(self, '_rendering_brief_search_hit', False):
            self._last_case_payload = None
        self._reader_header_citation = citation
        self._reader_display_cluster = cluster
        self._reader_source_url = ''
        source_label = getattr(self, "reader_source_label", None)
        if source_label is not None:
            source_label.set_text("")
            source_label.set_tooltip_text(None)
            source_label.set_ellipsize(Pango.EllipsizeMode.NONE)
            source_label.set_max_width_chars(-1)
        self.reader_header_label.set_text(header)
        metadata_label = getattr(self, "reader_header_metadata_label", None)
        if metadata_label is not None:
            metadata_label.set_text(masthead.metadata)
            metadata_label.set_visible(bool(masthead.metadata))
        if self.reader_clipboard_button is not None:
            has_selected_authority = (
                self._reader_display_cluster is not None
                or self._selected_cluster is not None
                or self._selected_statute is not None
                or self._selected_rule is not None
            )
            self.reader_clipboard_button.set_visible(
                bool(header and (citation is not None or has_selected_authority))
            )
            self._update_reader_clipboard_button()
        if self.reader_subsequent_treatment_button is not None:
            self.reader_subsequent_treatment_button.set_visible(
                bool(header and self._reader_display_cluster is not None)
            )
            self.reader_subsequent_treatment_button.set_sensitive(
                self._reader_display_cluster is not None
            )
        if hasattr(self, "reader_save_prior_brief_button"):
            is_prior_brief = self._selected_prior_brief is not None
            source_exists = bool(
                self._selected_prior_brief is not None
                and Path(self._selected_prior_brief.source_path).is_file()
            )
            self.reader_save_prior_brief_button.set_visible(bool(header and is_prior_brief))
            self.reader_save_prior_brief_button.set_sensitive(source_exists)
        update_prior_brief_cache = getattr(self, "_update_prior_brief_cache_button", None)
        if update_prior_brief_cache is not None:
            update_prior_brief_cache(bool(header))
        update_paginated = getattr(self, "_update_find_paginated_copy_button", None)
        if update_paginated is not None:
            update_paginated()
        history = getattr(self, '_history', None)
        self.reader_header_box.set_visible(bool(header or (history and history.visits)))

    def _layout_reader_header(self, grid: Gtk.Grid, _clock: Gdk.FrameClock) -> bool:
        # Measure the controls themselves, independent of the current size group.
        left, right = self.reader_header_leading_spacer, self.reader_header_trailing_spacer
        side = max(widget.measure(Gtk.Orientation.HORIZONTAL, -1).natural
                   for widget in (self.reader_navigation_row, self.reader_source_label,
                                  self.reader_header_action_box) if widget.get_visible())
        font = self.reader_header_label.get_pango_context().get_font_description()
        em = font.get_size() / Pango.SCALE
        if not font.get_size_is_absolute():
            em *= 96 / 72
        compact = grid.get_width() - 2 * (side + grid.get_column_spacing()) < 8 * em
        if compact != self._compact_header:
            self._compact_header = compact
            layout = grid.get_layout_manager()
            center = layout.get_layout_child(self.reader_header_center_box)
            center.set_column(0 if compact else 1)
            center.set_column_span(3 if compact else 1)
            for widget in (left, right):
                layout.get_layout_child(widget).set_row(int(compact))
            self.reader_source_label.set_single_line_mode(not compact)
            self.reader_source_label.set_wrap(compact)
            self.reader_source_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            right.set_hexpand(compact)
            self.reader_header_size_group.set_mode(
                Gtk.SizeGroupMode.NONE if compact else Gtk.SizeGroupMode.HORIZONTAL)
        return True

    def _set_reader_source_provider(self, provider: str) -> None:
        label = source_provider_label(provider, getattr(self, "_reader_source_url", ""))
        text = f"Source: {label}"
        external = normalize_source_provider(provider) == "external_web"
        # Ellipsizing ordinary names reduces their minimum width unnecessarily.
        # Keep the complete external description in both accessible text and tooltip.
        self.reader_source_label.set_ellipsize(
            Pango.EllipsizeMode.END if external else Pango.EllipsizeMode.NONE
        )
        self.reader_source_label.set_max_width_chars(24 if external else -1)
        self.reader_source_label.set_tooltip_text(text if external else None)
        self.reader_source_label.set_text(text if self.reader_header_label.get_text().strip() else "")

    def _case_header_text(self, cluster: dict[str, Any]) -> str:
        formatted_citation = format_official_california_citation(cluster)
        if formatted_citation is not None:
            return formatted_citation.plain_text.strip()
        return cluster_title(cluster)

    def _case_header_citation(self, cluster: dict[str, Any]) -> FormattedCitation | None:
        return format_official_california_citation(cluster)

    def _on_reader_selection_changed(self, *_args: object) -> None:
        self._update_reader_clipboard_button()
        update_highlight = getattr(self, "_update_reader_highlight_button", None)
        if update_highlight is not None:
            update_highlight()

    def _reader_highlight_key(self) -> tuple[str, str] | None:
        key = getattr(self, "_reader_position_key", None)
        if key is None or key[0] not in {"case", "statute", "rule"} or not key[1]:
            return None
        return key

    def _update_reader_highlight_button(self) -> None:
        button = getattr(self, "_reader_highlight_button", None)
        if button is None:
            return
        key = self._reader_highlight_key()
        selection = self._reader_selection_bounds() if key is not None else None
        button.set_sensitive(selection is not None)
        remove = False
        if selection is not None and key is not None:
            start, end, _selected_text = selection
            entries = self.client.cache.reader_highlights(key[0], key[1])
            remove = any(
                span_start <= start and end <= span_end
                for _entry, span_start, span_end in resolved_reader_highlights(
                    self._reader_text,
                    entries,
                )
            )
        button.set_tooltip_text(
            "Remove highlight" if remove else "Highlight selected text"
        )

    def _apply_saved_reader_highlights(
        self,
        entries: list[ReaderHighlight] | None = None,
    ) -> None:
        tag = getattr(self, "_reader_saved_highlight_tag", None)
        if tag is None:
            return
        self.reader_buffer.remove_tag(
            tag,
            self.reader_buffer.get_start_iter(),
            self.reader_buffer.get_end_iter(),
        )
        key = self._reader_highlight_key()
        if key is None or not self._reader_text:
            return
        if entries is None:
            entries = self.client.cache.reader_highlights(key[0], key[1])
        for _entry, start, end in resolved_reader_highlights(self._reader_text, entries):
            self.reader_buffer.apply_tag(
                tag,
                self.reader_buffer.get_iter_at_offset(start),
                self.reader_buffer.get_iter_at_offset(end),
            )

    def _on_toggle_reader_highlight_clicked(self, _button: Gtk.Button) -> None:
        key = self._reader_highlight_key()
        selection = self._reader_selection_bounds()
        if key is None or selection is None:
            self._set_status("Select case, statute, or rule text before highlighting.")
            return
        start, end, _selected_text = selection
        existing = self.client.cache.reader_highlights(key[0], key[1])
        updated, action = toggle_reader_highlight(
            self._reader_text,
            existing,
            start,
            end,
        )
        if action == "unchanged":
            self._set_status("Selected text could not be highlighted.")
            return
        try:
            self.client.cache.set_reader_highlights(key[0], key[1], updated)
        except OSError as exc:
            self._set_status(f"Could not save highlight: {exc}")
            return
        self._apply_saved_reader_highlights(updated)
        self.reader_buffer.place_cursor(self.reader_buffer.get_iter_at_offset(end))
        self._set_status(
            "Removed highlight." if action == "removed" else "Highlighted selected text."
        )

    def _update_reader_clipboard_button(self) -> None:
        has_authority = (
            getattr(self, "_reader_display_cluster", None) is not None
            or getattr(self, "_selected_cluster", None) is not None
            or getattr(self, "_selected_statute", None) is not None
            or getattr(self, "_selected_rule", None) is not None
        )
        has_selection = self._reader_selection_bounds() is not None
        if self.reader_clipboard_button is not None:
            self.reader_clipboard_button.set_sensitive(
                bool(
                    has_authority
                    if has_selection
                    else getattr(self, "_reader_header_citation", None) is not None
                )
            )
            self.reader_clipboard_button.set_tooltip_text(
                "Copy pinpoint citation"
                if has_selection
                else "Copy citation"
            )
    def _reader_selection_bounds(self) -> tuple[int, int, str] | None:
        bounds = self.reader_buffer.get_selection_bounds()
        if not bounds:
            return None
        if len(bounds) == 3:
            selected, start_iter, end_iter = bounds
            if not selected:
                return None
        elif len(bounds) == 2:
            start_iter, end_iter = bounds
        else:
            return None
        start_offset = start_iter.get_offset()
        end_offset = end_iter.get_offset()
        if start_offset == end_offset:
            return None
        if end_offset < start_offset:
            start_offset, end_offset = end_offset, start_offset
            start_iter = self.reader_buffer.get_iter_at_offset(start_offset)
            end_iter = self.reader_buffer.get_iter_at_offset(end_offset)
        selected_text = self.reader_buffer.get_text(start_iter, end_iter, True)
        return start_offset, end_offset, selected_text

    def _on_copy_reader_clipboard_clicked(self, _button: Gtk.Button) -> None:
        selection = self._reader_selection_bounds()
        if selection is None:
            if self._reader_header_citation is None:
                self._set_status("No citation available to copy.")
                return
            self._copy_formatted_citation(self._reader_header_citation)
            return
        start_offset, end_offset, _selected_text = selection
        citation = self._reader_selection_pinpoint_formatted_citation(start_offset, end_offset)
        if citation is None:
            self._set_status(
                "Could not determine a pinpoint. Clipboard unchanged. "
                "Clear the selection to copy the full citation without a pinpoint."
            )
            return
        if self._set_formatted_clipboard(citation, "Could not copy pinpoint citation."):
            self._set_status("Pinpoint citation copied.")

    def _start_later_treatment_agent(
        self,
        cluster: dict[str, Any],
        cluster_id: str,
        target_citation: str,
    ) -> None:
        if _AGENT_REQUEST.get() is None:
            self._begin_agent_request(True, lambda: self._start_later_treatment_agent(
                cluster, cluster_id, target_citation), AGENT_PROFILE_SUBSEQUENT_TREATMENT)
            return
        prompt = OpenLawLensWindow._compose_later_treatment_agent_prompt(
            self,
            cluster,
            cluster_id,
            target_citation,
        )
        prompt_path = self._write_prompt_file(prompt)
        try:
            workspace = self._create_agent_workspace()
        except OSError as exc:
            self._set_status(f"Unable to create agent workspace: {exc}")
            return
        self._set_agent_mode(AGENT_MODE_GENERAL)
        self._case_agent_text_sources = []
        self._agent_mode = AGENT_MODE_GENERAL
        self._agent_last_question = (
            f"Subsequent treatment of {cluster_short_title(cluster)}"
        )
        self._launch_agent_with_prompt(
            prompt_path,
            workspace,
            AGENT_MODE_GENERAL,
            profile_key=AGENT_PROFILE_SUBSEQUENT_TREATMENT,
        )

    def _compose_later_treatment_agent_prompt(
        self,
        cluster: dict[str, Any],
        cluster_id: str,
        target_citation: str,
    ) -> str:
        return agent_prompts.treatment_request(
            cluster_short_title(cluster), cluster_id, target_citation,
        )

    def _reader_selection_pinpoint_citation(self, start_offset: int, end_offset: int) -> str:
        formatted = OpenLawLensWindow._reader_selection_pinpoint_formatted_citation(
            self,
            start_offset,
            end_offset,
        )
        return formatted.plain_text if formatted is not None else ""

    def _reader_selection_pinpoint_formatted_citation(
        self,
        start_offset: int,
        end_offset: int,
    ) -> FormattedCitation | None:
        selected_cluster = (
            getattr(self, "_reader_display_cluster", None)
            or getattr(self, "_selected_cluster", None)
        )
        selected_statute = getattr(self, "_selected_statute", None)
        selected_rule = getattr(self, "_selected_rule", None)
        if selected_cluster is not None:
            if getattr(self, '_case_render', None) is not None:
                return None
            if getattr(self, "_reader_pagination_mode", READER_PAGINATION_NONE) == READER_PAGINATION_SLIP:
                return OpenLawLensWindow._case_selection_slip_pinpoint_formatted_citation(
                    self,
                    selected_cluster,
                    start_offset,
                    end_offset,
                )
            return OpenLawLensWindow._case_selection_pinpoint_formatted_citation(
                self,
                selected_cluster,
                start_offset,
                end_offset,
            )
        if selected_statute is not None:
            statute = selected_statute
            citation_text = str(statute.get("citation") or "").strip()
            parsed = parse_statute_citation(citation_text)
            law_code = str(statute.get("law_code") or "").strip()
            section = str(statute.get("section") or "").strip()
            if parsed is not None:
                law_code = law_code or parsed.law_code
                section = section or parsed.section
            if not law_code or not section:
                return None
            subdivisions = statute_subdivisions_for_range(
                self._reader_text,
                start_offset,
                end_offset,
            )
            if not subdivisions and parsed is not None and parsed.subdivision:
                subdivisions = (parsed.subdivision,)
            plain = statute_pinpoint_citation(
                StatuteCitation(law_code, section),
                subdivisions,
            )
            return FormattedCitation(
                plain_text=plain,
                html_text=GLib.markup_escape_text(plain),
            )
        if selected_rule is not None:
            rule = selected_rule
            citation_text = str(rule.get("citation") or "").strip()
            parsed = parse_rule_citation(citation_text)
            rule_number = str(rule.get("rule_number") or "").strip()
            if parsed is not None:
                rule_number = rule_number or parsed.rule_number
            if not rule_number:
                return None
            subdivisions = rule_subdivisions_for_range(
                self._reader_text,
                start_offset,
                end_offset,
            )
            if not subdivisions:
                existing = str(rule.get("subdivision") or "").strip()
                if existing:
                    subdivisions = (existing,)
                elif parsed is not None and parsed.subdivision:
                    subdivisions = (parsed.subdivision,)
            plain = rule_pinpoint_citation(
                RuleCitation(rule_number),
                subdivisions,
            )
            return FormattedCitation(
                plain_text=plain,
                html_text=GLib.markup_escape_text(plain),
            )
        return None

    def _case_selection_pinpoint_formatted_citation(
        self,
        cluster: dict[str, Any],
        start_offset: int,
        end_offset: int,
    ) -> FormattedCitation | None:
        formatted = format_official_california_citation(cluster)
        if formatted is None:
            return None
        view = OpenLawLensWindow._current_case_reader(self)
        if view is not None and view.footnotes:
            if cluster_id_from_cluster(cluster) != view.cluster_id:
                return None
            pinpoint = selection_pinpoint(view.footnotes, view.text, start_offset, end_offset)
            if not pinpoint:
                return None
            return FormattedCitation(
                plain_text=f'{formatted.plain_text}, {pinpoint}',
                html_text=f'{formatted.html_text}, {GLib.markup_escape_text(pinpoint)}',
            )
        # Legacy unindexed displays only. A pending or invalidated render must
        # never fall back to the previous document's page markers.
        if view is None and hasattr(self, '_rendered_case'):
            return None
        if not getattr(self, "_reader_page_markers", []):
            return None
        first_page = OpenLawLensWindow._case_first_official_page(cluster)
        start_page = OpenLawLensWindow._reader_page_for_offset(self, start_offset)
        if start_page is None:
            marker = min(self._reader_page_markers, key=lambda m: m.start_offset)
            label = str(marker.page_label).strip()
            if not first_page or not first_page.isdecimal() or not re.fullmatch(r"\d{1,5}", label):
                return None
            if int(label) <= int(first_page):
                return None
            start_page = str(int(label) - 1)
        end_page = OpenLawLensWindow._reader_page_for_offset(
            self,
            max(start_offset, end_offset - 1),
        )
        if end_page is None:
            end_page = start_page
        if start_page is None or end_page is None:
            return None
        pinpoint = start_page if start_page == end_page else f"{start_page}\u2013{end_page}"
        return FormattedCitation(
            plain_text=f"{formatted.plain_text}, {pinpoint}",
            html_text=f"{formatted.html_text}, {GLib.markup_escape_text(pinpoint)}",
        )

    def _case_selection_slip_pinpoint_formatted_citation(
        self,
        cluster: dict[str, Any],
        start_offset: int,
        end_offset: int,
    ) -> FormattedCitation | None:
        if not getattr(self, "_reader_page_markers", []):
            return None
        start_page = OpenLawLensWindow._reader_page_for_offset(self, start_offset)
        end_page = OpenLawLensWindow._reader_page_for_offset(
            self,
            max(start_offset, end_offset - 1),
        )
        if start_page is None:
            start_page = "1"
        if end_page is None:
            end_page = start_page
        pinpoint = start_page if start_page == end_page else f"{start_page}\u2013{end_page}"
        case_number = (
            str(getattr(self, "_reader_slip_case_number", "") or "").strip()
            or case_number_from_cluster(cluster)
        )
        if not case_number:
            return None
        formatted = format_published_slip_opinion_citation(
            cluster,
            case_number=case_number,
            long_date=True,
        )
        if formatted is None:
            return None
        page_label = "pp." if start_page != end_page else "p."
        pinpoint = pinpoint.replace("\u2013", "-")
        plain = f"{formatted.plain_text} slip opn. at {page_label} {pinpoint}"
        html_text = f"{formatted.html_text} slip opn. at {page_label} {GLib.markup_escape_text(pinpoint)}"
        return FormattedCitation(plain_text=plain, html_text=html_text)

    def _case_selection_pinpoint_citation(
        self,
        cluster: dict[str, Any],
        start_offset: int,
        end_offset: int,
    ) -> str:
        formatted = OpenLawLensWindow._case_selection_pinpoint_formatted_citation(
            self,
            cluster,
            start_offset,
            end_offset,
        )
        return formatted.plain_text if formatted is not None else ""

    def _reader_page_for_offset(self, offset: int) -> str | None:
        page = ""
        for marker in sorted(
            getattr(self, "_reader_page_markers", []),
            key=lambda value: value.start_offset,
        ):
            if marker.start_offset <= offset:
                label = str(marker.page_label).strip()
                if re.fullmatch(r"\d{1,5}", label):
                    page = label
                continue
            break
        return page or None

    @staticmethod
    def _case_first_official_page(cluster: dict[str, Any]) -> str | None:
        parts = official_citation_parts_from_cluster(cluster)
        if parts is None:
            return None
        return parts[2]

    def _on_later_treatment_clicked(
        self,
        _button: Gtk.Button,
    ) -> None:
        if _AGENT_REQUEST.get() is None:
            self._begin_agent_request(True, lambda: self._on_later_treatment_clicked(_button),
                                      AGENT_PROFILE_SUBSEQUENT_TREATMENT)
            return
        cluster = (
            getattr(self, "_reader_display_cluster", None)
            or getattr(self, "_selected_cluster", None)
        )
        if cluster is None:
            self._set_status("Select a case first.")
            return
        cluster_id = cluster_id_from_cluster(cluster)
        if not cluster_id:
            self._set_status("Selected case has no CourtListener cluster id.")
            return
        target_citation = cluster_citation_line(cluster)
        if not target_citation:
            self._set_status("No reporter citation is available for this case.")
            return
        OpenLawLensWindow._start_later_treatment_agent(
            self,
            cluster,
            cluster_id,
            target_citation,
        )

    def _apply_reader_citation_links(self, text: str) -> None:
        self._clear_reader_citation_links()
        excluded = cluster_citation_texts(self._selected_cluster)
        for index, link in enumerate(collect_authority_links(
                text, context=CitationContext(california=True), excluded_case_citations=excluded)):
            self._apply_reader_authority_link(index, link)

    def _apply_reader_markdown_spans(self, spans: list[tuple[int, int, str]]) -> None:
        if not spans:
            return
        table = self.reader_buffer.get_tag_table()
        if table is None:
            return

        def ensure_tag(name: str, **props: object) -> Gtk.TextTag:
            tag = table.lookup(name)
            if tag is None:
                tag = self.reader_buffer.create_tag(name, **props)
            return tag

        bold_tag = ensure_tag("reader-md-bold", weight=Pango.Weight.BOLD)
        italic_tag = ensure_tag("reader-md-italic", style=Pango.Style.ITALIC)
        blockquote_tag = ensure_tag(
            "reader-md-blockquote",
            style=Pango.Style.ITALIC,
            left_margin=AGENT_BLOCKQUOTE_LEFT_MARGIN,
            right_margin=AGENT_BLOCKQUOTE_RIGHT_MARGIN,
            indent=AGENT_BLOCKQUOTE_INDENT,
            pixels_above_lines=AGENT_BLOCKQUOTE_SPACING_PX,
            pixels_below_lines=AGENT_BLOCKQUOTE_SPACING_PX,
        )
        heading_tags = {
            f"heading{level}": ensure_tag(
                f"reader-md-h{level}",
                weight=Pango.Weight.BOLD,
                scale=scale,
            )
            for level, scale in AGENT_MARKDOWN_HEADING_SCALES.items()
        }
        for start, end, kind in spans:
            if end <= start:
                continue
            start_iter = self.reader_buffer.get_iter_at_offset(start)
            end_iter = self.reader_buffer.get_iter_at_offset(end)
            if kind == "bold":
                self.reader_buffer.apply_tag(bold_tag, start_iter, end_iter)
            elif kind == "italic":
                self.reader_buffer.apply_tag(italic_tag, start_iter, end_iter)
            elif kind == "blockquote":
                self.reader_buffer.apply_tag(blockquote_tag, start_iter, end_iter)
            elif kind.startswith("heading"):
                tag = heading_tags.get(kind)
                if tag is not None:
                    self.reader_buffer.apply_tag(tag, start_iter, end_iter)

    def _clear_reader_citation_links(self) -> None:
        self._rendered_case = None
        self._reader_link_press = None
        self._shared_link_generation = None
        table = self.reader_buffer.get_tag_table()
        if table is not None:
            for tag in self._reader_citation_link_tags:
                table.remove(tag)
            for tag in self._reader_prior_brief_link_tags:
                table.remove(tag)
        self._reader_citation_link_tags.clear()
        self._reader_citation_link_lookup.clear()
        self._reader_statute_link_lookup.clear()
        self._reader_rule_link_lookup.clear()
        self._reader_prior_brief_link_tags.clear()
        self._reader_prior_brief_link_lookup.clear()
        getattr(self, '_reader_saved_authority_links', {}).clear()
        self._reader_saved_authority_origin = None

    def _apply_reader_prior_brief_links(
        self,
        text: str,
        markdown_spans: list[tuple[int, int, str]],
    ) -> None:
        """Link prior-brief titles rendered in the reader to their briefs."""
        occupied: list[tuple[int, int]] = []
        for start, end, kind in markdown_spans:
            if not kind.startswith("prior_brief:") or end <= start:
                continue
            if self._apply_reader_prior_brief_link(start, end, kind.partition(":")[2]):
                occupied.append((start, end))
        for match in PRIOR_BRIEF_MARKDOWN_LINK_RE.finditer(text):
            start, end = match.span(1)
            if any(start < prior_end and end > prior_start for prior_start, prior_end in occupied):
                continue
            if self._apply_reader_prior_brief_link(start, end, match.group(2)):
                occupied.append((start, end))

    def _apply_reader_prior_brief_link(self, start: int, end: int, brief_id: str) -> bool:
        target = self._reader_prior_brief_target(brief_id)
        if target is None:
            return False
        start = max(0, min(start, len(self._reader_text)))
        end = max(start, min(end, len(self._reader_text)))
        if start == end:
            return False
        tag = self.reader_buffer.create_tag(
            f"reader-prior-brief-link-{len(self._reader_prior_brief_link_tags)}",
            underline=Pango.Underline.SINGLE,
            foreground="#1a5fb4",
        )
        self.reader_buffer.apply_tag(
            tag,
            self.reader_buffer.get_iter_at_offset(start),
            self.reader_buffer.get_iter_at_offset(end),
        )
        self._reader_prior_brief_link_tags.append(tag)
        self._reader_prior_brief_link_lookup[tag] = target
        return True

    def _reader_prior_brief_target(self, brief_id: str) -> QuoteTarget | None:
        brief_id = brief_id.strip()
        if not brief_id:
            return None
        brief: PriorBrief | None = None
        try:
            brief = self.prior_briefs.read(brief_id)
        except (PriorBriefError, OSError, ValueError, sqlite3.Error):
            brief = None
        if brief is None:
            payload = self.client.cache.read_prior_brief(brief_id)
            if isinstance(payload, dict):
                try:
                    brief = PriorBrief.from_json(payload)
                except (TypeError, ValueError):
                    brief = None
        if brief is None:
            return None
        return QuoteTarget(
            phrase=brief.title,
            cluster_id="",
            opinion_id="",
            title=brief.title,
            citation=brief.document_date,
            text_path=brief.source_path,
            offset=0,
            end_offset=0,
            authority_type="prior_brief",
            prior_brief_id=brief.brief_id,
        )

    def _apply_reader_citation_link(self, index: int, link: CitedCaseLink | FootnoteLink) -> None:
        start = max(0, min(link.start_offset, len(self._reader_text)))
        end = max(start, min(link.end_offset, len(self._reader_text)))
        if start == end:
            return
        tag = self.reader_buffer.create_tag(
            f"reader-citation-link-{index}",
            underline=Pango.Underline.SINGLE,
            foreground="#1a5fb4",
        )
        self.reader_buffer.apply_tag(
            tag,
            self.reader_buffer.get_iter_at_offset(start),
            self.reader_buffer.get_iter_at_offset(end),
        )
        self._reader_citation_link_tags.append(tag)
        self._reader_citation_link_lookup[tag] = link

    def _apply_reader_statute_link(self, index: int, link: StatuteLink) -> None:
        start = max(0, min(link.start_offset, len(self._reader_text)))
        end = max(start, min(link.end_offset, len(self._reader_text)))
        if start == end:
            return
        tag = self.reader_buffer.create_tag(
            f"reader-statute-link-{index}",
            underline=Pango.Underline.SINGLE,
            foreground="#1a5fb4",
        )
        self.reader_buffer.apply_tag(
            tag,
            self.reader_buffer.get_iter_at_offset(start),
            self.reader_buffer.get_iter_at_offset(end),
        )
        self._reader_citation_link_tags.append(tag)
        self._reader_statute_link_lookup[tag] = link

    def _apply_reader_rule_link(self, index: int, link: RuleLink) -> None:
        start = max(0, min(link.start_offset, len(self._reader_text)))
        end = max(start, min(link.end_offset, len(self._reader_text)))
        if start == end:
            return
        tag = self.reader_buffer.create_tag(
            f"reader-rule-link-{index}",
            underline=Pango.Underline.SINGLE,
            foreground="#1a5fb4",
        )
        self.reader_buffer.apply_tag(
            tag,
            self.reader_buffer.get_iter_at_offset(start),
            self.reader_buffer.get_iter_at_offset(end),
        )
        self._reader_citation_link_tags.append(tag)
        self._reader_rule_link_lookup[tag] = link

    def _apply_reader_italic(self, _index: int, span: CitationStyleSpan) -> None:
        self.reader_buffer.apply_tag(
            self._reader_citation_italic_tag,
            self.reader_buffer.get_iter_at_offset(span.start_offset),
            self.reader_buffer.get_iter_at_offset(span.end_offset),
        )

    def _install_reader_citation_link_controllers(self) -> None:
        if self._reader_citation_motion_controller is None:
            motion = Gtk.EventControllerMotion()
            motion.connect("motion", self._on_reader_citation_motion)
            motion.connect("enter", self._on_reader_citation_motion)
            motion.connect("leave", self._on_reader_citation_leave)
            self.reader_view.add_controller(motion)
            self._reader_citation_motion_controller = motion
        if self._reader_citation_click_gesture is None:
            click = Gtk.GestureClick.new()
            click.set_button(Gdk.BUTTON_PRIMARY)
            click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            click.connect("pressed", self._on_reader_citation_pressed)
            click.connect("released", self._on_reader_citation_click)
            click.connect("stopped", self._clear_reader_link_press)
            click.connect("cancel", self._clear_reader_link_press)
            self.reader_view.add_controller(click)
            self._reader_citation_click_gesture = click

    @staticmethod
    def _link_release_is_click(
        view: Gtk.Widget,
        press: LinkPressState | None,
        target: object | None,
        n_press: int,
        x: float,
        y: float,
    ) -> bool:
        if press is None or n_press != 1 or target is not press.target:
            return False
        return not view.drag_check_threshold(
            int(press.x),
            int(press.y),
            int(x),
            int(y),
        )

    def _current_case_reader(self) -> CaseReaderPayload | None:
        view = getattr(self, '_rendered_case', None)
        if (isinstance(view, CaseReaderPayload) and view.generation == self._case_load_generation
                and view.text == self._reader_text):
            return view
        return None

    def _reader_citation_link_at_coords(
        self,
        x: float,
        y: float,
    ) -> CitedCaseLink | StatuteLink | RuleLink | QuoteTarget | AuthorityQuoteAnchor | FootnoteLink | None:
        iter_ = text_iter_at_point(self.reader_view, x, y)
        if iter_ is None:
            return None
        tags = iter_.get_tags()
        for tag in tags:
            if (anchor := getattr(self, '_reader_saved_authority_links', {}).get(tag)) is not None:
                return anchor
        for tag in tags:
            link = self._reader_citation_link_lookup.get(tag)
            if (isinstance(link, FootnoteLink)
                    and getattr(self, '_shared_link_generation', None) != self._case_load_generation
                    and not self._current_case_reader()):
                continue
            if link is not None:
                return link
            statute_link = self._reader_statute_link_lookup.get(tag)
            if statute_link is not None:
                return statute_link
            rule_link = self._reader_rule_link_lookup.get(tag)
            if rule_link is not None:
                return rule_link
            prior_brief_target = self._reader_prior_brief_link_lookup.get(tag)
            if prior_brief_target is not None:
                return prior_brief_target
        return None

    def _on_reader_citation_motion(
        self,
        _controller: Gtk.EventControllerMotion,
        x: float,
        y: float,
    ) -> None:
        if self._reader_citation_link_at_coords(x, y):
            self.reader_view.set_cursor_from_name("pointer")
        else:
            self.reader_view.set_cursor_from_name(None)

    def _on_reader_citation_leave(self, _controller: Gtk.EventControllerMotion) -> None:
        self.reader_view.set_cursor_from_name(None)

    def _on_reader_citation_pressed(
        self,
        gesture: Gtk.GestureClick,
        n_press: int,
        x: float,
        y: float,
    ) -> None:
        button = gesture.get_current_button()
        target = self._reader_citation_link_at_coords(x, y)
        self._reader_link_press = (
            LinkPressState(target, x, y)
            if n_press == 1 and target is not None and (not button or button == Gdk.BUTTON_PRIMARY)
            else None
        )

    def _clear_reader_link_press(self, *_args: object) -> None:
        self._reader_link_press = None

    def _on_reader_citation_click(
        self,
        gesture: Gtk.GestureClick,
        n_press: int,
        x: float,
        y: float,
    ) -> None:
        button = gesture.get_current_button()
        press = self._reader_link_press
        self._reader_link_press = None
        if button and button != Gdk.BUTTON_PRIMARY:
            return
        link = self._reader_citation_link_at_coords(x, y)
        if not self._link_release_is_click(self.reader_view, press, link, n_press, x, y):
            return
        if isinstance(link, FootnoteLink):
            self._highlight_linked_reader_range(*link.destination)
            return
        if isinstance(link, StatuteLink):
            self._open_statute_link(link)
            return
        if isinstance(link, RuleLink):
            self._open_rule_link(link)
            return
        if isinstance(link, AuthorityQuoteAnchor):
            self._open_saved_authority_quote(link)
            return
        if isinstance(link, QuoteTarget):
            self._open_quote_target(link)
            return
        self._open_cited_case_link(link)

    def _open_cited_case_link(self, link: CitedCaseLink) -> None:
        self._open_citation_lookup_link(link)

    def _open_agent_cited_case_link(self, link: CitedCaseLink) -> None:
        self._open_citation_lookup_link(link)

    def _open_statute_link(self, link: StatuteLink) -> None:
        self._start_statute_lookup(link.lookup_text)

    def _open_rule_link(self, link: RuleLink) -> None:
        self._start_rule_lookup(link.lookup_text)

    def _open_citation_lookup_link(
        self,
        link: CitedCaseLink,
        *,
        populate_research_cache: bool = True,
    ) -> None:
        self._start_lookup(
            link.lookup_text,
            link=link,
            populate_research_cache=populate_research_cache,
        )

    def _find_case_in_briefs(self, _button: Gtk.Button) -> None:
        cluster = self._reader_display_cluster
        if not cluster or self._last_case_payload is None:
            self._show_toast("Wait for the case to finish loading.")
            return
        self._clear_brief_search_session()
        self._case_search_origin = cluster
        self.case_briefs_button.set_sensitive(False)
        query = cluster_short_title(cluster)
        self._show_toast(f"Searching prior briefs for {query}…")
        self._update_thread(target=self._brief_phrase_search_worker,
                            args=(query, self._brief_search_generation, BriefCaseMatcher(cluster),
                                  self.prior_briefs, self._case_load_generation), daemon=True).start()

    def _back_from_case_briefs(self, _button: Gtk.Button) -> None:
        cluster = self._case_search_origin
        if cluster is None:
            return
        payload = self._last_case_payload
        self._clear_brief_search_session()
        generation = self._begin_case_load(cluster)
        if payload is not None:
            self._start_reader_payload_render(replace(payload, generation=generation, cache_generation=-1))

    def _start_brief_phrase_search(self, query: str) -> None:
        query = query.strip()
        if not query:
            self._set_status("Enter an exact phrase to search across prior briefs.")
            return
        self._clear_brief_search_session()
        self._brief_search_query = query
        generation = self._brief_search_generation
        self._set_status("Updating Prior Brief Library and searching...")
        self._update_thread(
            target=self._brief_phrase_search_worker,
            args=(query, generation),
            daemon=True,
        ).start()

    def _brief_phrase_search_worker(self, query: str, generation: int,
                                    matcher: BriefCaseMatcher | None = None,
                                    library: PriorBriefLibrary | None = None,
                                    reader_generation: int | None = None) -> None:
        library = library if library is not None else self.prior_briefs
        try:
            sync_result = library.sync()
            groups = [
                PriorBriefPhraseGroup(brief=brief, spans=spans)
                for brief in (library.iter_briefs() if matcher else library.search_phrase_briefs(query))
                if (spans := (matcher.spans(smart_quote_display_text(normalize_malformed_quote_stacks(brief.text)))
                              if matcher else tuple(quote_match_spans(brief.text, query))))
            ]
            GLib.idle_add(
                self._finish_brief_phrase_search,
                query,
                generation,
                groups,
                len(sync_result.errors),
                reader_generation,
            )
        except (PriorBriefError, OSError, ValueError, sqlite3.Error) as exc:
            GLib.idle_add(
                self._finish_brief_phrase_search_error,
                generation,
                exc,
            )

    def _finish_brief_phrase_search(
        self,
        query: str,
        generation: int,
        groups: list[PriorBriefPhraseGroup],
        error_count: int,
        reader_generation: int | None = None,
    ) -> bool:
        if generation != self._brief_search_generation:
            return False
        if reader_generation is not None:
            if reader_generation != self._case_load_generation or not self._case_search_origin:
                self._clear_brief_search_session()
                return False
        elif self._selected_agent_mode != QUERY_MODE_BRIEF_SEARCH:
            return False
        self._brief_search_groups = groups
        self._brief_search_query = query
        self._brief_search_brief_index = 0 if groups else -1
        self._brief_search_match_index = 0 if groups else -1
        self._brief_search_total_matches = sum(len(group.spans) for group in groups)
        self._brief_search_warning = (
            f" · {error_count} indexing error(s)" if error_count else ""
        )
        if not groups:
            if reader_generation is not None:
                self._show_toast(f"No matches for {query} in prior briefs." + self._brief_search_warning)
                self._clear_brief_search_session()
                return False
            self._set_status(
                f'No prior briefs contain the exact phrase "{query}".'
                + self._brief_search_warning
            )
            return False
        self._show_current_brief_search_hit()
        return False

    def _finish_brief_phrase_search_error(
        self,
        generation: int,
        error: BaseException,
    ) -> bool:
        if generation != self._brief_search_generation:
            return False
        if getattr(self, '_case_search_origin', None):
            self._clear_brief_search_session()
            self._show_toast(f"Unable to search Prior Brief Library: {error}", error=True)
            return False
        self._set_status(f"Unable to search Prior Brief Library: {error}")
        return False

    def _clear_brief_search_session(self) -> None:
        self._case_search_origin = None
        if hasattr(self, 'case_briefs_bar'):
            self.case_briefs_bar.set_visible(False)
            self.case_briefs_button.set_sensitive(True)
        self._brief_search_generation += 1
        self._brief_search_groups = []
        self._brief_search_brief_index = -1
        self._brief_search_match_index = -1
        self._brief_search_total_matches = 0
        self._brief_search_query = ""
        self._brief_search_warning = ""
        self._clear_brief_search_tags()
        summary = getattr(self, "_brief_search_summary_box", None)
        if summary is not None:
            summary.set_visible(False)

    def _clear_brief_search_tags(self) -> None:
        reader_buffer = getattr(self, "reader_buffer", None)
        if reader_buffer is None:
            return
        start = reader_buffer.get_start_iter()
        end = reader_buffer.get_end_iter()
        for tag in (
            getattr(self, "_reader_brief_search_tag", None),
            getattr(self, "_reader_brief_search_current_tag", None),
        ):
            if tag is not None:
                reader_buffer.remove_tag(tag, start, end)

    def _move_brief_search_match(self, direction: int) -> None:
        groups = self._brief_search_groups
        if not groups:
            self._set_status("No cross-brief search results are active.")
            return
        if direction < 0:
            if self._brief_search_match_index > 0:
                self._brief_search_match_index -= 1
            else:
                self._brief_search_brief_index = (
                    self._brief_search_brief_index - 1
                ) % len(groups)
                self._brief_search_match_index = (
                    len(groups[self._brief_search_brief_index].spans) - 1
                )
        elif self._brief_search_match_index + 1 < len(
            groups[self._brief_search_brief_index].spans
        ):
            self._brief_search_match_index += 1
        else:
            self._brief_search_brief_index = (
                self._brief_search_brief_index + 1
            ) % len(groups)
            self._brief_search_match_index = 0
        self._show_current_brief_search_hit()

    def _show_current_brief_search_hit(self) -> None:
        if not self._brief_search_groups:
            return
        group = self._brief_search_groups[self._brief_search_brief_index]
        selected_brief = getattr(self, "_selected_prior_brief", None)
        if (
            selected_brief is None
            or selected_brief.brief_id != group.brief.brief_id
        ):
            self._rendering_brief_search_hit = True
            try:
                self._display_prior_brief(
                    group.brief,
                    set_status=False,
                    persist_position=False,
                )
            finally:
                self._rendering_brief_search_hit = False
        self._apply_brief_search_tags(group)
        global_index = (
            sum(
                len(previous.spans)
                for previous in self._brief_search_groups[
                    : self._brief_search_brief_index
                ]
            )
            + self._brief_search_match_index
            + 1
        )
        message = (
            f"Match {global_index} of {self._brief_search_total_matches}"
            f" · Brief {self._brief_search_brief_index + 1}"
            f" of {len(self._brief_search_groups)}"
            + self._brief_search_warning
        )

        if getattr(self, '_case_search_origin', None):
            self.case_briefs_count.set_text(message)
            self.case_briefs_bar.set_visible(True)
        else:
            self._set_status(message)

    def _apply_brief_search_tags(self, group: PriorBriefPhraseGroup) -> None:
        if (
            self._reader_brief_search_tag is None
            or self._reader_brief_search_current_tag is None
        ):
            return
        self._clear_brief_search_tags()
        for start, end in group.spans:
            self.reader_buffer.apply_tag(
                self._reader_brief_search_tag,
                self.reader_buffer.get_iter_at_offset(start),
                self.reader_buffer.get_iter_at_offset(end),
            )
        start, end = group.spans[self._brief_search_match_index]
        start_iter = self.reader_buffer.get_iter_at_offset(start)
        end_iter = self.reader_buffer.get_iter_at_offset(end)
        self.reader_buffer.apply_tag(
            self._reader_brief_search_current_tag,
            start_iter,
            end_iter,
        )
        self.reader_buffer.place_cursor(start_iter)
        # TextView validates line heights at a higher-priority idle after a new
        # brief replaces the buffer. Defer positioning until that pass, then
        # confirm the match is onscreen. Captured search coordinates prevent an
        # older callback from overriding rapid Ctrl+G navigation.
        GLib.idle_add(
            self._scroll_brief_search_hit_after_layout,
            self._brief_search_generation,
            group.brief.brief_id,
            self._brief_search_brief_index,
            self._brief_search_match_index,
            0, navigate(self),
        )

    def _scroll_brief_search_hit_after_layout(
        self,
        generation: int,
        brief_id: str,
        brief_index: int,
        match_index: int,
        attempt: int,
        serial: int = 0,
    ) -> bool:
        if (
            serial != getattr(self, '_reader_navigation', 0)
            or generation != self._brief_search_generation
            or (not getattr(self, '_case_search_origin', None) and self._selected_agent_mode != QUERY_MODE_BRIEF_SEARCH)
            or brief_index != self._brief_search_brief_index
            or match_index != self._brief_search_match_index
            or not (0 <= brief_index < len(self._brief_search_groups))
        ):
            return False
        group = self._brief_search_groups[brief_index]
        selected_brief = getattr(self, "_selected_prior_brief", None)
        if (
            group.brief.brief_id != brief_id
            or selected_brief is None
            or selected_brief.brief_id != brief_id
            or not (0 <= match_index < len(group.spans))
        ):
            return False
        start = group.spans[match_index][0]
        start_iter = self.reader_buffer.get_iter_at_offset(start)
        target_rect = self.reader_view.get_iter_location(start_iter)
        visible_rect = self.reader_view.get_visible_rect()
        target_bottom = target_rect.y + max(1, target_rect.height)
        visible_bottom = visible_rect.y + visible_rect.height
        if (
            visible_rect.height > 0
            and visible_rect.y <= target_rect.y
            and target_bottom <= visible_bottom
        ):
            return False
        self.reader_view.scroll_to_iter(start_iter, 0.15, True, 0.0, 0.2)
        if attempt + 1 < READER_SCROLL_MAX_ATTEMPTS:
            GLib.timeout_add(
                READER_SCROLL_RETRY_MS,
                self._scroll_brief_search_hit_after_layout,
                generation,
                brief_id,
                brief_index,
                match_index,
                attempt + 1, serial,
            )
        return False

    def _install_reader_find_key_controller(self, widget: Gtk.Widget) -> None:
        key_controller = Gtk.EventControllerKey()
        key_controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        key_controller.connect("key-pressed", self._on_reader_find_key_pressed)
        widget.add_controller(key_controller)

    def _on_reader_find_key_pressed(
        self,
        _controller: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        state: Gdk.ModifierType,
    ) -> bool:
        has_ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        has_shift = bool(state & Gdk.ModifierType.SHIFT_MASK)
        if has_ctrl and keyval in {Gdk.KEY_f, Gdk.KEY_F}:
            self._open_reader_find()
            return True
        if has_ctrl and keyval in {Gdk.KEY_g, Gdk.KEY_G}:
            if (
                self._reader_find_bar is not None
                and self._reader_find_bar.get_visible()
            ):
                self._move_reader_find_match(-1 if has_shift else 1)
            elif getattr(self, "_brief_search_groups", []):
                self._move_brief_search_match(-1 if has_shift else 1)
            else:
                self._move_reader_find_match(-1 if has_shift else 1)
            return True
        outline = getattr(self, '_reader_outline', None)
        if keyval == Gdk.KEY_Escape and outline and outline.popover.get_visible():
            outline.popover.popdown()
            return True
        if keyval == Gdk.KEY_Escape and self._reader_find_bar is not None and self._reader_find_bar.get_visible():
            self._close_reader_find(clear_entry=False)
            return True
        return False

    def _open_reader_find(self) -> None:
        navigate(self)
        if self._reader_find_bar is None or self._reader_find_entry is None:
            return
        if getattr(self, '_reader_find_verified_quote', False):
            self._close_reader_find(clear_entry=True)
        self._reader_find_bar.set_visible(True)
        self._reader_find_entry.grab_focus()
        self._reader_find_entry.select_region(0, -1)
        if not self._reader_find_matches:
            self._queue_find()

    def _close_reader_find(self, *, clear_entry: bool) -> None:
        self._cancel_find_work()
        if getattr(self, '_reader_find_verified_quote', False):
            self._reader_find_verified_quote = False
            self._reader_find_entry.set_editable(True)
            self._reader_find_entry.set_placeholder_text('Find in case')
            self.reader_buffer.remove_tag(self._reader_highlight_tag, self.reader_buffer.get_start_iter(),
                                          self.reader_buffer.get_end_iter())
        if self._reader_find_bar is not None:
            self._reader_find_bar.set_visible(False)
        if clear_entry and self._reader_find_entry is not None:
            self._reader_find_entry.set_text("")
        self._reader_find_matches = []
        self._reader_find_index = -1
        self._update_reader_find_count()
        self._clear_reader_find_tags()

    def _on_reader_find_entry_changed(self, _entry: Gtk.Entry) -> None:
        self._queue_find()

    def _on_reader_find_entry_activate(self, _entry: Gtk.Entry) -> None:
        self._move_reader_find_match(1)

    def _on_reader_find_entry_key_pressed(
        self,
        _controller: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        state: Gdk.ModifierType,
    ) -> bool:
        if keyval == Gdk.KEY_Escape:
            self._close_reader_find(clear_entry=False)
            self.reader_view.grab_focus()
            return True
        if keyval in {Gdk.KEY_Return, Gdk.KEY_KP_Enter}:
            direction = -1 if state & Gdk.ModifierType.SHIFT_MASK else 1
            self._move_reader_find_match(direction)
            return True
        return False

    def _on_reader_find_previous_clicked(self, _button: Gtk.Button) -> None:
        self._move_reader_find_match(-1)

    def _on_reader_find_next_clicked(self, _button: Gtk.Button) -> None:
        self._move_reader_find_match(1)

    def _on_reader_find_close_clicked(self, _button: Gtk.Button) -> None:
        self._close_reader_find(clear_entry=False)
        self.reader_view.grab_focus()

    def _move_reader_find_match(self, direction: int) -> None:
        if self._reader_find_bar is None or not self._reader_find_bar.get_visible():
            self._open_reader_find()
            return
        if not self._reader_find_matches:
            self._set_status("No matches.")
            return
        self._reader_find_index = (self._reader_find_index + direction) % len(self._reader_find_matches)
        if getattr(self, '_reader_find_verified_quote', False):
            self._highlight_linked_reader_range(*self._reader_find_matches[self._reader_find_index], authority=True)
        else:
            self._apply_reader_find_tags(scroll_to_match=True)
        self._update_reader_find_count()

    def _update_reader_find_count(self) -> None:
        if self._reader_find_count_label is None:
            return
        if not self._reader_find_matches:
            self._reader_find_count_label.set_text("0/0")
            return
        self._reader_find_count_label.set_text(
            f"{self._reader_find_index + 1}/{len(self._reader_find_matches)}"
        )

    def _sync_agent_subviews(self) -> None:
        self._update_agent_panel_height(force=True)
        has_agent_output = (
            getattr(self, "_agent_answer_finishing", False)
            or self._agent_active
            or self._agent_failure_visible
            or bool(self._agent_last_answer_text)
            or self._agent_search_output_visible
        )
        has_view_content = has_agent_output and (
            self._agent_subview_name == AGENT_SUBVIEW_SESSION
            or bool(self._agent_last_answer_text or self._agent_search_output_visible)
        )
        output_visible = has_view_content and not self._agent_output_collapsed
        if self._agent_output_toggle_button is not None:
            self._agent_output_toggle_button.set_visible(has_view_content)
            if hasattr(self._agent_output_toggle_button, "set_label"):
                self._agent_output_toggle_button.set_label(
                    "Show" if self._agent_output_collapsed else "Hide"
                )
            elif hasattr(self._agent_output_toggle_button, "set_icon_name"):
                self._agent_output_toggle_button.set_icon_name(
                    "go-down-symbolic" if self._agent_output_collapsed else "go-up-symbolic"
                )
            self._agent_output_toggle_button.set_tooltip_text(
                "Show Agent output" if self._agent_output_collapsed else "Hide Agent output"
            )
        if getattr(self, "_agent_answer_button", None) is not None:
            self._agent_answer_button.set_label(
                "Previous Answer" if self._agent_last_answer_text
                and not getattr(self, "_agent_answer_eligible", False) else "Answer"
            )
        if self._agent_save_answer_button is not None:
            self._agent_save_answer_button.set_sensitive(
                bool(self._agent_last_answer_text.strip())
                and getattr(self, '_agent_mode', '') != AGENT_MODE_LAW_SESSION
                and getattr(self, "_agent_answer_eligible", False)
                and not getattr(self, "_agent_answer_finishing", False)
                and not getattr(self, "_agent_followup_pending", False)
            )
        if self._agent_answer_scroller is not None:
            self._agent_answer_scroller.set_visible(
                output_visible and self._agent_subview_name == AGENT_SUBVIEW_ANSWER
            )
        if self._agent_session_widget is not None:
            self._agent_session_widget.set_visible(
                output_visible and self._agent_subview_name == AGENT_SUBVIEW_SESSION
            )
            if self._agent_subview_name == AGENT_SUBVIEW_SESSION:
                self._agent_session_widget.set_size_request(-1, self._agent_panel_height)
            else:
                self._agent_session_widget.set_size_request(-1, -1)
        if output_visible and self._agent_subview_name == AGENT_SUBVIEW_ANSWER:
            self._queue_agent_answer_height_update()

    def _on_agent_output_toggle_clicked(self, _button: Gtk.Button) -> None:
        self._agent_output_collapsed = not self._agent_output_collapsed
        self._sync_agent_subviews()

    def _update_agent_panel_height(self, *, force: bool = False) -> None:
        allocated_height = self.get_allocated_height()
        proportional_height = (
            allocated_height // AGENT_HEIGHT_DIVISOR
            if allocated_height > 0
            else AGENT_PANEL_MIN_HEIGHT
        )
        height = max(AGENT_PANEL_MIN_HEIGHT, proportional_height)
        if height == self._agent_panel_height and not force:
            return
        self._agent_panel_height = height
        if self._agent_answer_scroller is not None:
            answer_height = min(
                height,
                max(AGENT_ANSWER_MIN_HEIGHT, self._agent_answer_content_height),
            )
            self._agent_answer_scroller.set_propagate_natural_height(False)
            self._agent_answer_scroller.set_size_request(-1, answer_height)
            self._agent_answer_scroller.set_min_content_height(-1)
            self._agent_answer_scroller.set_max_content_height(answer_height)
            self._agent_answer_scroller.set_min_content_height(answer_height)
        if self._agent_session_widget is not None:
            session_height = (
                height if self._agent_subview_name == AGENT_SUBVIEW_SESSION else -1
            )
            self._agent_session_widget.set_size_request(-1, session_height)

    def _measure_agent_answer_content_height(self) -> int:
        view = self._agent_answer_view
        buffer = self._agent_answer_buffer
        if view is None or buffer is None or buffer.get_char_count() <= 0:
            return AGENT_ANSWER_MIN_HEIGHT
        # Asking for the final line forces layout of the entire buffer. Large
        # answers already need the full panel height; don't synchronously shape
        # every off-screen paragraph merely to establish that fact.
        if buffer.get_char_count() > 16384:
            return max(AGENT_ANSWER_MIN_HEIGHT, self._agent_panel_height)
        try:
            line_y, line_height = view.get_line_yrange(buffer.get_end_iter())
        except (TypeError, ValueError):
            return AGENT_ANSWER_MIN_HEIGHT
        return max(
            AGENT_ANSWER_MIN_HEIGHT,
            int(line_y)
            + int(line_height)
            + view.get_top_margin()
            + view.get_bottom_margin()
            + AGENT_ANSWER_HEIGHT_PADDING,
        )

    def _queue_agent_answer_height_update(self) -> None:
        if self._agent_answer_layout_idle_id is not None:
            return
        self._agent_answer_layout_idle_id = GLib.idle_add(
            self._update_agent_answer_height_idle
        )

    def _update_agent_answer_height_idle(self) -> bool:
        self._agent_answer_layout_idle_id = None
        view = self._agent_answer_view
        scroller = self._agent_answer_scroller
        if (
            view is None
            or scroller is None
            or not scroller.get_visible()
            or view.get_width() <= 0
        ):
            return False
        self._agent_answer_layout_width = view.get_width()
        self._agent_answer_content_height = self._measure_agent_answer_content_height()
        self._update_agent_panel_height(force=True)
        scroller.queue_resize()
        return False

    def _set_agent_subview(self, subview_name: str) -> None:
        self._agent_subview_name = (
            subview_name
            if subview_name in {AGENT_SUBVIEW_ANSWER, AGENT_SUBVIEW_SESSION}
            else AGENT_SUBVIEW_SESSION
        )
        self._sync_agent_subviews()
        self._agent_subview_toggle_guard = True
        try:
            for name, button in (
                (AGENT_SUBVIEW_ANSWER, self._agent_answer_button),
                (AGENT_SUBVIEW_SESSION, self._agent_session_button),
            ):
                if button is None:
                    continue
                active = name == self._agent_subview_name
                button.set_active(active)
                if active:
                    button.add_css_class("focus-ai-view-active")
                else:
                    button.remove_css_class("focus-ai-view-active")
        finally:
            self._agent_subview_toggle_guard = False

    def _on_agent_subview_button_toggled(
        self,
        button: Gtk.ToggleButton,
        subview_name: str,
    ) -> None:
        if self._agent_subview_toggle_guard:
            return
        self._agent_output_collapsed = False
        if not button.get_active():
            if self._agent_subview_name == subview_name:
                self._set_agent_subview(subview_name)
            return
        self._set_agent_subview(subview_name)

    def _on_save_agent_answer_clicked(self, _button: Gtk.Button) -> None:
        if (getattr(self, '_agent_mode', '') == AGENT_MODE_LAW_SESSION
                or not getattr(self, "_agent_answer_eligible", False)
                or getattr(self, "_agent_answer_finishing", False)
                or getattr(self, "_agent_followup_pending", False)):
            self._set_status("Current request has no completed answer to save. Review Terminal.")
            return
        cache = getattr(self, "_agent_snapshot_cache", None)
        path = self._agent_session_log_path
        if cache is None or path is None or not cache.is_current(path, self._agent_answer_snapshot):
            self._agent_answer_eligible = False
            self._sync_agent_subviews()
            self._set_status("Session changed; wait for a completed current answer before saving.")
            return
        text = strip_agent_legal_authority_backticks(self._agent_last_answer_text).strip()
        if not text:
            self._set_status("No agent final answer to save.")
            return
        self._agent_last_answer_text = text
        analysis = getattr(self, "_agent_analysis", None)
        provenance = {"analysis": analysis} if analysis else {}
        question = (argument_analysis.VARIANTS[analysis.kind].label if analysis
                    else getattr(self, "_agent_last_question", ""))
        if self._agent_mode == AGENT_MODE_AUTHORITY:
            qa = getattr(self, '_agent_authority_qa', None)
            if qa is None:
                self._set_status('The source for this completed answer is unavailable; nothing was saved.')
                return
            provenance = {'authority_qa': qa}
            question = self._agent_authority_question
        answer_id = self.client.cache.save_agent_answer(
            text, mode=AGENT_MODE_GENERAL if analysis else self._agent_mode,
            question=question, **provenance,
        )
        if not answer_id:
            self._set_status("No agent final answer to save.")
            return
        self._agent_saved_answer_text = text
        self._set_sidebar_authorities(
            self._clusters,
            self._statutes,
            self._rules,
            select_agent_answer_id=answer_id,
        )
        self._set_status("Saved agent answer to Research Cache. Library preserved.")

    def _show_filing_browser(self, browsing: bool) -> None:
        self._filing_browser_open = browsing
        mode = self._selected_agent_mode
        self._composer_home.set_visible(browsing or mode != AGENT_MODE_GENERAL)
        self._agent_ask_row.set_visible(not browsing)
        label = argument_analysis.FEATURE_LABEL if browsing else QUERY_MODE_LABELS[mode]
        description = (FILING_TASK_DESCRIPTION if browsing
                       else self._scope_presentation()['description'])
        self._agent_mode_menu.set_label(label)
        self._agent_mode_menu.set_tooltip_text(description)
        self._agent_mode_menu.update_property([Gtk.AccessibleProperty.DESCRIPTION], [description])

    def _set_agent_mode(self, mode: str) -> None:
        if getattr(self, '_filing_browser_open', False):
            # Invalidate only local discovery, never a running analysis or live session.
            self._agent_request_generation += 1
            self._agent_request_pending = False
            self._discard_argument_analysis_filing_choice()
        previous_mode = self._selected_agent_mode
        self._selected_agent_mode = (
            mode if mode in QUERY_MODE_PRESENTATION else AGENT_MODE_GENERAL
        )
        if (
            previous_mode == QUERY_MODE_BRIEF_SEARCH
            and self._selected_agent_mode != QUERY_MODE_BRIEF_SEARCH
        ):
            self._clear_brief_search_session()
        presentation = self._scope_presentation()
        self._show_filing_browser(False)
        if hasattr(self, "agent_question_entry"):
            self.agent_question_entry.set_placeholder_text(presentation["placeholder"])
            self.agent_question_entry.set_tooltip_text(presentation["description"])
            self.agent_question_entry.update_property(
                [Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                [QUERY_MODE_LABELS[self._selected_agent_mode], presentation["description"]],
            )
        self._refresh_agent_followup_state()
        self._set_composer_idle()

    def _on_agent_question_changed(self, entry: Gtk.Entry) -> None:
        if self._composer_message_is_error:
            self._set_composer_idle()

    # -- live follow-up channel -----------------------------------------

    def _agent_followup_session_active(self) -> bool:
        endpoint = getattr(self, '_agent_followup_endpoint', None)
        return bool(self._agent_active and endpoint is not None
                    and getattr(self, '_agent_mode', '') != AGENT_MODE_LAW_SESSION
                    and not validate_endpoint(endpoint))

    def _live_agent_workflow_label(self) -> str:
        analysis = getattr(self, "_agent_analysis", None)
        if analysis is not None:
            return analysis.label
        mode = getattr(self, "_agent_followup_live_mode", "") or self._agent_mode
        return QUERY_MODE_LABELS.get(mode, "Agent")

    def _refresh_agent_followup_state(self) -> None:
        entry = getattr(self, "_agent_followup_entry", None)
        if entry is None:
            return
        live = self._selected_agent_mode == AGENT_MODE_GENERAL and self._agent_followup_session_active()
        entry.set_visible(live)
        self._agent_ask_row.set_homogeneous(live)
        if self._selected_agent_mode == AGENT_MODE_GENERAL:
            self.agent_question_entry.set_placeholder_text('New question' if live else 'Ask a question…')
        if not live:
            return
        workflow = self._live_agent_workflow_label()
        authority_view = getattr(self, '_agent_authority_view', None)
        source = f' Source: {authority_view.authority.label}.' if authority_view else ''
        description = (f'Enter continues the live {workflow} Pi conversation.'
                       f'{source} Available after the current question finishes.')
        entry.set_tooltip_text(description)
        entry.update_property([Gtk.AccessibleProperty.DESCRIPTION], [description])

    def _on_agent_followup_changed(self, entry: Gtk.Entry) -> None:
        self._agent_followup_draft = entry.get_text()

    def _on_agent_followup_activate(self, _entry: Gtk.Entry) -> None:
        if not self._agent_followup_session_active():
            self._set_composer_error(
                "Follow-ups are unavailable until a live Agent session starts."
            )
            return
        if self._agent_followup_pending:
            self._set_composer_error(
                "Agent is still working; press Enter when it finishes."
            )
            return
        entry = self._agent_followup_entry
        if entry is None:
            return
        text = normalize_submit_text(entry.get_text())
        if not text:
            self._set_composer_error("Enter a follow-up question.")
            return
        if text_transport_error(text):
            self._set_composer_error("That follow-up question is too long to send.")
            return
        self._submit_agent_followup(text)

    def _submit_agent_followup(self, text: str) -> None:
        endpoint = self._agent_followup_endpoint
        if endpoint is None:
            self._set_composer_error("Follow-ups are unavailable for this session.")
            return
        generation = self._agent_followup_generation
        self._agent_followup_after_turn = self._agent_answer_turn_count
        self._agent_followup_pending = True
        self._sync_agent_subviews()
        self._set_composer_busy("Submitting follow-up…")
        self._update_thread(
            target=self._agent_followup_worker,
            args=(endpoint, generation, text),
            daemon=True,
            name="oll-agent-followup",
        ).start()

    def _agent_followup_worker(
        self,
        endpoint: FollowUpEndpoint,
        generation: int,
        text: str,
    ) -> None:
        state = ""
        error = ""
        try:
            state = FollowUpClient(endpoint).submit(text)
        except FollowUpBusy:
            error = "busy"
        except FollowUpUncertain:
            error = "uncertain"
        except FollowUpUnavailable:
            error = "unavailable"
        except FollowUpProtocolError:
            error = "protocol"
        except FollowUpError:
            error = "error"
        GLib.idle_add(
            self._on_agent_followup_result, generation, text, state, error
        )

    def _on_agent_followup_result(
        self,
        generation: int,
        text: str,
        state: str,
        error: str,
    ) -> bool:
        if generation != self._agent_followup_generation:
            return False
        self._agent_followup_pending = False
        if not error or error == "uncertain":
            self._agent_waiting_after_turn = getattr(
                self, "_agent_followup_after_turn", self._agent_answer_turn_count
            )
            self._agent_answer_eligible = False
            self._sync_agent_subviews()
        if not error:
            # Keep the submitted question visible in the input field, matching the
            # initial-question field. It stays until a new question replaces it.
            entry = self._agent_followup_entry
            if entry is not None:
                self._agent_followup_draft = entry.get_text()
            self._agent_output_collapsed = False
            self._set_agent_subview(AGENT_SUBVIEW_SESSION)
            self._set_composer_busy("Follow-up submitted—Agent is working…")
        elif error == "busy":
            self._set_composer_error(
                "Agent is still working; press Enter when it finishes."
            )
        elif error == "uncertain":
            self._set_composer_error(
                "Could not confirm the follow-up. Check Terminal before retrying."
            )
        elif error == "unavailable":
            self._invalidate_agent_followup()
            self._set_composer_error(
                "The follow-up channel for this session is no longer available."
            )
        else:
            self._set_composer_error(
                "The follow-up could not be delivered. Check Terminal before retrying."
            )
        self._refresh_agent_followup_state()
        return False

    def _invalidate_agent_followup(self) -> None:
        self._agent_followup_generation += 1
        self._agent_followup_endpoint = None
        self._agent_followup_pending = False
        self._refresh_agent_followup_state()

    def _focus_agent_followup_entry(self) -> None:
        if not self._agent_followup_session_active():
            self._set_composer_error('Follow-ups are unavailable until a live Agent session starts.')
            return
        self._set_agent_mode(AGENT_MODE_GENERAL)
        self._agent_output_collapsed = False
        self._sync_agent_subviews()
        if self._agent_followup_entry is not None:
            self._agent_followup_entry.grab_focus()
            self._agent_followup_entry.select_region(0, -1)

    def submit_speech_followup(self) -> None:
        try:
            raw_question = DEFAULT_SPEECH_QUESTION_FILE.read_text(
                encoding="utf-8", errors="ignore"
            )
        except FileNotFoundError:
            self._set_composer_error(
                f"Speech question file not found: {DEFAULT_SPEECH_QUESTION_FILE}"
            )
            return
        except OSError as exc:
            self._set_composer_error(f"Could not read speech question file: {exc}")
            return
        question = normalize_speech_question_text(raw_question)
        if not question:
            self._set_composer_error("Speech question file is empty.")
            return
        self._focus_agent_followup_entry()
        if not self._agent_followup_session_active():
            return
        if self._agent_followup_pending:
            self._set_composer_error(
                "Agent is still working; press Enter when it finishes."
            )
            return
        if text_transport_error(question):
            self._set_composer_error("That follow-up question is too long to send.")
            return
        # A new spoken question replaces whatever the field currently holds,
        # matching how the initial-question field behaves.
        entry = self._agent_followup_entry
        if entry is not None:
            entry.set_text(question)
        self._submit_agent_followup(question)

    def _focus_entry_and_select_text(self, entry: Gtk.Entry) -> None:
        entry.grab_focus()
        entry.select_region(0, -1)

    def _on_focus_citation(
        self,
        _action: Gio.SimpleAction,
        _parameter: GLib.Variant | None,
    ) -> None:
        self._focus_entry_and_select_text(self.citation_entry)

    def _on_focus_law_question(
        self,
        _action: Gio.SimpleAction,
        _parameter: GLib.Variant | None,
    ) -> None:
        self._set_agent_mode(AGENT_MODE_GENERAL)
        self._focus_entry_and_select_text(self.agent_question_entry)

    def _on_focus_brief_search(
        self,
        _action: Gio.SimpleAction,
        _parameter: GLib.Variant | None,
    ) -> None:
        self._set_agent_mode(QUERY_MODE_BRIEF_SEARCH)
        self._focus_entry_and_select_text(self.agent_question_entry)

    def _build_shortcuts_window(self) -> Gtk.ShortcutsWindow:
        if self._shortcuts_window is not None:
            return self._shortcuts_window

        window = Gtk.ShortcutsWindow(
            transient_for=self,
            modal=False,
            hide_on_close=True,
            title=f"{APP_NAME} Keyboard Shortcuts",
        )
        window.set_default_size(640, 420)

        section = Gtk.ShortcutsSection(title="Keyboard Shortcuts")

        navigation_group = Gtk.ShortcutsGroup(title="Navigation")
        for _, name, key, _icon in READER_DIRECTIONS:
            navigation_group.append(Gtk.ShortcutsShortcut(title=f'Reader {name}', accelerator=f'<Alt>{key}'))
        navigation_group.append(
            Gtk.ShortcutsShortcut(title="Focus citation field", accelerator="<Primary>L")
        )
        navigation_group.append(
            Gtk.ShortcutsShortcut(title="Focus Law question", accelerator="<Primary>Q")
        )
        navigation_group.append(
            Gtk.ShortcutsShortcut(
                title="Search across prior briefs",
                accelerator="<Primary>S",
            )
        )
        section.append(navigation_group)

        search_group = Gtk.ShortcutsGroup(title="Reader Search")
        search_group.append(
            Gtk.ShortcutsShortcut(title="Open find", accelerator="<Primary>F")
        )
        search_group.append(
            Gtk.ShortcutsShortcut(
                title="Next find or cross-brief result",
                accelerator="<Primary>G",
            )
        )
        search_group.append(
            Gtk.ShortcutsShortcut(
                title="Previous find or cross-brief result",
                accelerator="<Primary><Shift>G",
            )
        )
        section.append(search_group)

        help_group = Gtk.ShortcutsGroup(title="Reference")
        help_group.append(Gtk.ShortcutsShortcut(title="Show keyboard shortcuts", accelerator="F1"))
        section.append(help_group)

        window.add_section(section)
        self._shortcuts_window = window
        return window

    def _on_show_shortcuts(
        self,
        _action: Gio.SimpleAction,
        _parameter: GLib.Variant | None,
    ) -> None:
        window = self._build_shortcuts_window()
        window.set_transient_for(self)
        window.present()

    def _on_show_dbus_commands(
        self,
        _action: Gio.SimpleAction,
        _parameter: GLib.Variant | None,
    ) -> None:
        if self._dbus_commands_window is None:
            self._dbus_commands_window = DbusCommandsWindow(self)
            self._dbus_commands_window.connect("close-request", self._on_dbus_commands_closed)
        self._dbus_commands_window.present()

    def _on_dbus_commands_closed(self, _window: Gtk.Window) -> bool:
        self._dbus_commands_window = None
        return False

    def _on_show_cli_commands(
        self,
        _action: Gio.SimpleAction,
        _parameter: GLib.Variant | None,
    ) -> None:
        if self._cli_commands_window is None:
            self._cli_commands_window = CliCommandsWindow(self)
            self._cli_commands_window.connect("close-request", self._on_cli_commands_closed)
        self._cli_commands_window.present()

    def _on_cli_commands_closed(self, _window: Gtk.Window) -> bool:
        self._cli_commands_window = None
        return False

    def open_authority_text(self, text: str, generation: int | None = None) -> bool:
        if generation is not None:
            if generation != self._case_load_generation:
                return False
            return reader_continuation(OpenLawLensWindow.open_authority_text)(self, text)
        entry_text = re.sub(r"\s+", " ", text).strip()
        if not entry_text:
            self._set_status("No authority text provided.")
            return False
        if is_unqualified_statute_reference(entry_text):
            self._set_status('Specify the California code as well as the section number.')
            return False
        candidate = first_authority_candidate(entry_text)
        lookup_text = candidate.text
        self.citation_entry.set_text("")
        if candidate.authority_type == "statute" or parse_statute_citation(lookup_text) is not None:
            self._start_statute_lookup(lookup_text)
            return False
        if candidate.authority_type == "rule" or parse_rule_citation(lookup_text) is not None:
            self._start_rule_lookup(lookup_text)
            return False
        citation = self._external_lookup_text(lookup_text)
        case_context = entry_text[candidate.start:candidate.end] or lookup_text
        self._start_lookup(
            citation,
            case_name_hint=(
                imported_case_name_from_text(case_context)
                or imported_case_name_from_text(lookup_text)
                or imported_case_name_from_text(entry_text)
            ),
        )
        return False

    def _external_lookup_text(self, lookup_text: str) -> str:
        if not self._case_suggestions_loaded:
            self._refresh_case_suggestion_index_async()
            return lookup_text
        return resolve_case_lookup_text(lookup_text, self._case_suggestions) or lookup_text

    def show_open_authority_pending(self, message: str = "Opening selected authority...") -> None:
        OpenLawLensWindow._begin_reader_change(self)
        self._case_load_generation += 1
        self._clear_reader_citation_links()
        self._reader_text = ''
        self._clear_reader_position_key()
        self._hide_case_completion()
        self._set_reader_header("")
        self._set_status(message)
        self._set_reader_busy(True, message)
        self.reader_buffer.set_text("Loading...")

    def _on_window_tick(self, _widget: Gtk.Widget, _clock: Gdk.FrameClock) -> bool:
        self._update_agent_panel_height()
        view = self._agent_answer_view
        scroller = self._agent_answer_scroller
        if (
            view is not None
            and scroller is not None
            and scroller.get_visible()
            and view.get_width() > 0
            and view.get_width() != self._agent_answer_layout_width
        ):
            self._queue_agent_answer_height_update()
        return True

    def reload_settings(self) -> None:
        pending = getattr(self, "_agent_request_pending", False)
        if getattr(self, '_agent_mode', '') == AGENT_MODE_LAW_SESSION and self._agent_active:
            pending = True
            self._fail_law(self._law_session, 'Settings changed. Submit the question again.')
        self._agent_request_generation = getattr(self, "_agent_request_generation", 0) + 1
        self._agent_request_pending = False
        if getattr(self, '_filing_browser_open', False):
            self._discard_argument_analysis_filing_choice()
        self.client = CourtListenerClient.default()
        previous_briefs = getattr(self, "prior_briefs", None)
        folder_changed = (
            previous_briefs is not None
            and previous_briefs.source_dir.resolve() != prior_briefs_dir()
        )
        if folder_changed:
            OpenLawLensWindow._prune_reader(self, lambda key: key[0] == 'prior_brief')
            self.prior_briefs = PriorBriefLibrary.default()
            self._clear_brief_search_session()
        self._research_cache_generation += 1
        displayed = OpenLawLensWindow._current_case_reader(self)
        history = getattr(self, '_history', None)
        if history and (history.pending or history.displaced or getattr(self, '_case_render', None)):
            history.begin()
            self._clear_display()
        else:
            searchable = getattr(self, '_find_buffer', None) is not None
            OpenLawLensWindow._new_reader_request(self)
            self._case_load_generation += 1
            if searchable:
                self._find_buffer = object()
        if displayed is not None:
            self._last_case_payload = replace(displayed, generation=self._case_load_generation)
            OpenLawLensWindow._publish_reader_authority(self, self._last_case_payload)
        if outline := getattr(self, '_reader_outline', None):
            outline.rebind()
        self._install_css()
        colors = load_config()
        for tag, color in (
            (self._reader_highlight_tag, colors.linked_text_color),
            (self._reader_find_tag, colors.search_match_color),
            (self._reader_brief_search_tag, colors.search_match_color),
            (self._reader_find_current_tag, colors.search_match_color),
            (self._reader_brief_search_current_tag, colors.search_match_color),
        ):
            if tag is not None:
                tag.set_property("background", color)
        self._refresh_current_case_context()
        self._load_cached_cases()
        self._refresh_case_suggestion_index_async(force=True)
        self._set_status(
            "Settings changed. Submit the question again." if pending else (
                "Prior Briefs Folder changed. Use Update Prior Brief Library to index it."
                if folder_changed else "Settings saved."
            )
        )

    def _on_open_settings(self, _action: Gio.SimpleAction, _parameter: GLib.Variant | None) -> None:
        if self._settings_window is None:
            self._settings_window = SettingsWindow(self)
            self._settings_window.connect_after("close-request", self._on_settings_closed)
        self._settings_window.present()

    def _on_settings_closed(self, _window: Gtk.Window) -> bool:
        self._settings_window = None
        return False

    def _on_assess_appeal_issue(
        self,
        _action: Gio.SimpleAction,
        _parameter: GLib.Variant | None,
    ) -> None:
        self._set_agent_mode(AGENT_MODE_APPEAL)
        self._focus_entry_and_select_text(self.agent_question_entry)

    def _appeal_fact_pattern_path(self) -> Path | None:
        if self._appeal_fact_pattern_path_override is not None:
            return self._appeal_fact_pattern_path_override
        try:
            return current_case_socf_odt()
        except CurrentCaseError as exc:
            self._set_status(f"Unable to find current case SOCF: {exc}")
            return None

    def _start_custom_appeal_issue_assessment(self, issue: str) -> bool:
        issue = issue.strip()
        if not issue:
            self._set_status("Enter a legal question to assess.")
            return False
        if _AGENT_REQUEST.get() is None:
            return self._begin_agent_request(
                True, lambda: self._start_custom_appeal_issue_assessment(issue), AGENT_PROFILE_ASSESS_ARGUMENT)
        fact_pattern_path = self._appeal_fact_pattern_path()
        if fact_pattern_path is None:
            return False
        if not fact_pattern_path.is_file():
            self._set_status(f"Fact pattern file not found: {fact_pattern_path}")
            return False
        return self.start_appeal_issue_assessment(issue, fact_pattern_path)

    def _on_clear_cache(self, _action: Gio.SimpleAction, _parameter: GLib.Variant | None) -> None:
        try:
            trash_path = self.client.cache.detach_for_clear()
        except Exception as exc:
            self._set_status(f"Unable to clear Research Cache: {exc}")
            return
        self._set_active_research_set(None)
        self._research_cache_generation += 1
        self._reset_reader()
        self._load_cached_cases()
        if trash_path is None:
            self._set_status("Research Cache cleared. Library preserved.")
            return
        self._set_status("Research Cache cleared. Library preserved. Deleting old files in background.")
        thread = self._update_thread(
            target=self._delete_detached_cache_worker,
            args=(trash_path,),
            daemon=True,
        )
        thread.start()

    def _on_update_brief_library(
        self,
        _action: Gio.SimpleAction,
        _parameter: GLib.Variant | None,
    ) -> None:
        self._set_status("Updating Prior Brief Library...")
        library = self.prior_briefs
        self._start_background_worker(
            library.sync,
            on_success=lambda result: (
                self._finish_prior_brief_library_update(result)
                if self.prior_briefs is library else None
            ),
            on_error=lambda exc: (
                self._set_status(f"Unable to update Prior Brief Library: {exc}")
                if self.prior_briefs is library else None
            ),
            handled_exceptions=(PriorBriefError, OSError, ValueError),
        )

    def _finish_prior_brief_library_update(self, result: Any) -> None:
        error_text = f"; {len(result.errors)} error(s)" if result.errors else ""
        self._set_status(
            f"Prior Brief Library: {result.total} files; {result.added} added, "
            f"{result.updated} updated, {result.removed} removed{error_text}."
        )

    def _delete_detached_cache_worker(self, trash_path: Path) -> None:
        try:
            shutil.rmtree(trash_path)
        except OSError as exc:
            GLib.idle_add(self._set_status, f"Research Cache cleared, but old files remain: {exc}")

    def _restore_active_research_set(self) -> None:
        metadata = self.client.cache.active_research_set_metadata()
        if metadata is not None:
            research_set = self.client.library.read_research_set(
                int(metadata["active_research_set_id"])
            )
            if research_set is not None:
                self._set_active_research_set(
                    research_set,
                    dirty=bool(metadata.get("dirty")),
                )
                return
            self.client.cache.clear_active_research_set()
        try:
            matched = self.client.library.matching_research_set_for_cache(self.client.cache)
        except (OSError, RuntimeError, sqlite3.Error):
            matched = None
        self._set_active_research_set(matched)

    def _set_active_research_set(
        self,
        research_set: ResearchSet | None,
        *,
        dirty: bool = False,
    ) -> None:
        if research_set is None:
            self._active_research_set_id = None
            self._active_research_set_name = ""
            self._active_research_set_dirty = False
        else:
            self._active_research_set_id = research_set.set_id
            self._active_research_set_name = research_set.name
            self._active_research_set_dirty = bool(dirty)
        refresh_label = getattr(self, "_refresh_research_set_label", None)
        if callable(refresh_label):
            refresh_label()
            return
        label = getattr(self, "_research_set_label", None)
        if label is None:
            return
        if self._active_research_set_name:
            label.set_text(f"Set: {self._active_research_set_name}")
            label.set_visible(True)
        else:
            label.set_text("")
            label.set_visible(False)

    def _refresh_active_research_set_from_cache(self) -> None:
        metadata = self.client.cache.active_research_set_metadata()
        if metadata is None:
            self._active_research_set_id = None
            self._active_research_set_name = ""
            self._active_research_set_dirty = False
        else:
            self._active_research_set_id = int(metadata["active_research_set_id"])
            self._active_research_set_name = str(metadata["active_research_set_name"])
            self._active_research_set_dirty = bool(metadata.get("dirty"))
        self._refresh_research_set_label()

    def _refresh_research_set_label(self) -> None:
        if self._research_set_label is None:
            return
        if self._active_research_set_name:
            suffix = " (unsaved changes)" if self._active_research_set_dirty else ""
            self._research_set_label.set_text(f"Set: {self._active_research_set_name}{suffix}")
            self._research_set_label.set_visible(True)
        else:
            count = self._research_cache_authority_count()
            if count:
                self._research_set_label.set_text("Unattached Research Cache")
                self._research_set_label.set_visible(True)
            else:
                self._research_set_label.set_text("")
                self._research_set_label.set_visible(False)

    def _research_cache_authority_count(self) -> int:
        list_prior_briefs = getattr(
            self.client.cache,
            "list_prior_brief_entries",
            lambda: [],
        )
        return (
            len(self.client.cache.list_case_entries())
            + len(self.client.cache.list_statute_entries())
            + len(self.client.cache.list_rule_entries())
            + len(self.client.cache.list_agent_answer_entries())
            + len(list_prior_briefs())
        )

    def _on_save_research_set(
        self,
        _action: Gio.SimpleAction,
        _parameter: GLib.Variant | None,
    ) -> None:
        if self._research_cache_authority_count() == 0:
            self._set_status("Research Cache has no items to save.")
            return
        if self._active_research_set_id is not None and self._active_research_set_name:
            self._save_research_set(self._active_research_set_name, replace=True)
            return
        self._show_research_set_name_dialog("Save", "", self._on_save_research_set_confirmed)

    def _show_research_set_name_dialog(
        self, action: str, initial_name: str,
        confirm: Callable[[Gtk.Button, Gtk.Window, Gtk.Entry], None],
    ) -> None:
        window = Gtk.Window(title=f"{action} Research Set")
        window.set_transient_for(self)
        window.set_modal(True)
        window.set_default_size(420, 120)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)

        entry = Gtk.Entry()
        entry.set_text(initial_name)
        entry.set_placeholder_text("Research set name")
        entry.set_activates_default(True)
        box.append(entry)

        button_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        button_box.set_halign(Gtk.Align.END)
        cancel_button = Gtk.Button(label="Cancel")
        save_button = Gtk.Button(label=action)
        save_button.add_css_class("suggested-action")
        save_button.set_receives_default(True)
        cancel_button.connect("clicked", lambda *_args: window.close())
        save_button.connect("clicked", confirm, window, entry)
        button_box.append(cancel_button)
        button_box.append(save_button)
        box.append(button_box)

        window.set_child(box)
        window.set_default_widget(save_button)
        window.present()
        entry.grab_focus()
        entry.select_region(0, -1)

    def _on_save_research_set_confirmed(
        self,
        _button: Gtk.Button,
        window: Gtk.Window,
        entry: Gtk.Entry,
    ) -> None:
        name = entry.get_text().strip()
        if not name:
            self._set_status("Research set name is required.")
            return
        existing = self.client.library.read_research_set(name)
        if existing is not None:
            self._show_replace_research_set_confirm(name, window)
            return
        self._save_research_set(name, replace=False)
        window.close()

    def _show_replace_research_set_confirm(self, name: str, parent: Gtk.Window) -> None:
        window = Gtk.Window(title="Replace Research Set")
        window.set_transient_for(parent)
        window.set_modal(True)
        window.set_default_size(420, 120)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)

        label = Gtk.Label(label=f"Replace existing research set '{name}'?", xalign=0)
        label.set_wrap(True)
        box.append(label)

        button_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        button_box.set_halign(Gtk.Align.END)
        cancel_button = Gtk.Button(label="Cancel")
        replace_button = Gtk.Button(label="Replace")
        replace_button.add_css_class("destructive-action")
        cancel_button.connect("clicked", lambda *_args: window.close())
        replace_button.connect(
            "clicked",
            self._on_replace_research_set_confirmed,
            window,
            parent,
            name,
        )
        button_box.append(cancel_button)
        button_box.append(replace_button)
        box.append(button_box)

        window.set_child(box)
        window.present()

    def _on_replace_research_set_confirmed(
        self,
        _button: Gtk.Button,
        confirm_window: Gtk.Window,
        save_window: Gtk.Window,
        name: str,
    ) -> None:
        self._save_research_set(name, replace=True)
        confirm_window.close()
        save_window.close()

    def _save_research_set(self, name: str, *, replace: bool) -> None:
        try:
            research_set = self.client.library.save_research_set(
                name,
                self.client.cache,
                replace=replace,
            )
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
            self._set_status(f"Unable to save Research Set: {exc}")
            return
        self._set_active_research_set(research_set)
        OpenLawLensWindow._refresh_research_sets_menu(self)
        self._set_status(
            f"Saved Research Set '{research_set.name}' with {research_set.item_count} Research Cache item(s)."
        )

    def _on_open_research_set(
        self,
        _action: Gio.SimpleAction,
        _parameter: GLib.Variant | None,
    ) -> None:
        self._refresh_research_sets_menu()
        if self._research_sets_menu_button is not None:
            self._research_sets_menu_button.popup()

    def _build_research_set_row(
        self,
        research_set: ResearchSet,
        popover: Gtk.Popover | None = None,
    ) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.set_selectable(False)
        row.set_activatable(False)
        row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row_box.set_margin_top(2)
        row_box.set_margin_bottom(2)
        row_box.set_margin_start(4)
        row_box.set_margin_end(4)

        name_button = Gtk.Button(label=research_set.name)
        name_button.add_css_class("flat")
        name_button.set_halign(Gtk.Align.FILL)
        name_button.set_hexpand(True)
        name_button.set_tooltip_text("Open Research Set")
        child = name_button.get_child()
        if isinstance(child, Gtk.Label):
            child.set_xalign(0)
            child.set_wrap(True)
        name_button.connect(
            "clicked",
            lambda button, set_id=research_set.set_id, row_popover=popover: (
                OpenLawLensWindow._on_load_research_set_clicked(
                    self,
                    button,
                    set_id,
                    row_popover,
                )
            ),
        )
        row_box.append(name_button)

        rename_button = Gtk.Button(icon_name="document-edit-symbolic")
        rename_button.add_css_class("flat")
        rename_button.add_css_class("case-row-icon-button")
        rename_button.set_tooltip_text("Rename Research Set")
        rename_button.connect(
            "clicked", lambda *_: self._show_rename_research_set(research_set, popover)
        )
        row_box.append(rename_button)

        delete_button = Gtk.Button(icon_name="user-trash-symbolic")
        delete_button.add_css_class("flat")
        delete_button.add_css_class("case-row-icon-button")
        delete_button.set_tooltip_text("Delete Research Set")
        delete_button.connect(
            "clicked",
            lambda button, set_id=research_set.set_id, row_popover=popover: (
                OpenLawLensWindow._on_delete_research_set_clicked(
                    self,
                    button,
                    set_id,
                    row_popover,
                )
            ),
        )
        row_box.append(delete_button)

        row.set_child(row_box)
        return row

    def _show_rename_research_set(
        self, research_set: ResearchSet,
        popover: Gtk.Popover | None,
    ) -> None:
        if popover is not None:
            popover.popdown()

        def confirm(_button: Gtk.Button, window: Gtk.Window, entry: Gtk.Entry) -> None:
            try:
                name = self.client.library.rename_research_set(research_set.set_id, entry.get_text())
            except (ValueError, OSError, sqlite3.Error) as exc:
                entry.set_icon_from_icon_name(Gtk.EntryIconPosition.SECONDARY, "dialog-error-symbolic")
                entry.set_icon_tooltip_text(Gtk.EntryIconPosition.SECONDARY, str(exc))
                self._set_status(str(exc))
                return
            window.close()
            self._refresh_research_sets_menu()
            if self._active_research_set_id == research_set.set_id:
                self._active_research_set_name = name
                self._refresh_research_set_label()
            try:
                self.client.cache.rename_active_research_set(research_set.set_id, name)
            except OSError as exc:
                self._set_status(f"Set renamed, but its active cache label could not be saved: {exc}")
                return
            self._set_status(f"Renamed Research Set to '{name}'.")

        self._show_research_set_name_dialog("Rename", research_set.name, confirm)

    def _on_load_research_set_clicked(
        self,
        _button: Gtk.Button,
        set_id: int,
        popover: Gtk.Popover | None = None,
    ) -> None:
        capture_position = getattr(self, "_capture_current_reader_position", None)
        if capture_position is not None:
            capture_position()
        try:
            research_set = self.client.library.load_research_set_into_cache(set_id, self.client.cache)
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
            self._set_status(f"Unable to open Research Set: {exc}")
            return
        self._research_cache_generation += 1
        self._reset_reader()
        self._set_active_research_set(research_set)
        self._set_sidebar_authorities(
            self.client.cached_clusters(),
            self.client.cached_statutes(),
            self.client.cached_rules(),
            select_first=True,
        )
        self._refresh_case_suggestion_index_async(force=True)
        if popover is not None:
            popover.popdown()
        self._set_status(
            f"Opened Research Set '{research_set.name}' with {research_set.item_count} Research Cache item(s)."
        )

    def _on_delete_research_set_clicked(
        self,
        _button: Gtk.Button,
        set_id: int,
        popover: Gtk.Popover | None = None,
    ) -> None:
        if not self.client.library.delete_research_set(set_id):
            self._set_status("Research Set was not found.")
            return
        self._set_status("Deleted Research Set.")
        if self._active_research_set_id == set_id:
            self._set_active_research_set(None)
        self._refresh_research_sets_menu()
        if popover is not None:
            popover.popdown()
            if self._research_sets_menu_button is not None:
                self._research_sets_menu_button.popup()

    def _on_open_official_search(
        self,
        _action: Gio.SimpleAction,
        _parameter: GLib.Variant | None,
    ) -> None:
        query = self._official_search_query()
        if not query.strip():
            self._set_status("Enter or select a case before searching for official text.")
            return
        self._show_external_lookup_window(query)

    def _official_search_query(self) -> str:
        cluster = self._selected_cluster
        if cluster is not None:
            citation = cluster_citation_line(cluster)
            formatted = format_official_california_citation(cluster)
            query = formatted.plain_text if formatted is not None else f"{cluster_short_title(cluster)} {citation}"
            return query.strip()
        entry_text = self.citation_entry.get_text().strip()
        if entry_text:
            return entry_text
        return self._last_lookup_text.strip()

    def _external_search_urls(self, query: str) -> list[tuple[str, str]]:
        encoded = quote_plus(query)
        return [("Google Scholar Case Law", GOOGLE_SCHOLAR_CASE_SEARCH_TEMPLATE.format(query=encoded))]

    def _launch_external_url(self, url: str) -> bool:
        try:
            Gio.AppInfo.launch_default_for_uri(url, None)
        except GLib.Error as exc:
            self._set_status(f"Could not open browser: {exc.message}")
            return False
        return True

    def _show_external_lookup_window(
        self,
        query: str,
        *,
        initial_source_url: str = "",
        clipboard_recovery: bool = False,
        case_name_hint: str = "",
    ) -> None:
        clean_query = re.sub(r"\s+", " ", query).strip()
        if not clean_query:
            return
        if self._external_lookup_window is not None:
            self._close_external_lookup_window()
        window = Gtk.Window(
            title="Complete in Google Scholar" if clipboard_recovery else "Find Paginated Copy"
        )
        window.set_transient_for(self)
        window.set_modal(False)
        window.set_default_size(520, 360 if clipboard_recovery else 300)
        window.connect("close-request", self._on_external_lookup_closed)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)

        heading = Gtk.Label(label=clean_query, xalign=0)
        heading.set_wrap(True)
        heading.add_css_class("heading")
        box.append(heading)

        if clipboard_recovery:
            expected_citation = normalize_official_citation(clean_query) or clean_query
            explanation = Gtk.Label(
                label=(
                    "Open Law Lens could not complete the automatic Google Scholar lookup. "
                    "The citation has been copied so you can finish in your browser."
                ),
                xalign=0,
            )
            explanation.set_wrap(True)
            box.append(explanation)

            copy_button = Gtk.Button(label="Copy Citation")
            copy_button.connect(
                "clicked",
                self._on_scholar_recovery_copy_clicked,
                expected_citation,
            )
            box.append(copy_button)

            browser_url = initial_source_url.strip() or GOOGLE_SCHOLAR_CASE_LAW_HOME_URL
            browser_button = Gtk.Button(label="Open Google Scholar Case Law")
            browser_button.add_css_class("suggested-action")
            browser_button.connect(
                "clicked",
                self._on_external_lookup_button_clicked,
                browser_url,
            )
            box.append(browser_button)

            instructions = Gtk.Label(
                label=(
                    "1. Paste the citation into Scholar and open the matching case.\n"
                    "2. Click in the opinion, press Ctrl+A, then Ctrl+C.\n"
                    "3. Return here and import the copied opinion."
                ),
                xalign=0,
            )
            instructions.set_wrap(True)
            instructions.set_selectable(True)
            box.append(instructions)

            feedback = Gtk.Label(label="", xalign=0)
            feedback.set_wrap(True)
            box.append(feedback)

            import_button = Gtk.Button(label="Import Copied Opinion")
            import_button.connect(
                "clicked",
                self._on_scholar_recovery_import_clicked,
                window,
                expected_citation,
                case_name_hint,
                initial_source_url.strip() or build_scholar_search_url(expected_citation),
                feedback,
            )
            box.append(import_button)
        else:
            import_button = Gtk.Button(label="Import Official Text")
            import_button.connect(
                "clicked",
                self._on_external_lookup_import_clicked,
            )
            box.append(import_button)

        window.set_child(box)
        self._external_lookup_window = window
        self._external_lookup_query = clean_query
        window.present()
        if clipboard_recovery:
            self._copy_scholar_recovery_citation(expected_citation)

    def _on_external_lookup_closed(self, _window: Gtk.Window) -> bool:
        self._external_lookup_window = None
        self._external_lookup_query = ""
        self._external_lookup_source_entry = None
        return False

    def _close_external_lookup_window(self) -> None:
        window = self._external_lookup_window
        self._external_lookup_window = None
        if window is not None:
            window.close()

    def _on_external_lookup_button_clicked(self, _button: Gtk.Button, url: str) -> None:
        if self._launch_external_url(url):
            self._set_status("Opened Google Scholar case search in browser.")

    def _copy_scholar_recovery_citation(self, citation: str) -> bool:
        display = Gdk.Display.get_default()
        if display is None:
            self._set_status("Could not access clipboard. Use Copy Citation to try again.")
            return False
        display.get_clipboard().set(citation)
        self._set_status(f"Copied {citation}. Open Google Scholar Case Law to continue.")
        return True

    def _on_scholar_recovery_copy_clicked(
        self,
        _button: Gtk.Button,
        citation: str,
    ) -> None:
        self._copy_scholar_recovery_citation(citation)

    def _on_scholar_recovery_import_clicked(
        self,
        button: Gtk.Button,
        window: Gtk.Window,
        expected_citation: str,
        case_name_hint: str,
        source_url: str,
        feedback: Gtk.Label,
    ) -> None:
        display = Gdk.Display.get_default()
        if display is None:
            feedback.set_text("Open Law Lens could not access the clipboard.")
            self._set_status("Could not access clipboard.")
            return
        button.set_sensitive(False)
        feedback.set_text("Reading copied opinion...")
        display.get_clipboard().read_text_async(
            None,
            self._on_scholar_recovery_clipboard_read,
            (button, window, expected_citation, case_name_hint, source_url, feedback),
        )

    def _on_scholar_recovery_clipboard_read(
        self,
        clipboard: Gdk.Clipboard,
        result: Gio.AsyncResult,
        user_data: tuple[Gtk.Button, Gtk.Window, str, str, str, Gtk.Label],
    ) -> None:
        button, window, expected_citation, case_name_hint, source_url, feedback = user_data
        if window is not self._external_lookup_window:
            return
        button.set_sensitive(True)
        try:
            clipboard_text = clipboard.read_text_finish(result) or ""
        except GLib.Error as exc:
            feedback.set_text(f"Could not read the clipboard: {exc.message}")
            self._set_status("Could not read copied opinion from clipboard.")
            return
        self._import_scholar_clipboard_text(
            clipboard_text,
            expected_citation=expected_citation,
            case_name_hint=case_name_hint,
            source_url=source_url,
            feedback=feedback,
        )

    def _import_scholar_clipboard_text(
        self,
        clipboard_text: str,
        *,
        expected_citation: str,
        case_name_hint: str,
        source_url: str,
        feedback: Gtk.Label,
    ) -> bool:
        pasted_text = clipboard_text.strip()
        if not pasted_text:
            feedback.set_text("The clipboard is empty. Copy the full Scholar opinion page.")
            self._set_status("Clipboard import not saved: the clipboard is empty.")
            return False
        if re.fullmatch(r"https?://\S+", pasted_text, flags=re.IGNORECASE):
            feedback.set_text("The clipboard contains a URL. Copy the full opinion page instead.")
            self._set_status("Clipboard import not saved: copy the opinion text, not its URL.")
            return False
        if re.sub(r"\s+", " ", pasted_text).casefold() == expected_citation.casefold():
            feedback.set_text(
                "The clipboard still contains only the citation. Copy the full Scholar opinion page."
            )
            self._set_status("Clipboard import not saved: the opinion page was not copied.")
            return False

        imported_text = clean_imported_opinion_text(pasted_text)
        if not imported_text:
            feedback.set_text("The copied page did not contain readable opinion text.")
            self._set_status("Clipboard import not saved: copied text was empty after cleanup.")
            return False
        try:
            official_citation = validated_import_official_citation(
                expected_citation,
                imported_text,
            )
        except ValueError:
            feedback.set_text(
                f"The copied opinion does not match {expected_citation}. Copy the matching case."
            )
            self._set_status("Clipboard import not saved: the copied case did not match.")
            return False

        case_name = (
            imported_case_name_from_text(imported_text)
            or case_name_hint.strip()
            or expected_citation
        )
        if not self._save_imported_official_text(
            case_name=case_name,
            official_citation=official_citation,
            imported_text=imported_text,
            source_url=source_url,
            failure_prefix="Clipboard import not saved",
            success_status=(
                "Imported copied Scholar opinion, saved to Library, and added to Research Cache."
            ),
        ):
            feedback.set_text(
                "The copied page could not be imported. Check the status message for details."
            )
            return False
        feedback.set_text("Imported copied Scholar opinion.")
        self._close_external_lookup_window()
        return True

    def _on_external_lookup_import_clicked(self, _button: Gtk.Button) -> None:
        self._on_import_official_text(None, None)

    def _on_external_lookup_fetch_clicked(self, _button: Gtk.Button, source_entry: Gtk.Entry) -> None:
        self._on_import_official_text(
            None,
            None,
            initial_source_url=source_entry.get_text().strip(),
            fetch_on_present=True,
        )

    def _browser_recovery_failure_message(self, outcome: str) -> str:
        return {
            "not_found": "Google Scholar recovery found no matching official reporter copy.",
            "blocked": "Google Scholar showed a verification challenge; recovery stopped without interacting with it.",
            "failed": "Zen Companion recovery could not run. The current baseline is retained.",
            "rejected": "The copied Scholar opinion failed validation and was not saved.",
            "busy": "Another Scholar recovery is already running.",
            "cancelled": "The Scholar recovery was cancelled.",
        }.get(outcome, "Zen Companion stopped without an official reporter copy.")

    def _start_browser_recovery(
        self,
        query: str,
        *,
        expected_citation: str,
        cluster_id: str = "",
        case_name: str = "",
        existing_cluster: dict[str, Any] | None = None,
        filing_year: str = "",
        transient_notice: bool = False,
        can_view_current: bool = True,
        cache_generation: int | None = None,
    ) -> None:
        clean_query = re.sub(r"\s+", " ", query or "").strip()
        if self._browser_recovery_running:
            if not self._browser_recovery_is_current():
                self._set_reader_busy(False)
                self._set_status("The previous Scholar recovery is still stopping.")
            return
        if existing_cluster is not None:
            if is_known_unpublished(existing_cluster) or cluster_id_from_cluster(existing_cluster) != cluster_id:
                self._set_reader_busy(False)
                return
            existing_cluster = dict(existing_cluster)
        self._browser_recovery_reader_generation = self._case_load_generation
        if not clean_query and not expected_citation.strip():
            self._set_status("No search query available for browser recovery.")
            return
        if not clean_query:
            clean_query = expected_citation.strip()
        self._browser_recovery_running = True
        self._browser_recovery_query = clean_query
        self._browser_recovery_citation = expected_citation.strip()
        self._browser_recovery_case_name = case_name.strip()
        self._browser_recovery_transient_notice = transient_notice
        self._browser_recovery_can_view_current = can_view_current
        self._browser_recovery_cache_generation = (
            self._research_cache_generation if cache_generation is None else cache_generation
        )
        self._browser_recovery_cancel_requested = False
        self._update_find_paginated_copy_button()
        self._set_reader_busy(True, "Finding Scholar case")
        self._set_browser_recovery_cancel_visible(True)
        if self._browser_recovery_cancel_button is not None:
            self._browser_recovery_cancel_button.set_sensitive(True)
        self._set_status("Recovering official pagination through Google Scholar...")
        thread = self._update_thread(
            target=self._browser_recovery_worker,
            args=(clean_query, expected_citation, cluster_id, case_name, existing_cluster, filing_year),
            daemon=True,
        )
        thread.start()

    def _browser_recovery_worker(
        self,
        query: str,
        expected_citation: str,
        cluster_id: str,
        case_name: str,
        existing_cluster: dict[str, Any] | None,
        filing_year: str,
    ) -> None:
        last_step = "Preparing recovery"

        def progress(stage: str, elapsed: float | None) -> None:
            nonlocal last_step
            last_step = stage
            self._browser_recovery_progress(stage, elapsed)

        try:
            service = recover_official_copy(
                self.client,
                query=query,
                citation=expected_citation,
                cluster_id=cluster_id,
                case_name=case_name,
                existing_cluster=existing_cluster,
                filing_year=filing_year,
                progress=progress,
                cancelled=self._browser_recovery_cancelled,
            )
        except Exception as exc:  # noqa: BLE001 - never leak into the worker thread
            # Report the code location, not exception payloads (which may contain
            # clipboard text, query parameters, or private filesystem paths).
            tb = exc.__traceback__
            location = ""
            while tb is not None:
                code = tb.tb_frame.f_code
                if str(tb.tb_frame.f_globals.get("__name__", "")).startswith("open_law_lens."):
                    location = f" at {Path(code.co_filename).name}:{tb.tb_lineno} ({code.co_name})"
                tb = tb.tb_next
            detail = f"{last_step}: {type(exc).__name__}{location}\nCode: unexpected_error"
            GLib.idle_add(self._finish_browser_recovery_unexpected_error, detail)
            return
        GLib.idle_add(self._finish_browser_recovery, service)

    def _browser_recovery_is_current(self) -> bool:
        return self._browser_recovery_reader_generation == self._case_load_generation and (
            self._browser_recovery_cache_generation == self._research_cache_generation
        )

    def _browser_recovery_progress(self, stage: str, elapsed: float | None) -> None:
        def update() -> bool:
            if self._browser_recovery_running and self._browser_recovery_is_current():
                self._update_browser_recovery_stage(stage, elapsed)
            return False

        GLib.idle_add(update)

    def _update_browser_recovery_stage(self, stage: str, elapsed: float | None) -> None:
        text = stage if elapsed is None else f"{stage} — {elapsed:.0f}s"
        if self._reader_busy_label is not None:
            self._reader_busy_label.set_text(text)
        return False

    def _set_browser_recovery_cancel_visible(self, visible: bool) -> None:
        if self._browser_recovery_cancel_button is not None:
            self._browser_recovery_cancel_button.set_visible(visible)

    def _on_browser_recovery_cancel_clicked(self, _button: Gtk.Button) -> None:
        self._browser_recovery_cancel_requested = True
        if self._reader_busy_label is not None:
            self._reader_busy_label.set_text("Cancelling Scholar recovery...")

    def _browser_recovery_cancelled(self) -> bool:
        return self._browser_recovery_cancel_requested or not self._browser_recovery_is_current()

    def _finish_browser_recovery(self, service: Any) -> bool:
        current = self._browser_recovery_is_current()
        self._browser_recovery_running = False
        self._browser_recovery_cancel_requested = False
        self._find_paginated_manual_retry = False
        transient_notice = self._browser_recovery_transient_notice
        self._browser_recovery_transient_notice = False
        self._browser_recovery_cache_generation = None
        self._update_find_paginated_copy_button()
        self._set_browser_recovery_cancel_visible(False)
        if not current:
            return False
        self._set_reader_busy(False)
        imported = getattr(service, "imported", None)
        if getattr(service, "authority", None) is not None and imported is not None:
            self._refresh_after_scholar_import(imported)
            return False
        reason = getattr(service, "reason", "") or self._browser_recovery_failure_message(
            getattr(service, "outcome", "failed")
        )
        self._set_status(reason)
        outcome = str(getattr(service, "outcome", "failed") or "failed")
        if transient_notice and outcome not in (OUTCOME_BUSY, OUTCOME_CANCELLED):
            title, message = recovery_presentation(
                outcome, str(getattr(service, "reason_code", "") or ""),
                reason=getattr(service, "reason", ""), stage=getattr(service, "stage", ""),
            )
            self._show_recovery_notice(
                title,
                message,
                can_view_current=getattr(self, "_browser_recovery_can_view_current", True),
            )
        else:
            self._republish_reader_baseline()
        return False

    def _finish_browser_recovery_unexpected_error(self, message: str) -> bool:
        current = self._browser_recovery_is_current()
        self._browser_recovery_running = False
        self._browser_recovery_cancel_requested = False
        self._update_find_paginated_copy_button()
        self._set_browser_recovery_cancel_visible(False)
        if not current:
            return False
        self._set_reader_busy(False)
        self._set_status(f"Scholar recovery failed: {message}")
        self._show_recovery_notice(
            "Scholar Recovery Failed",
            message,
            can_view_current=getattr(self, "_browser_recovery_can_view_current", True),
        )
        return False

    @reader_continuation
    def _refresh_after_scholar_import(self, imported: Any) -> None:
        self._update_browser_recovery_stage("Refreshing reader", None)
        if not getattr(imported, "eligible", True):
            self._set_status("Imported Scholar text did not provide official reporter pagination.")
            self._show_official_pagination_not_found_notice(can_view_current=True)
            return
        cluster_id = imported.cluster_id
        self._refresh_case_suggestion_index_async(force=True)
        self._set_sidebar_clusters(self.client.cached_clusters(), select_cluster_id=cluster_id,
                                   suppress_selection_lookup=True)
        cluster = self.client.cache.read_cached_cluster(cluster_id)
        if cluster is not None:
            generation = self._begin_case_load(cluster)
            thread = self._update_thread(
                target=self._case_worker,
                args=(cluster, generation, self._research_cache_generation),
                daemon=True,
            )
            thread.start()
        self._set_status("Imported Scholar official reporter text, saved to Library, and added to Research Cache.")

    def _update_find_paginated_copy_button(self) -> None:
        button = self.reader_find_paginated_button
        if button is None:
            return
        cluster = self._reader_display_cluster or self._selected_cluster
        status = str((cluster or {}).get("precedential_status") or (cluster or {}).get("status") or "").casefold()
        published = bool(
            status not in {"unpublished", "non-precedential", "nonprecedential"}
            and (
                status == "published"
                or self._reader_pagination_mode == READER_PAGINATION_SLIP
                or (cluster and official_citation_parts_from_cluster(cluster) is not None)
            )
        )
        visible = bool(
            cluster
            and published
            and self._reader_text.strip()
            and not self._reader_has_official_pagination
        )
        button.set_visible(visible)
        button.set_sensitive(visible and not self._browser_recovery_running)

    def _on_find_paginated_copy_clicked(self, _button: Gtk.Button) -> None:
        cluster = self._reader_display_cluster or self._selected_cluster
        if cluster is None or is_known_unpublished(cluster):
            self._set_status("No published case is selected.")
            return
        citation = official_citation_from_cluster(cluster)
        self._start_browser_recovery(
            citation or cluster_short_title(cluster),
            expected_citation=citation,
            cluster_id=cluster_id_from_cluster(cluster),
            existing_cluster=cluster,
            transient_notice=True,
            cache_generation=self._research_cache_generation,
        )

    def _show_official_pagination_not_found_notice(self, *, can_view_current: bool) -> None:
        self._show_recovery_notice(
            OFFICIAL_PAGINATION_NOT_FOUND_TITLE,
            OFFICIAL_PAGINATION_NOT_FOUND_ONLY_MESSAGE,
            can_view_current=can_view_current,
        )

    def _republish_reader_baseline(self) -> None:
        if outline := getattr(self, '_reader_outline', None):
            outline.rebind()
        payload = self._last_case_payload
        if payload is not None and self._case_load_is_current(payload.generation, payload.cluster_id):
            self._publish_reader_authority(payload)

    def _show_recovery_notice(
        self, title: str, message: str, *, can_view_current: bool = True
    ) -> None:
        if can_view_current:
            # Continue offering the baseline reader whenever it is available.
            message = (
                message + " " + OFFICIAL_PAGINATION_BASELINE_OFFER_MESSAGE
            ).strip()
        window = Gtk.Window(title=title)
        window.set_transient_for(self)
        window.set_modal(True)
        window.set_default_size(460, 160)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(16)
        box.set_margin_bottom(16)
        box.set_margin_start(16)
        box.set_margin_end(16)

        heading = Gtk.Label(label=title, xalign=0)
        heading.add_css_class("heading")
        box.append(heading)

        label = Gtk.Label(label=message, xalign=0)
        label.set_wrap(True)
        label.set_selectable(True)
        box.append(label)

        ok_button = Gtk.Button(label="OK")
        ok_button.set_halign(Gtk.Align.END)
        ok_button.connect("clicked", lambda _button: window.close())
        box.append(ok_button)

        window.set_child(box)
        # A selectable label must not take focus and select text on open.
        window.set_focus(ok_button)
        if can_view_current:
            generation = self._case_load_generation

            def resume_baseline(_window: Gtk.Window) -> bool:
                if generation == self._case_load_generation:
                    self._republish_reader_baseline()
                return False

            window.connect('close-request', resume_baseline)
        window.present()

    def _default_import_case_name(self) -> str:
        if self._selected_cluster is not None:
            title = cluster_short_title(self._selected_cluster)
            citation = normalize_official_citation(title)
            return "" if citation and citation == title else title
        return imported_case_name_from_text(self._official_search_query())

    def _default_import_official_citation(self) -> str:
        cluster = self._selected_cluster
        if cluster is not None:
            formatted = format_official_california_citation(cluster)
            if formatted is not None:
                citation = normalize_official_citation(formatted.plain_text)
                if citation:
                    return citation
            citation = normalize_official_citation(cluster_citation_line(cluster))
            if citation:
                return citation
        return normalize_official_citation(self._official_search_query())

    def _on_import_official_text(
        self,
        _action: Gio.SimpleAction | None,
        _parameter: GLib.Variant | None,
        *,
        initial_source_url: str = "",
        fetch_on_present: bool = False,
        fetch_error_fallback_query: str = "",
    ) -> bool:
        default_citation = self._default_import_official_citation()
        if not default_citation:
            self._set_status("Select a case or enter an official reporter citation before importing.")
            return False
        window = Gtk.Window(title="Import Official Text")
        window.set_transient_for(self)
        window.set_modal(True)
        window.set_default_size(720, 560)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)

        case_name_entry = Gtk.Entry()
        case_name_entry.set_placeholder_text("Case name")
        case_name_entry.set_text(self._default_import_case_name())
        box.append(case_name_entry)

        citation_entry = Gtk.Entry()
        citation_entry.set_placeholder_text("Official citation")
        citation_entry.set_text(default_citation)
        box.append(citation_entry)

        text_buffer = Gtk.TextBuffer()

        source_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        source_entry = Gtk.Entry()
        source_entry.set_hexpand(True)
        source_entry.set_placeholder_text("Source URL")
        source_entry.set_text(initial_source_url)
        source_row.append(source_entry)
        fetch_button = Gtk.Button(label="Fetch URL")
        fetch_button.connect(
            "clicked",
            self._on_import_fetch_url_clicked,
            window,
            case_name_entry,
            citation_entry,
            source_entry,
            text_buffer,
        )
        source_row.append(fetch_button)
        box.append(source_row)

        text_view = Gtk.TextView(buffer=text_buffer)
        text_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        text_view.set_left_margin(8)
        text_view.set_right_margin(8)
        text_view.set_top_margin(8)
        text_view.set_bottom_margin(8)
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        scroller.set_child(text_view)
        box.append(scroller)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        cancel_button = Gtk.Button(label="Cancel")
        cancel_button.connect("clicked", lambda _button: window.close())
        buttons.append(cancel_button)
        import_button = Gtk.Button(label="Import")
        import_button.connect(
            "clicked",
            self._on_import_official_text_confirmed,
            window,
            case_name_entry,
            citation_entry,
            source_entry,
            text_buffer,
        )
        buttons.append(import_button)
        box.append(buttons)

        window.set_child(box)
        window.present()
        if fetch_on_present:
            self._on_import_fetch_url_clicked(
                fetch_button,
                window,
                case_name_entry,
                citation_entry,
                source_entry,
                text_buffer,
                fetch_error_fallback_query,
            )
        return True

    def _on_import_fetch_url_clicked(
        self,
        button: Gtk.Button,
        window: Gtk.Window,
        case_name_entry: Gtk.Entry,
        citation_entry: Gtk.Entry,
        source_entry: Gtk.Entry,
        text_buffer: Gtk.TextBuffer,
        fetch_error_fallback_query: str = "",
    ) -> None:
        url = source_entry.get_text().strip()
        button.set_sensitive(False)
        self._set_status("Fetching URL...")
        thread = self._update_thread(
            target=self._import_fetch_url_worker,
            args=(
                url,
                button,
                window,
                case_name_entry,
                citation_entry,
                source_entry,
                text_buffer,
                fetch_error_fallback_query,
            ),
            daemon=True,
        )
        thread.start()

    def _import_fetch_url_worker(
        self,
        url: str,
        button: Gtk.Button,
        window: Gtk.Window,
        case_name_entry: Gtk.Entry,
        citation_entry: Gtk.Entry,
        source_entry: Gtk.Entry,
        text_buffer: Gtk.TextBuffer,
        fetch_error_fallback_query: str,
    ) -> None:
        try:
            webpage = extract_webpage_text(url)
        except RuntimeError as exc:
            GLib.idle_add(
                self._finish_import_fetch_url_error,
                button,
                window,
                str(exc),
                fetch_error_fallback_query,
                url,
            )
            return
        GLib.idle_add(
            self._finish_import_fetch_url,
            webpage,
            button,
            case_name_entry,
            citation_entry,
            source_entry,
            text_buffer,
        )

    def _finish_import_fetch_url_error(
        self,
        button: Gtk.Button,
        window: Gtk.Window,
        message: str,
        fallback_query: str = "",
        fallback_source_url: str = "",
    ) -> bool:
        button.set_sensitive(True)
        if fallback_query.strip():
            self._set_reader_busy(False)
            self._set_status("Scholar result needs manual review. Paste or choose a case URL.")
            self._show_external_lookup_window(
                fallback_query,
                initial_source_url=fallback_source_url,
            )
            window.close()
        else:
            self._set_reader_busy(False)
            self._set_status(message)
        return False

    def _finish_import_fetch_url(
        self,
        webpage: ExtractedWebpage,
        button: Gtk.Button,
        case_name_entry: Gtk.Entry,
        citation_entry: Gtk.Entry,
        source_entry: Gtk.Entry,
        text_buffer: Gtk.TextBuffer,
    ) -> bool:
        button.set_sensitive(True)
        source_entry.set_text(webpage.url)
        cleaned_text = clean_imported_opinion_text(webpage.text) or webpage.text
        text_buffer.set_text(cleaned_text)
        case_source = "\n".join(part for part in (webpage.title, cleaned_text) if part)
        if not case_name_entry.get_text().strip():
            case_name_entry.set_text(imported_case_name_from_text(case_source))
        if not normalize_official_citation(citation_entry.get_text()):
            citation_entry.set_text(normalize_official_citation(case_source))
        self._set_status("Fetched URL text. Review it, then import.")
        return False

    def _on_import_official_text_confirmed(
        self,
        _button: Gtk.Button,
        window: Gtk.Window,
        case_name_entry: Gtk.Entry,
        citation_entry: Gtk.Entry,
        source_entry: Gtk.Entry,
        text_buffer: Gtk.TextBuffer,
    ) -> None:
        start = text_buffer.get_start_iter()
        end = text_buffer.get_end_iter()
        pasted_text = text_buffer.get_text(start, end, True).strip()
        if not pasted_text:
            self._set_status("Paste official text before importing.")
            return
        imported_text = clean_imported_opinion_text(pasted_text)
        if not imported_text:
            self._set_status("Imported text was empty after cleanup.")
            return
        official_citation = (
            normalize_official_citation(citation_entry.get_text())
            or normalize_official_citation(pasted_text)
            or self._default_import_official_citation()
        )
        case_name = case_name_entry.get_text().strip() or imported_case_name_from_text(pasted_text)
        if not self._save_imported_official_text(
            case_name=case_name,
            official_citation=official_citation,
            imported_text=pasted_text,
            source_url=source_entry.get_text().strip(),
            failure_prefix="Import not saved",
            success_status="Imported official reporter text, saved to Library, and added to Research Cache.",
        ):
            return
        self._close_external_lookup_window()
        window.close()

    def _save_imported_official_text(
        self,
        *,
        case_name: str,
        official_citation: str,
        imported_text: str,
        source_url: str,
        failure_prefix: str,
        success_status: str,
    ) -> bool:
        try:
            saved = persist_official_opinion(
                self.client,
                case_name=case_name,
                official_citation=official_citation,
                imported_text=imported_text,
                source_url=source_url,
                existing_cluster=self._selected_cluster,
            )
        except ValueError as exc:
            self._set_status(f"{failure_prefix}: {exc}")
            return False
        cluster = saved.cluster
        display = saved.display
        cluster_id = cluster_id_from_cluster(cluster)
        self._set_sidebar_clusters(self.client.cached_clusters(), select_cluster_id=cluster_id,
                                   suppress_selection_lookup=True)
        self._refresh_case_suggestion_index_async(force=True)
        generation = self._begin_case_load(cluster)
        self._update_thread(
            target=self._prepare_imported_case_render,
            args=(cluster, display, saved.opinion, generation), daemon=True,
        ).start()
        self._set_status(success_status)
        return True

    def _prepare_imported_case_render(self, cluster: dict[str, Any], display: DisplayText,
                                      opinion: dict[str, Any], generation: int) -> None:
        self._stage_case(
            cluster, [display], generation=generation, cache_generation=-1,
            displayed_opinion_ids=(str(opinion.get('id') or ''),), opinion_source='Library',
            source_url=str(opinion.get('source_url') or ''),
            source_provider=displayed_case_source_provider(cluster, [opinion]),
        )

    def _on_lookup_clicked(self, _widget: Gtk.Widget) -> None:
        entry_text = self.citation_entry.get_text().strip()
        if not entry_text:
            self._set_status("Enter a citation.")
            return
        if is_unqualified_statute_reference(entry_text):
            self._set_status('Specify the California code as well as the section number.')
            return
        citation = self._lookup_text_from_entry(entry_text)
        case_number = normalize_case_number(citation)
        if case_number and citation.strip().casefold() == case_number.casefold():
            self._start_case_number_lookup(case_number)
            return
        if parse_statute_citation(citation) is not None:
            self._start_statute_lookup(citation)
            return
        if parse_rule_citation(citation) is not None:
            self._start_rule_lookup(citation)
            return
        self._start_lookup(
            citation,
            case_name_hint=imported_case_name_from_text(entry_text),
        )

    def _start_case_number_lookup(self, case_number: str) -> None:
        clean_case_number = normalize_case_number(case_number)
        if not clean_case_number:
            self._set_status("Enter a California appellate case number.")
            return
        OpenLawLensWindow._begin_reader_change(self)
        self._case_load_generation += 1
        self._clear_reader_citation_links()
        clear_position_key = getattr(self, "_clear_reader_position_key", None)
        if clear_position_key is not None:
            clear_position_key()
        self._last_lookup_text = clean_case_number
        self._pending_auto_scholar_cluster_id = ""
        self._pending_auto_scholar_query = ""
        self._hide_case_completion()
        self._reader_text = ''
        self._set_status(f"Looking up case number {clean_case_number}...")
        self._set_reader_header("")
        self._set_reader_busy(True, "Looking up case number...")
        self.reader_buffer.set_text("Loading...")
        cache_generation = self._research_cache_generation
        generation = self._case_load_generation
        thread = self._update_thread(
            target=self._case_number_lookup_worker,
            args=(clean_case_number, generation, cache_generation),
            daemon=True,
        )
        thread.start()

    def _case_number_lookup_worker(
        self,
        case_number: str,
        generation: int,
        cache_generation: int,
    ) -> None:
        def current() -> bool:
            return (generation == self._case_load_generation
                    and cache_generation == self._research_cache_generation)

        try:
            page = self.client.search_cases(case_number, page_size=1)
            if not current():
                return
            if page.results:
                result = page.results[0]
                cluster = self.client.fetch_url(
                    f"/api/rest/v4/clusters/{result.cluster_id}/",
                    kind="clusters", still_current=current,
                )
                cluster = {**cluster, "docket_number": case_number}
                GLib.idle_add(
                    self._finish_case_number_cluster_lookup,
                    cluster,
                    case_number,
                    cache_generation,
                    generation,
                )
                return
            slip = self.client.fetch_slip_opinion(case_number, still_current=current)
            cluster = {
                "id": f"slip-{case_number}",
                "case_name": case_number,
                "case_name_short": case_number,
                "precedential_status": "Published",
                "docket": {"docket_number": case_number},
            }
            cluster.update(slip_metadata_from_display(slip.display))
            GLib.idle_add(
                self._finish_case_number_direct_slip_lookup,
                cluster,
                slip.display,
                slip.source_url,
                slip.case_number,
                cache_generation,
                generation,
            )
        except (CourtListenerError, SlipOpinionError, ValueError, OSError) as exc:
            message = f'Unable to open {case_number}: {exc}'
            GLib.idle_add(lambda: self._apply_error(message) if current() else False)

    @reader_continuation
    def _finish_case_number_direct_slip_lookup(
        self,
        cluster: dict[str, Any],
        display: DisplayText,
        source_url: str,
        case_number: str,
        cache_generation: int,
        generation: int,
    ) -> bool:
        if generation != self._case_load_generation or cache_generation != self._research_cache_generation:
            return False
        generation = self._begin_case_load(cluster)
        self._update_thread(target=lambda: self._stage_case(
            cluster, [display], generation=generation, cache_generation=cache_generation,
            opinion_source='California Courts', source_provider=SOURCE_PROVIDER_CALIFORNIA_COURTS,
            pagination_mode=READER_PAGINATION_SLIP, slip_source_url=source_url, slip_case_number=case_number,
        ), daemon=True).start()
        return False

    @reader_continuation
    def _finish_case_number_cluster_lookup(
        self,
        cluster: dict[str, Any],
        case_number: str,
        cache_generation: int,
        generation: int,
    ) -> bool:
        if generation != self._case_load_generation or cache_generation != self._research_cache_generation:
            return False
        clean_case_number = normalize_case_number(case_number) or case_number
        if clean_case_number:
            cluster = {**cluster, "docket_number": clean_case_number}
        cluster_id = self.client.cache.upsert_cluster(cluster) or cluster_id_from_cluster(cluster)
        self._set_sidebar_clusters(
            self.client.cached_clusters(),
            select_cluster_id=cluster_id,
            select_first=True,
            suppress_selection_lookup=True,
        )
        self._set_status(f"Opened case number {case_number}.")
        self._refresh_case_suggestion_index_async(force=True)
        generation = self._begin_case_load(cluster)
        thread = self._update_thread(
            target=self._case_worker,
            args=(cluster, generation, cache_generation, True),
            daemon=True,
        )
        thread.start()
        return False

    def _start_statute_lookup(self, citation: str) -> None:
        OpenLawLensWindow._begin_reader_change(self)
        self._case_load_generation += 1
        generation = self._case_load_generation
        self._clear_reader_citation_links()
        clear_position_key = getattr(self, "_clear_reader_position_key", None)
        if clear_position_key is not None:
            clear_position_key()
        self._last_lookup_text = citation.strip()
        self._pending_auto_scholar_cluster_id = ""
        self._pending_auto_scholar_query = ""
        self._hide_case_completion()
        self._set_status(f"Looking up {citation}...")
        self._set_reader_header("")
        self._reader_text = ''
        self._set_reader_busy(True, "Looking up statute...")
        self.reader_buffer.set_text("Loading...")
        cache_generation = self._research_cache_generation
        self._start_background_worker(
            lambda: self.client.lookup_statute(citation, populate_research_cache=False),
            on_success=lambda statute: self._apply_statute_lookup_result(
                statute,
                cache_generation,
            ) if generation == self._case_load_generation else False,
            on_error=lambda exc: self._apply_error(str(exc)) if generation == self._case_load_generation else False,
            handled_exceptions=(LegInfoError, ValueError),
        )

    def _open_cached_statute(self, statute: dict[str, Any]) -> None:
        citation = str(statute.get("citation") or "").strip()
        if not citation:
            return
        self._last_lookup_text = citation
        self._pending_auto_scholar_cluster_id = ""
        self._pending_auto_scholar_query = ""
        self._hide_case_completion()
        self._open_statute_in_reader(statute)

    @reader_continuation
    def _apply_statute_lookup_result(
        self,
        statute: dict[str, Any],
        cache_generation: int | None = None,
    ) -> bool:
        if cache_generation is not None and cache_generation != self._research_cache_generation:
            return False
        statute_id = self.client.cache.upsert_statute(statute) or str(
            statute.get("statute_id") or ""
        ).strip()
        self._set_sidebar_authorities(
            self.client.cached_clusters(),
            self.client.cached_statutes(),
            self.client.cached_rules(),
            select_statute_id=statute_id,
            suppress_selection_lookup=True,
        )
        self._refresh_case_suggestion_index_async(force=True)
        self._open_statute_in_reader(statute)
        source = self.client.last_lookup_source or "Live source"
        self._set_status(f"{source}: opened {statute.get('citation') or statute_id}.")
        return False

    def _start_rule_lookup(self, citation: str) -> None:
        OpenLawLensWindow._begin_reader_change(self)
        self._case_load_generation += 1
        generation = self._case_load_generation
        self._clear_reader_citation_links()
        clear_position_key = getattr(self, "_clear_reader_position_key", None)
        if clear_position_key is not None:
            clear_position_key()
        self._last_lookup_text = citation.strip()
        self._pending_auto_scholar_cluster_id = ""
        self._pending_auto_scholar_query = ""
        self._hide_case_completion()
        self._set_status(f"Looking up {citation}...")
        self._set_reader_header("")
        self._reader_text = ''
        self._set_reader_busy(True, "Looking up rule...")
        self.reader_buffer.set_text("Loading...")
        cache_generation = self._research_cache_generation
        self._start_background_worker(
            lambda: self.client.lookup_rule(citation, populate_research_cache=False),
            on_success=lambda rule: self._apply_rule_lookup_result(rule, cache_generation)
                if generation == self._case_load_generation else False,
            on_error=lambda exc: self._apply_error(str(exc)) if generation == self._case_load_generation else False,
            handled_exceptions=(CaliforniaRulesError, ValueError),
        )

    def _open_cached_rule(self, rule: dict[str, Any]) -> None:
        citation = str(rule.get("citation") or "").strip()
        if not citation:
            return
        self._last_lookup_text = citation
        self._pending_auto_scholar_cluster_id = ""
        self._pending_auto_scholar_query = ""
        self._hide_case_completion()
        self._open_rule_in_reader(rule)

    def _open_agent_answer(self, answer_entry: dict[str, Any]) -> None:
        answer_id = str(answer_entry.get("answer_id") or "").strip()
        if not answer_id:
            return
        answer = self.client.cache.read_agent_answer(answer_id)
        if not isinstance(answer, dict):
            self._set_status("Saved answer was not found in Research Cache.")
            return
        OpenLawLensWindow._display_agent_answer(self, answer_id, answer, answer_entry)

    def _display_agent_answer(self, answer_id: str, answer: dict[str, Any], answer_entry: dict[str, Any]) -> None:
        # A visit is not a verified local edition or a new reader-only fallback.
        origin = None if getattr(self, '_dispatching_history', False) else getattr(self, '_reader_authority_view', None)
        OpenLawLensWindow._begin_reader_change(self)
        set_position_key = getattr(self, "_set_reader_position_key", None)
        if set_position_key is not None:
            set_position_key("agent_answer", answer_id)
        masthead = saved_answer_reader_masthead(answer, answer_entry)
        title = masthead.title
        text = str(answer.get("text") or "").strip()
        self._selected_cluster = None
        self._selected_statute = None
        self._selected_rule = None
        self._selected_agent_answer = answer
        self._selected_prior_brief = None
        self._reader_has_official_pagination = False
        self._reader_pagination_mode = READER_PAGINATION_NONE
        self._reader_slip_source_url = ""
        self._reader_slip_case_number = ""
        self._reader_page_markers = []
        self._set_reader_busy(False)
        self._set_reader_header(title, None, None, masthead.metadata)
        self._set_reader_text(text, kind='answer', apply_markdown=True)
        if hasattr(self, '_history'):
            self._commit_reader(('agent_answer', answer_id), SavedAnswer(answer, answer_entry))
        self._set_status(f"Loaded saved answer: {title}")
        if answer.get('mode') == AGENT_MODE_AUTHORITY:
            self._prepare_saved_authority_links(text, answer.get('authority_qa'), origin)

    def _prepare_saved_authority_links(self, text: str, payload: Any,
                                       origin: AuthorityReaderPayload | None) -> None:
        generation = self._case_load_generation

        def worker() -> None:
            try:
                qa = AuthorityQA.from_payload(payload)
                if qa is None:
                    raise ValueError('the saved source or quote metadata is invalid')
                view, reader_only = self._saved_authority_view(qa.source, origin)
                plan = OpenLawLensWindow._validate_saved_authority_qa(text, qa, view.authority)
            except (LookupError, ValueError, OSError, sqlite3.Error) as exc:
                GLib.idle_add(self._saved_authority_links_unavailable, generation, str(exc))
                return
            GLib.idle_add(self._apply_saved_authority_links, generation, plan, reader_only)

        self._update_thread(target=worker, daemon=True).start()

    @staticmethod
    def _validate_saved_authority_qa(text: str, qa: AuthorityQA, source: AuthoritySource) -> PreparedAnswer:
        plan = prepare_answer(text, AGENT_MODE_AUTHORITY, [],
                              _AgentAnswerTextFormatter().format_authority,
                              OpenLawLensWindow._external_url_links, source)
        if plan.authority_qa != qa:
            # Older v1 saves recorded literal multi-word matches only. Require
            # exact equality under that contract too; never trust partial ranges.
            legacy = prepare_answer(text, AGENT_MODE_AUTHORITY, [],
                                    _AgentAnswerTextFormatter().format_authority,
                                    OpenLawLensWindow._external_url_links, source,
                                    legacy_authority_quotes=True)
            if legacy.authority_qa != qa:
                raise ValueError('the saved quote ranges could not be verified')
        return plan

    def _saved_authority_links_unavailable(self, generation: int, reason: str) -> bool:
        if generation == self._case_load_generation:
            self._show_toast(f'Quote links unavailable: {reason}.', error=True)
        return False

    def _apply_saved_authority_links(self, generation: int, plan: PreparedAnswer,
                                    origin: AuthorityReaderPayload | None) -> bool:
        if generation != self._case_load_generation:
            return False
        if smart_quote_display_text(plan.text) != self._reader_text:
            self._saved_authority_links_unavailable(generation, 'the saved answer display changed')
            return False
        self._reader_saved_authority_origin = origin
        # Citation links in the shared reader coexist; exact quote hits take precedence.
        styles = iter(s for s in plan.styles if s.kind in {'quote', 'quote-mark'})

        def apply_batch() -> bool:
            if generation != self._case_load_generation:
                return False
            deadline = time.monotonic() + .004
            for _ in range(READER_RENDER_TAG_CHUNK_SIZE):
                style = next(styles, None)
                if style is None:
                    return False
                if style.kind == 'quote-mark':
                    tag = self._quote_mark_tag(self.reader_buffer)
                else:
                    tag = self.reader_buffer.create_tag(None, foreground_rgba=self._resolve_agent_quote_color(),
                                                        weight=Pango.Weight.BOLD)
                    self._reader_citation_link_tags.append(tag)
                    self._reader_saved_authority_links[tag] = style.target
                self.reader_buffer.apply_tag(tag, self.reader_buffer.get_iter_at_offset(style.start),
                                             self.reader_buffer.get_iter_at_offset(style.end))
                if time.monotonic() >= deadline:
                    break
            return True

        GLib.idle_add(apply_batch)
        return False

    def _open_saved_authority_quote(self, anchor: AuthorityQuoteAnchor) -> None:
        answer = self._selected_agent_answer
        if not answer:
            return
        generation = self._case_load_generation
        request = self._saved_authority_jump_request = object()
        origin = self._reader_saved_authority_origin
        text = str(answer.get('text') or '').strip()
        payload = answer.get('authority_qa')

        def worker() -> None:
            try:
                qa = AuthorityQA.from_payload(payload)
                if qa is None:
                    raise ValueError('the saved quote metadata is invalid')
                view, _reader_only = self._saved_authority_view(qa.source, origin)
                plan = OpenLawLensWindow._validate_saved_authority_qa(text, qa, view.authority)
                if plan.authority_qa is None or anchor not in plan.authority_qa.anchors:
                    raise ValueError('the quote no longer matches the saved authority')
            except (LookupError, ValueError, OSError, sqlite3.Error) as exc:
                GLib.idle_add(finish, None, str(exc))
                return
            GLib.idle_add(finish, view, '')

        def finish(view: AuthorityReaderPayload | None, reason: str) -> bool:
            if generation == self._case_load_generation and request is self._saved_authority_jump_request:
                if view is None:
                    # Do not keep presenting previously verified links as current.
                    for tag in self._reader_saved_authority_links:
                        self.reader_buffer.remove_tag(tag, self.reader_buffer.get_start_iter(),
                                                      self.reader_buffer.get_end_iter())
                    self._reader_saved_authority_links.clear()
                    self.reader_buffer.remove_tag(self._quote_mark_tag(self.reader_buffer),
                                                  *self.reader_buffer.get_bounds())
                    self._saved_authority_links_unavailable(generation, reason)
                else:
                    self._jump_to_authority_quote(view, anchor)
            return False

        self._update_thread(target=worker, daemon=True).start()

    def _saved_authority_view(self, identity: AuthorityIdentity, origin: AuthorityReaderPayload | None
                              ) -> tuple[AuthorityReaderPayload, AuthorityReaderPayload | None]:
        try:
            return self._local_authority_view(identity), None
        except LookupError:
            # A transient original may exist only in the reader. Do not retain
            # a fallback for sources that were actually available on disk.
            if origin is not None and origin.authority is not None and origin.authority.identity == identity:
                return origin, origin
            raise

    def _local_authority_view(self, identity: AuthorityIdentity) -> AuthorityReaderPayload:
        """Rebuild the identified edition only. Never route a saved quote through lookup."""
        kind, authority_id = identity.kind, identity.authority_id
        if kind in DOCUMENT_LABELS:
            # _saved_authority_view may still verify the exact open snapshot.
            raise LookupError('open the original document before reopening this answer')
        cache, library = self.client.cache, self.client.library
        if kind in {'statute', 'rule'}:
            read = cache.read_cached_statute if kind == 'statute' else cache.read_cached_rule
            data = read(authority_id)
            view = build_enactment_authority(kind, data) if data else None
        else:
            cluster = library.read_cluster(authority_id, touch_access=False) or cache.read_cached_cluster(authority_id)
            if not cluster or cluster_id_from_cluster(cluster) != authority_id:
                raise LookupError('the original case is not available locally')
            if identity.edition.endswith(':' + READER_PAGINATION_SLIP):
                slip = self._cached_slip_opinion_for_cluster(cluster)
                if slip is None:
                    raise LookupError('the original slip opinion is not available locally')
                view = build_case_reader_payload(
                    cluster, [slip.display], pagination_mode=READER_PAGINATION_SLIP,
                    source_provider=SOURCE_PROVIDER_CALIFORNIA_COURTS, source_url=slip.source_url,
                    slip_case_number=slip.case_number,
                )
            else:
                attached = set(library.read_case_opinion_ids(authority_id, touch_access=False))
                entry = cache.read_case_index().get(authority_id)
                ids = entry.get('opinion_ids') if isinstance(entry, dict) else None
                if isinstance(ids, list):
                    attached.update(str(i) for i in ids)
                urls = cluster.get('sub_opinions')
                if isinstance(urls, list):
                    attached.update(resource_id_from_url(url) for url in urls if isinstance(url, str))
                opinions, displays = [], []
                for opinion_id in identity.opinion_ids:
                    if not opinion_id:
                        raise LookupError('a displayed opinion has no local identifier')
                    opinion = library.read_opinion(opinion_id, touch_access=False)
                    display = library.read_opinion_display(opinion_id) if opinion else None
                    if opinion is None:
                        opinion = cache.read_resource('opinions', opinion_id)
                    if not isinstance(opinion, dict) or str(opinion.get('id') or '') != opinion_id:
                        raise LookupError('a displayed opinion is not available locally')
                    owner = str(opinion.get('cluster_id') or resource_id_from_url(str(opinion.get('cluster') or '')))
                    if (owner and owner != authority_id) or (not owner and opinion_id not in attached):
                        raise ValueError('an opinion is not associated with the saved case')
                    opinions.append(opinion)
                    displays.append(display if display is not None else opinion_display_text(opinion))
                view = build_case_reader_payload(
                    cluster, displays, displayed_opinion_ids=identity.opinion_ids,
                    source_provider=displayed_case_source_provider(cluster, opinions),
                    source_url=next((str(o['source_url']) for o in opinions if o.get('source_url')), ''),
                )
        if view is None or view.authority is None:
            raise LookupError('the original source is not available locally')
        if view.authority.identity != identity:
            raise ValueError('the local source has changed since this answer was saved')
        return view

    @reader_continuation
    def _apply_rule_lookup_result(
        self,
        rule: dict[str, Any],
        cache_generation: int | None = None,
    ) -> bool:
        if cache_generation is not None and cache_generation != self._research_cache_generation:
            return False
        rule_id = self.client.cache.upsert_rule(rule) or str(rule.get("rule_id") or "").strip()
        self._set_sidebar_authorities(
            self.client.cached_clusters(),
            self.client.cached_statutes(),
            self.client.cached_rules(),
            select_rule_id=rule_id,
            suppress_selection_lookup=True,
        )
        self._refresh_case_suggestion_index_async(force=True)
        self._open_rule_in_reader(rule)
        source = self.client.last_lookup_source or "Live source"
        self._set_status(f"{source}: opened {rule.get('citation') or rule_id}.")
        return False

    def _start_lookup(
        self,
        citation: str,
        *,
        link: CitedCaseLink | None = None,
        populate_research_cache: bool = True,
        case_name_hint: str = "",
    ) -> None:
        case_number = normalize_case_number(citation)
        if case_number and citation.strip().casefold() == case_number.casefold():
            self._start_case_number_lookup(case_number)
            return
        OpenLawLensWindow._begin_reader_change(self)
        clear_position_key = getattr(self, "_clear_reader_position_key", None)
        if clear_position_key is not None:
            clear_position_key()
        lookup_context = self._lookup_context_text(citation, link)
        self._last_lookup_text = lookup_context
        self._active_lookup_case_name_hint = (
            case_name_hint.strip()
            or (link.case_name.strip() if link is not None else "")
            or imported_case_name_from_text(citation)
        )
        self._pending_auto_scholar_cluster_id = ""
        self._pending_auto_scholar_query = ""
        self._hide_case_completion()
        self._set_status(f"Looking up {lookup_context or citation}...")
        self._set_reader_header("")
        self._reader_text = ''
        self._set_reader_busy(True, "Looking up...")
        self.reader_buffer.set_text("Loading...")
        cache_generation = self._research_cache_generation
        self._case_load_generation += 1
        generation = self._case_load_generation
        self._start_background_worker(
            lambda: self._lookup_worker_result(citation, link, cache_generation, populate_research_cache,
                                               reader_generation=generation),
            on_success=lambda payload: self._finish_lookup_worker_result(payload)
            if generation == self._case_load_generation else False,
            on_error=lambda exc: self._apply_error(str(exc))
            if generation == self._case_load_generation else False,
        )

    def _lookup_context_text(self, citation: str, link: CitedCaseLink | None = None) -> str:
        if link is not None:
            return (link.full_text or link.lookup_text).strip()
        return citation.strip()

    def _scholar_lookup_query(self, citation: str, link: CitedCaseLink | None = None) -> str:
        if link is not None and link.lookup_text.strip():
            return link.lookup_text.strip()
        return citation.strip()

    def _set_formatted_clipboard(
        self,
        citation: FormattedCitation,
        failure_message: str,
    ) -> bool:
        display = Gdk.Display.get_default()
        if display is None:
            self._set_status("Could not access clipboard.")
            return False
        html_provider = Gdk.ContentProvider.new_for_bytes(
            "text/html",
            GLib.Bytes.new(citation.html_text.encode("utf-8")),
        )
        # Wayland clients can request either plain-text MIME type explicitly.
        plain = GLib.Bytes.new(citation.plain_text.encode("utf-8"))
        provider = Gdk.ContentProvider.new_union([
            html_provider,
            Gdk.ContentProvider.new_for_bytes("text/plain;charset=utf-8", plain),
            Gdk.ContentProvider.new_for_bytes("text/plain", plain),
        ])
        if not display.get_clipboard().set_content(provider):
            self._set_status(failure_message)
            return False
        return True

    def _copy_formatted_citation(self, citation: FormattedCitation) -> None:
        if not self._set_formatted_clipboard(
            citation,
            "Could not copy official citation.",
        ):
            return
        self._set_status("Official citation copied.")

    def _lookup_worker_result(
        self,
        citation: str,
        link: CitedCaseLink | None = None,
        cache_generation: int = 0,
        populate_research_cache: bool = True,
        *, reader_generation: int | None = None,
    ) -> tuple[Any, ...]:
        identity = None
        try:
            target = self._scholar_lookup_query(citation, link)
            identity = parse_case_identity(re.sub(r"\s+", " ", target).strip())
            if identity is not None and link is not None and link.case_name:
                full = parse_case_identity(re.sub(r"\s+", " ", link.full_text).strip())
                identity = CaseIdentity(identity.citation, link.case_name, full.year if full else "")
            durable = find_durable_case_by_citation(self.client, identity.citation) if identity else None
            if durable is not None:
                result = [{"status": 200, "clusters": [durable.cluster]}]
                self.client.last_lookup_source = "Library"
            else:
                result = self.client.lookup_citation(
                    identity.citation if identity else citation,
                    populate_research_cache=False,
                )
            raw_clusters = self.client.clusters_from_lookup(result)
            matching = [c for c in raw_clusters if identity is None or case_identity_agrees(identity, c)]
            if raw_clusters and not matching:
                return ("error", "The supplied case identity conflicts with the lookup results.")
            if reader_generation is None:
                preferred_clusters = self.client.preferred_lookup_clusters(matching)
            else:
                preferred_clusters = self.client.preferred_lookup_clusters(
                    matching, extract=lambda raw: self._reader_processes.run(
                        Extraction.select(raw), lambda: reader_generation == self._case_load_generation),
                )
            shown_clusters = self._lookup_clusters_for_display(preferred_clusters, link)
            if link is not None and shown_clusters:
                shown_clusters = shown_clusters[:1]
            status = self._lookup_status_text(result, raw_clusters, shown_clusters)
            return (
                "success",
                result,
                shown_clusters,
                status,
                self._lookup_context_text(citation, link),
                cache_generation,
                populate_research_cache,
                identity.citation if identity else "",
                identity.name if identity else "",
                identity.year if identity else "",
            )
        except CourtListenerError as exc:
            if identity is None or not populate_research_cache:
                return ("error", str(exc))
            return ("fallback", identity.citation, cache_generation,
                    isinstance(exc, CourtListenerAuthenticationRequired), identity.name, identity.year)
        except ValueError as exc:
            return ("error", str(exc))

    @reader_continuation
    def _finish_lookup_worker_result(self, payload: tuple[Any, ...]) -> bool:
        kind = str(payload[0] if payload else "")
        if kind == "success":
            return self._apply_lookup_result(*payload[1:])
        if kind == "fallback":
            return self._fallback_lookup_to_scholar(
                str(payload[1]), int(payload[2]), missing_authentication=bool(payload[3]),
                case_name=str(payload[4]), filing_year=str(payload[5]),
            )
        if kind == "error":
            return self._apply_error(str(payload[1] if len(payload) > 1 else "Lookup failed."))
        return False

    def _lookup_clusters_for_display(
        self,
        raw_clusters: list[dict[str, Any]],
        link: CitedCaseLink | None = None,
    ) -> list[dict[str, Any]]:
        clusters = dedupe_case_clusters(raw_clusters)
        if link is None or not link.case_name.strip():
            return clusters
        repaired: list[dict[str, Any]] = []
        for cluster in clusters:
            repaired.append(repair_reporter_only_cluster_name(cluster, link.case_name) or cluster)
        return repaired

    def _fallback_lookup_to_scholar(
        self,
        citation: str,
        cache_generation: int | None = None,
        *,
        missing_authentication: bool = False,
        case_name: str = "",
        filing_year: str = "",
    ) -> bool:
        if cache_generation is not None and cache_generation != self._research_cache_generation:
            return False
        self._set_reader_header("")
        self.reader_buffer.set_text("")
        self._set_reader_busy(True, "Recovering official copy in browser...")
        self._set_status(
            task_prerequisites.MESSAGES[task_prerequisites.Reason.TOKEN]
            if missing_authentication else
            "CourtListener lookup unavailable. Recovering through Google Scholar..."
        )
        self._start_browser_recovery(
            citation,
            expected_citation=citation,
            case_name=case_name,
            filing_year=filing_year,
            transient_notice=True,
            can_view_current=False,
            cache_generation=cache_generation,
        )
        return False

    def _lookup_status_text(
        self,
        result: list[dict[str, Any]],
        raw_clusters: list[dict[str, Any]],
        shown_clusters: list[dict[str, Any]],
    ) -> str:
        source = self.client.last_lookup_source or "Unknown source"
        if not result:
            return f"{source}: no citation found"
        statuses = [str(item.get("status", "")) for item in result if isinstance(item, dict)]
        status_text = self._format_lookup_statuses(statuses)
        if raw_clusters:
            noun = "match" if len(raw_clusters) == 1 else "matches"
            if len(raw_clusters) != len(shown_clusters):
                return (
                    f"{source}: {len(raw_clusters)} {noun}, "
                    f"{len(shown_clusters)} shown, {status_text}"
                )
            return f"{source}: {len(raw_clusters)} {noun}, {status_text}"
        messages = [
            str(item.get("error_message", "")).strip()
            for item in result
            if isinstance(item, dict) and item.get("error_message")
        ]
        message = messages[0] if messages else "no matches"
        return f"{source}: {message}, {status_text}"

    def _format_lookup_statuses(self, statuses: list[str]) -> str:
        labels = {
            "200": "exact match",
            "300": "multiple matches",
            "404": "not found",
        }
        rendered: list[str] = []
        for status in statuses:
            label = labels.get(status)
            rendered.append(f"{status} ({label})" if label else status)
        if not rendered:
            return "status unknown"
        return f"status {', '.join(rendered)}"

    def _load_cached_cases(self) -> None:
        clusters = self.client.cached_clusters()
        statutes = self.client.cached_statutes()
        rules = self.client.cached_rules()
        self._set_sidebar_authorities(clusters, statutes, rules)
        self._refresh_case_suggestion_index_async(force=True)
        count = (
            len(clusters)
            + len(statutes)
            + len(rules)
            + len(self.client.cache.list_agent_answer_entries())
            + len(self.client.cache.list_prior_brief_entries())
        )
        if count:
            self._set_status(f"{count} Research Cache item(s).")
        elif not getattr(self, '_reader_text', ''):
            self._set_reader_header("")

    def _set_sidebar_clusters(
        self,
        clusters: list[dict[str, Any]],
        *,
        select_cluster_id: str = "",
        select_first: bool = False,
        suppress_selection_lookup: bool = False,
    ) -> None:
        self._set_sidebar_authorities(
            clusters,
            self.client.cached_statutes(),
            self.client.cached_rules(),
            select_cluster_id=select_cluster_id,
            select_first=select_first,
            suppress_selection_lookup=suppress_selection_lookup,
        )

    @staticmethod
    def _build_research_cache_row_content(
        title_text: str,
        subtitle_text: str,
        remove_button: Gtk.Button,
    ) -> Gtk.Box:
        row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        row_box.set_margin_top(8)
        row_box.set_margin_bottom(8)
        row_box.set_margin_start(8)
        row_box.set_margin_end(8)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text_box.set_hexpand(True)
        title = Gtk.Label(label=title_text, xalign=0)
        title.set_wrap(True)
        text_box.append(title)
        if subtitle_text:
            subtitle = Gtk.Label(label=subtitle_text, xalign=0)
            subtitle.add_css_class("dim-label")
            subtitle.set_wrap(True)
            text_box.append(subtitle)
        row_box.append(text_box)

        remove_button.add_css_class("flat")
        remove_button.add_css_class("case-row-icon-button")
        remove_button.add_css_class("cache-row-remove-button")
        remove_button.set_valign(Gtk.Align.START)
        row_box.append(remove_button)
        return row_box

    @staticmethod
    def _prior_brief_research_cache_subtitle(entry: dict[str, Any]) -> str:
        return us_long_date(str(entry.get("document_date") or "").strip())

    @staticmethod
    def _build_research_cache_section_header(group: "ResearchCacheGroup", count: int) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.set_selectable(False)
        row.set_activatable(False)
        row.set_focusable(False)
        row.add_css_class("cache-section-header")
        row.add_css_class(group.css_class)
        band = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        heading = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        label = Gtk.Label(label=group.label, xalign=0)
        label.set_hexpand(True)
        label.add_css_class("cache-section-label")
        heading.append(label)
        heading.append(Gtk.Label(label=str(count), xalign=1))
        band.append(heading)
        row.set_child(band)
        row._open_law_lens_cache_section = group.key + "_header"
        row._open_law_lens_cache_count = count
        row._open_law_lens_cache_sort_key = ("", "", "", "", "")
        return row

    def _first_selectable_research_cache_row(self) -> Gtk.ListBoxRow | None:
        index = 0
        while row := self.case_list.get_row_at_index(index):
            if row.get_selectable():
                return row
            index += 1
        return None

    def _set_sidebar_authorities(
        self,
        clusters: list[dict[str, Any]],
        statutes: list[dict[str, Any]],
        rules: list[dict[str, Any]],
        *,
        select_cluster_id: str = "",
        select_statute_id: str = "",
        select_rule_id: str = "",
        select_agent_answer_id: str = "",
        select_first: bool = False,
        suppress_selection_lookup: bool = False,
    ) -> None:
        capture_position = getattr(self, "_capture_current_reader_position", None)
        if capture_position is not None:
            capture_position()
        self._clusters = clusters
        self._statutes = statutes
        self._rules = rules
        self._agent_answers = self.client.cache.list_agent_answer_entries()
        self._refresh_active_research_set_from_cache()
        # Rebuilding rows is not a change of the displayed document.
        while row := self.case_list.get_row_at_index(0):
            self.case_list.remove(row)
        selected_row: Gtk.ListBoxRow | None = None
        case_entries = {
            str(entry.get("cluster_id") or "").strip(): entry
            for entry in self.client.cache.list_case_entries()
        }
        statute_entries = {
            str(entry.get("statute_id") or "").strip(): entry
            for entry in self.client.cache.list_statute_entries()
        }
        rule_entries = {
            str(entry.get("rule_id") or "").strip(): entry
            for entry in self.client.cache.list_rule_entries()
        }
        answer_entries = {
            str(entry.get("answer_id") or "").strip(): entry
            for entry in self._agent_answers
        }
        self._prior_brief_entries = self.client.cache.list_prior_brief_entries()
        for index, cluster in enumerate(clusters):
            row = Gtk.ListBoxRow()
            row.set_selectable(True)
            row.set_activatable(True)
            row.add_css_class("case-cache-row")
            cluster_id = cluster_id_from_cluster(cluster)
            remove_button = Gtk.Button(icon_name="user-trash-symbolic")
            remove_button.set_tooltip_text("Remove from Research Cache")
            remove_button.set_sensitive(bool(cluster_id))
            remove_button.connect("clicked", self._on_remove_cached_case_clicked, cluster_id, cluster)
            title_text, citation_text = self._research_cache_case_row_text(cluster)
            row.set_child(
                self._build_research_cache_row_content(
                    title_text,
                    citation_text,
                    remove_button,
                )
            )
            row._open_law_lens_cluster_index = index
            row._open_law_lens_authority_type = "case"
            row._open_law_lens_authority_id = cluster_id
            row._open_law_lens_cache_section = "authority"
            row._open_law_lens_cache_sort_key = self._research_cache_row_sort_key(
                case_entries.get(cluster_id, {}),
                title_text,
                citation_text,
                "case",
                cluster_id,
            )
            self.case_list.append(row)
            if select_cluster_id and cluster_id_from_cluster(cluster) == select_cluster_id:
                selected_row = row
        for index, statute in enumerate(statutes):
            row = Gtk.ListBoxRow()
            row.set_selectable(True)
            row.set_activatable(True)
            row.add_css_class("case-cache-row")
            statute_id = str(statute.get("statute_id") or "").strip()
            remove_button = Gtk.Button(icon_name="user-trash-symbolic")
            remove_button.set_tooltip_text("Remove from Research Cache")
            remove_button.set_sensitive(bool(statute_id))
            remove_button.connect("clicked", self._on_remove_cached_statute_clicked, statute_id, statute)
            masthead = statute_reader_masthead(statute)
            title_text = masthead.title or "Untitled statute"
            citation_text = masthead.metadata
            row.set_child(
                self._build_research_cache_row_content(
                    title_text,
                    citation_text,
                    remove_button,
                )
            )
            row._open_law_lens_statute_index = index
            row._open_law_lens_authority_type = "statute"
            row._open_law_lens_authority_id = statute_id
            row._open_law_lens_cache_section = "authority"
            row._open_law_lens_cache_sort_key = self._research_cache_row_sort_key(
                statute_entries.get(statute_id, {}),
                title_text,
                citation_text,
                "statute",
                statute_id,
            )
            self.case_list.append(row)
            if select_statute_id and statute_id == select_statute_id:
                selected_row = row
        for index, rule in enumerate(rules):
            row = Gtk.ListBoxRow()
            row.set_selectable(True)
            row.set_activatable(True)
            row.add_css_class("case-cache-row")
            rule_id = str(rule.get("rule_id") or "").strip()
            remove_button = Gtk.Button(icon_name="user-trash-symbolic")
            remove_button.set_tooltip_text("Remove from Research Cache")
            remove_button.set_sensitive(bool(rule_id))
            remove_button.connect("clicked", self._on_remove_cached_rule_clicked, rule_id, rule)
            title_text = str(rule.get("title") or "Untitled rule")
            citation_text = str(rule.get("citation") or "").strip()
            row.set_child(
                self._build_research_cache_row_content(
                    title_text,
                    citation_text,
                    remove_button,
                )
            )
            row._open_law_lens_rule_index = index
            row._open_law_lens_authority_type = "rule"
            row._open_law_lens_authority_id = rule_id
            row._open_law_lens_cache_section = "authority"
            row._open_law_lens_cache_sort_key = self._research_cache_row_sort_key(
                rule_entries.get(rule_id, {}),
                title_text,
                citation_text,
                "rule",
                rule_id,
            )
            self.case_list.append(row)
            if select_rule_id and rule_id == select_rule_id:
                selected_row = row
        for index, entry in enumerate(self._prior_brief_entries):
            row = Gtk.ListBoxRow()
            row.set_selectable(True)
            row.set_activatable(True)
            row.add_css_class("case-cache-row")
            brief_id = str(entry.get("brief_id") or "")
            remove_button = Gtk.Button(icon_name="user-trash-symbolic")
            remove_button.set_tooltip_text("Remove from Research Cache")
            remove_button.connect("clicked", self._on_remove_prior_brief_clicked, brief_id)
            title_text = str(entry.get("title") or "Untitled prior brief")
            subtitle_text = self._prior_brief_research_cache_subtitle(entry)
            row.set_child(
                self._build_research_cache_row_content(
                    title_text,
                    subtitle_text,
                    remove_button,
                )
            )
            row._open_law_lens_prior_brief_index = index
            row._open_law_lens_authority_type = "prior_brief"
            row._open_law_lens_authority_id = brief_id
            row._open_law_lens_cache_section = "prior_brief"
            row._open_law_lens_cache_sort_key = self._research_cache_row_sort_key(
                entry,
                title_text,
                subtitle_text,
                "prior_brief",
                brief_id,
            )
            self.case_list.append(row)

        for index, answer_entry in enumerate(self._agent_answers):
            row = Gtk.ListBoxRow()
            row.set_selectable(True)
            row.set_activatable(True)
            row.add_css_class("case-cache-row")
            answer_id = str(answer_entry.get("answer_id") or "").strip()
            remove_button = Gtk.Button(icon_name="user-trash-symbolic")
            remove_button.set_tooltip_text("Remove from Research Cache")
            remove_button.set_sensitive(bool(answer_id))
            remove_button.connect("clicked", self._on_remove_agent_answer_clicked, answer_id, answer_entry)
            title_text = str(answer_entry.get("title") or "Saved agent answer")
            workflow = (argument_analysis.AnalysisProvenance.from_payload(answer_entry.get("argument_analysis"))
                        or argument_analysis.PrepProvenance.from_payload(answer_entry.get("brief_prep")))
            mode_text = (
                workflow.label if workflow else str(answer_entry.get("subtitle") or "").strip()
                or self._agent_answer_mode_label(str(answer_entry.get("mode") or ""))
            )
            row.set_child(
                self._build_research_cache_row_content(
                    title_text,
                    mode_text,
                    remove_button,
                )
            )
            row._open_law_lens_agent_answer_index = index
            row._open_law_lens_authority_type = "agent_answer"
            row._open_law_lens_authority_id = answer_id
            row._open_law_lens_cache_section = "argument_analysis" if workflow else "agent_answer"
            row._open_law_lens_cache_sort_key = self._research_cache_row_sort_key(
                answer_entries.get(answer_id, {}),
                title_text,
                mode_text,
                "agent_answer",
                answer_id,
            )
            self.case_list.append(row)
            if select_agent_answer_id and answer_id == select_agent_answer_id:
                selected_row = row
        # Count rendered items after upstream deduplication, not raw indices.
        counts = {group.key: 0 for group in RESEARCH_CACHE_GROUPS}
        index = 0
        while row := self.case_list.get_row_at_index(index):
            group = research_cache_group(
                "argument_analysis" if row._open_law_lens_cache_section == "argument_analysis"
                else row._open_law_lens_authority_type
            )
            row._open_law_lens_cache_section = group.key
            row.add_css_class(group.css_class)
            counts[group.key] += 1
            index += 1
        for group in RESEARCH_CACHE_GROUPS:
            if counts[group.key]:
                self.case_list.append(
                    self._build_research_cache_section_header(group, counts[group.key])
                )
        self.case_list.invalidate_sort()
        if selected_row is None and select_first:
            selected_row = self._first_selectable_research_cache_row()
        if selected_row is not None:
            old_suppress = self._suppress_sidebar_selection_lookup
            self._suppress_sidebar_selection_lookup = suppress_selection_lookup
            try:
                self.case_list.select_row(selected_row)
            finally:
                self._suppress_sidebar_selection_lookup = old_suppress
        elif (history := getattr(self, '_history', None)) and history.current and not history.displaced:
            self._select_reader_row(history.current.key, history.current.display)

    def _research_cache_row_sort_key(
        self,
        entry: dict[str, Any],
        title: str,
        citation: str,
        authority_type: str,
        authority_id: str,
    ) -> tuple[str, str, str, str, str]:
        loaded_at = str(entry.get("loaded_at") or entry.get("added_at") or "")
        return (
            loaded_at,
            title.casefold(),
            citation.casefold(),
            authority_type,
            authority_id,
        )

    def _sort_research_cache_rows(
        self,
        row_a: Gtk.ListBoxRow,
        row_b: Gtk.ListBoxRow,
        _user_data: Any = None,
    ) -> int:
        section_order = {
            section: rank * 2 + offset
            for rank, group in enumerate(RESEARCH_CACHE_GROUPS)
            for offset, section in enumerate((group.key + "_header", group.key))
        }
        section_a = section_order.get(getattr(row_a, "_open_law_lens_cache_section", "authority"), 0)
        section_b = section_order.get(getattr(row_b, "_open_law_lens_cache_section", "authority"), 0)
        if section_a != section_b:
            return -1 if section_a < section_b else 1
        key_a = getattr(row_a, "_open_law_lens_cache_sort_key", ("", "", "", "", ""))
        key_b = getattr(row_b, "_open_law_lens_cache_sort_key", ("", "", "", "", ""))
        if key_a[0] != key_b[0]:
            return -1 if key_a[0] > key_b[0] else 1
        if key_a[1:] == key_b[1:]:
            return 0
        return -1 if key_a[1:] < key_b[1:] else 1

    @staticmethod
    def _agent_answer_mode_label(mode: str) -> str:
        if mode == AGENT_MODE_APPEAL:
            return "Issue assessment answer"
        if mode == "case":
            return "Research Cache answer"
        if mode == AGENT_MODE_AUTHORITY:
            return "This Document answer"
        if mode == AGENT_MODE_BRIEF:
            return "Prior Brief answer"
        return "General legal answer"

    def _on_remove_prior_brief_clicked(
        self,
        _button: Gtk.Button,
        brief_id: str,
    ) -> None:
        entry = next(
            (
                item
                for item in self.client.cache.list_prior_brief_entries()
                if str(item.get("brief_id") or "") == brief_id
            ),
            {},
        )
        title = str(entry.get("title") or "Prior brief")
        if not self.client.cache.remove_prior_brief(brief_id):
            self._set_status("Prior brief was not found in Research Cache.")
            return
        OpenLawLensWindow._prune_reader(self, lambda key: key == ('prior_brief', brief_id))
        self._load_cached_cases()
        self._set_status(f"Removed {title} from Research Cache. Brief Library preserved.")

    def _on_remove_cached_case_clicked(
        self,
        _button: Gtk.Button,
        cluster_id: str,
        cluster: dict[str, Any],
    ) -> None:
        if not cluster_id:
            self._set_status("Could not remove case from Research Cache.")
            return
        title = cluster_short_title(cluster)
        if not self.client.cache.remove_case(cluster_id):
            self._set_status("Case was not found in Research Cache.")
            return
        OpenLawLensWindow._prune_reader(self, lambda key: key == ('case', cluster_id))
        self._set_sidebar_clusters(self.client.cached_clusters())
        self._refresh_case_suggestion_index_async(force=True)
        self._set_status(f"Removed {title} from Research Cache. Library preserved.")

    def _on_remove_cached_statute_clicked(
        self,
        _button: Gtk.Button,
        statute_id: str,
        statute: dict[str, Any],
    ) -> None:
        if not statute_id:
            self._set_status("Could not remove statute from Research Cache.")
            return
        title = str(statute.get("title") or statute_id)
        if not self.client.cache.remove_statute(statute_id):
            self._set_status("Statute was not found in Research Cache.")
            return
        OpenLawLensWindow._prune_reader(self, lambda key: key == ('statute', statute_id))
        self._set_sidebar_clusters(self.client.cached_clusters())
        self._refresh_case_suggestion_index_async(force=True)
        self._set_status(f"Removed {title} from Research Cache. Library preserved.")

    def _on_remove_cached_rule_clicked(
        self,
        _button: Gtk.Button,
        rule_id: str,
        rule: dict[str, Any],
    ) -> None:
        if not rule_id:
            self._set_status("Could not remove rule from Research Cache.")
            return
        title = str(rule.get("title") or rule_id)
        if not self.client.cache.remove_rule(rule_id):
            self._set_status("Rule was not found in Research Cache.")
            return
        OpenLawLensWindow._prune_reader(self, lambda key: key == ('rule', rule_id))
        self._set_sidebar_clusters(self.client.cached_clusters())
        self._refresh_case_suggestion_index_async(force=True)
        self._set_status(f"Removed {title} from Research Cache. Library preserved.")

    def _on_remove_agent_answer_clicked(
        self,
        _button: Gtk.Button,
        answer_id: str,
        answer_entry: dict[str, Any],
    ) -> None:
        if not answer_id:
            self._set_status("Could not remove saved answer from Research Cache.")
            return
        title = str(answer_entry.get("title") or "Saved agent answer")
        if not self.client.cache.remove_agent_answer(answer_id):
            self._set_status("Saved answer was not found in Research Cache.")
            return
        OpenLawLensWindow._prune_reader(self, lambda key: key == ('agent_answer', answer_id))
        self._set_sidebar_clusters(self.client.cached_clusters())
        self._set_status(f"Removed {title} from Research Cache. Library preserved.")

    @reader_continuation
    def _apply_lookup_result(
        self,
        _result: list[dict[str, Any]],
        clusters: list[dict[str, Any]],
        status: str,
        citation: str = "",
        cache_generation: int | None = None,
        populate_research_cache: bool = True,
        scholar_query: str | None = None,
        scholar_case_name: str = "",
        scholar_filing_year: str = "",
    ) -> bool:
        if cache_generation is not None and cache_generation != self._research_cache_generation:
            return False
        select_cluster_id = cluster_id_from_cluster(clusters[0]) if clusters else ""
        if not populate_research_cache and not clusters:
            OpenLawLensWindow._new_reader_request(self)
            self._pending_auto_scholar_cluster_id = ""
            self._pending_auto_scholar_query = ""
            self._set_reader_header("")
            self.reader_buffer.set_text(status)
            self._set_reader_busy(False)
            self._set_status(status)
            return False
        if clusters and not populate_research_cache:
            self._pending_auto_scholar_cluster_id = ""
            self._pending_auto_scholar_query = ""
            generation = self._begin_case_load(clusters[0])
            thread = self._update_thread(
                target=self._case_worker,
                args=(clusters[0], generation, -1),
                daemon=True,
            )
            thread.start()
            return False
        if clusters:
            self._pending_auto_scholar_cluster_id = select_cluster_id if len(clusters) == 1 else ""
            self._pending_auto_scholar_query = (
                (scholar_query if scholar_query is not None else citation.strip()) or cluster_short_title(clusters[0])
            )
            upsert_preferred = getattr(
                self.client.cache,
                "upsert_preferred_cluster",
                None,
            )
            if upsert_preferred is None:
                upsert_preferred = self.client.cache.upsert_cluster
            for cluster in clusters:
                upsert_preferred(cluster)
        else:
            self._pending_auto_scholar_cluster_id = ""
            self._pending_auto_scholar_query = ""
        self._set_sidebar_clusters(
            self.client.cached_clusters(),
            select_cluster_id=select_cluster_id,
            select_first=bool(clusters),
        )
        self._set_status(status)
        self._refresh_case_suggestion_index_async(force=True)
        if clusters:
            if self.case_list.get_selected_row() is None:
                first = self._first_selectable_research_cache_row()
                if first:
                    self.case_list.select_row(first)
        else:
            self._set_reader_header("")
            query = scholar_query
            if query is None:
                query = bare_official_citation(citation)
            if query:
                self.reader_buffer.set_text("")
                self._set_reader_busy(True, "Recovering official copy in browser...")
                self._set_status("No CourtListener match shown. Recovering through Google Scholar...")
                self._start_browser_recovery(
                    query,
                    expected_citation=query,
                    cluster_id="",
                    case_name=scholar_case_name,
                    filing_year=scholar_filing_year,
                    transient_notice=True,
                    can_view_current=False,
                    cache_generation=cache_generation,
                )
            else:
                OpenLawLensWindow._new_reader_request(self)
                self._set_reader_busy(False)
                self.reader_buffer.set_text(status)
        return False

    def _apply_error(self, message: str) -> bool:
        OpenLawLensWindow._new_reader_request(self)
        OpenLawLensWindow._publish_reader_authority(self, None)
        self._set_reader_busy(False)
        self._reader_text = ''
        self._pending_quote_target = None
        self._set_status(message)
        self._reader_pagination_mode = READER_PAGINATION_NONE
        self._reader_slip_source_url = ""
        self._reader_slip_case_number = ""
        self._set_reader_header("")
        self.reader_buffer.set_text(message)
        return False

    @staticmethod
    def _research_cache_case_row_text(cluster: dict[str, Any]) -> tuple[str, str]:
        title_text = cluster_short_title(cluster)
        formatted_citation = format_official_california_citation(cluster)
        if formatted_citation is None:
            status = str(cluster.get("precedential_status") or cluster.get("status") or "").strip()
            if status == "Published":
                formatted_citation = format_published_slip_opinion_citation(cluster)
        if formatted_citation is None:
            return title_text, ""
        title_prefix = f"{title_text} "
        citation_text = formatted_citation.plain_text.removeprefix(title_prefix).strip()
        if citation_text == formatted_citation.plain_text and citation_text.startswith(title_text):
            citation_text = citation_text[len(title_text):].strip()
        return title_text, citation_text

    def _on_case_selected(self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if row is None:
            return
        if self._suppress_sidebar_selection_lookup:
            return
        if self._current_case_context_list is not None:
            self._current_case_context_list.unselect_all()
        document_list = getattr(self, "_current_case_document_list", None)
        if document_list is not None:
            document_list.unselect_all()
        authority_type = getattr(row, "_open_law_lens_authority_type", "case")
        if authority_type == "statute":
            index = getattr(row, "_open_law_lens_statute_index", None)
            if not isinstance(index, int) or index < 0 or index >= len(self._statutes):
                return
            self._open_cached_statute(self._statutes[index])
            return
        if authority_type == "rule":
            index = getattr(row, "_open_law_lens_rule_index", None)
            if not isinstance(index, int) or index < 0 or index >= len(self._rules):
                return
            self._open_cached_rule(self._rules[index])
            return
        if authority_type == "agent_answer":
            index = getattr(row, "_open_law_lens_agent_answer_index", None)
            if not isinstance(index, int) or index < 0 or index >= len(self._agent_answers):
                return
            self._open_agent_answer(self._agent_answers[index])
            return
        if authority_type == "prior_brief":
            index = getattr(row, "_open_law_lens_prior_brief_index", None)
            if not isinstance(index, int) or index < 0 or index >= len(self._prior_brief_entries):
                return
            entry = self._prior_brief_entries[index]
            brief_id = str(entry.get("brief_id") or "")
            payload = self.client.cache.read_prior_brief(brief_id)
            if not isinstance(payload, dict):
                self._set_status("Cached prior brief text is unavailable.")
                return
            live = self.prior_briefs.read(brief_id)
            if live is not None:
                self._open_prior_brief(brief_id)
                return
            try:
                brief = PriorBrief.from_json(payload)
            except (TypeError, ValueError):
                self._set_status("Cached prior brief metadata is invalid.")
                return
            self._display_prior_brief(brief, set_status=False)
            self._set_status(f"Loaded {brief.title} from Research Cache.")
            return
        index = getattr(row, "_open_law_lens_cluster_index", None)
        if not isinstance(index, int) or index < 0 or index >= len(self._clusters):
            return
        cluster = self._clusters[index]
        generation = self._begin_case_load(cluster)
        cache_generation = self._research_cache_generation
        thread = self._update_thread(
            target=self._case_worker,
            args=(cluster, generation, cache_generation),
            daemon=True,
        )
        thread.start()

    def _open_statute_in_reader(self, statute: dict[str, Any]) -> None:
        OpenLawLensWindow._begin_reader_change(self)
        set_position_key = getattr(self, "_set_reader_position_key", None)
        if set_position_key is not None:
            set_position_key("statute", str(statute.get("statute_id") or ""))
        self._case_load_generation += 1
        self._selected_cluster = None
        self._selected_statute = statute
        self._selected_rule = None
        self._selected_agent_answer = None
        self._selected_prior_brief = None
        self._reader_has_official_pagination = False
        self._reader_pagination_mode = READER_PAGINATION_NONE
        self._reader_slip_source_url = ""
        self._reader_slip_case_number = ""
        self._clear_reader_citation_links()
        citation_text = str(statute.get("citation") or "").strip()
        masthead = statute_reader_masthead(statute)
        header = masthead.title or "Untitled statute"
        formatted = FormattedCitation(
            plain_text=citation_text,
            html_text=GLib.markup_escape_text(citation_text),
        ) if citation_text else None
        self._set_reader_header(header, formatted, None, masthead.metadata)
        self._set_reader_text(str(statute.get("text") or "No statute text found."), kind='statute',
                              citation_context=CitationContext(california=True,
                                  owning_code=str(statute.get('law_code') or '')))
        OpenLawLensWindow._finish_enactment(self, 'statute', statute)
        self._set_status(f"Loaded {citation_text or header} from Research Cache.")

    def _open_rule_in_reader(self, rule: dict[str, Any]) -> None:
        OpenLawLensWindow._begin_reader_change(self)
        set_position_key = getattr(self, "_set_reader_position_key", None)
        if set_position_key is not None:
            set_position_key("rule", str(rule.get("rule_id") or ""))
        self._case_load_generation += 1
        self._selected_cluster = None
        self._selected_statute = None
        self._selected_rule = rule
        self._selected_agent_answer = None
        self._selected_prior_brief = None
        self._reader_has_official_pagination = False
        self._reader_pagination_mode = READER_PAGINATION_NONE
        self._reader_slip_source_url = ""
        self._reader_slip_case_number = ""
        self._clear_reader_citation_links()
        citation_text = str(rule.get("citation") or "").strip()
        masthead = rule_reader_masthead(rule)
        header = masthead.title or "Untitled rule"
        formatted = FormattedCitation(
            plain_text=citation_text,
            html_text=GLib.markup_escape_text(citation_text),
        ) if citation_text else None
        self._set_reader_header(header, formatted, None, masthead.metadata)
        self._set_reader_text(str(rule.get("text") or "No rule text found."), kind='rule',
                              citation_context=CitationContext(california=True,
                                  official_rule=str(rule.get('rule_number') or '')))
        OpenLawLensWindow._finish_enactment(self, 'rule', rule)
        self._set_status(f"Loaded {citation_text or header} from Research Cache.")

    def _finish_enactment(self, kind: str, data: dict[str, Any]) -> None:
        view = build_enactment_authority(kind, data, rendered=getattr(self, '_reader_text', None))
        OpenLawLensWindow._publish_reader_authority(self, view)
        if hasattr(self, '_history') and str(data.get('text') or '').strip():
            identity = str(data.get(f'{kind}_id') or data.get('citation') or '').strip()
            self._commit_reader((kind, identity), Enactment({k: v for k, v in data.items() if k != 'source_html'}))

    def _begin_case_load(self, cluster: dict[str, Any]) -> int:
        OpenLawLensWindow._begin_reader_change(self)
        set_position_key = getattr(self, "_set_reader_position_key", None)
        if set_position_key is not None:
            set_position_key("case", cluster_id_from_cluster(cluster))
        self._case_load_generation += 1
        generation = self._case_load_generation
        self._selected_cluster = cluster
        self._selected_statute = None
        self._selected_rule = None
        self._selected_agent_answer = None
        self._selected_prior_brief = None
        self._reader_has_official_pagination = False
        self._reader_pagination_mode = READER_PAGINATION_NONE
        self._reader_slip_source_url = ""
        self._reader_slip_case_number = ""
        self._reader_page_markers = []
        formatted = self._case_header_citation(cluster)
        masthead = case_reader_masthead(cluster, formatted)
        self._set_reader_header(
            masthead.title,
            formatted,
            cluster,
            masthead.metadata,
        )
        title = cluster_title(cluster)
        self.reader_buffer.set_text("")
        self._reader_text = ""
        self._clear_reader_citation_links()
        self._set_reader_busy(True, f"Loading {title}...")
        self._set_status(f"Loading {title}...")
        return generation

    def _cached_slip_opinion_for_cluster(self, cluster: dict[str, Any]) -> SlipOpinionResult | None:
        case_number = case_number_from_cluster(cluster)
        if not case_number:
            return None
        payload = self.client.cache.read_slip_opinion_payload(case_number)
        if not isinstance(payload, dict):
            return None
        display = display_from_payload(payload.get("display"))
        if display is None:
            return None
        return SlipOpinionResult(
            case_number=str(payload.get("case_number") or case_number),
            source_url=str(payload.get("source_url") or ""),
            pdf_path=slip_opinion_pdf_path(self.client.cache, case_number),
            display=display,
            date_filed=str(payload.get("date_filed") or cluster.get("date_filed") or ""),
        )

    def _cache_slip_opinion(self, cluster: dict[str, Any], slip: SlipOpinionResult) -> None:
        case_number = slip.case_number or case_number_from_cluster(cluster)
        if not case_number:
            return
        payload = {
            **slip_result_to_payload(slip),
            "source_provider": SOURCE_PROVIDER_CALIFORNIA_COURTS,
        }
        if not payload.get("date_filed") and cluster.get("date_filed"):
            payload["date_filed"] = str(cluster.get("date_filed") or "")
        self.client.cache.write_slip_opinion_payload(
            case_number,
            payload,
            mark_dirty=False,
        )

    def _case_worker(
        self,
        cluster: dict[str, Any],
        generation: int,
        cache_generation: int,
        force_slip_opinion: bool = False,
    ) -> None:
        cluster_id = cluster_id_from_cluster(cluster)
        request = getattr(self, '_reader_request', None)

        def current():
            return generation == self._case_load_generation and request is getattr(self, '_reader_request', None)

        if not current():
            return

        def extract(raw: dict[str, Any]) -> DisplayText:
            try:
                return self._reader_processes.run(Extraction.select(raw), current)
            except (CancelledError, TimeoutError):
                raise
            except Exception as exc:
                raise ValueError('Unable to extract opinion text.') from exc

        def cache_slip(slip: SlipOpinionResult) -> None:
            if current() and cache_generation == self._research_cache_generation:
                OpenLawLensWindow._cache_slip_opinion(self, cluster, slip)

        try:
            # An explicit slip-download request bypasses CourtListener. This is
            # the only path that fetches a slip first.
            if force_slip_opinion:
                def show_progress(message: str) -> bool:
                    if self._case_load_is_current(generation, cluster_id):
                        self._set_reader_busy(True, message)
                    return False

                GLib.idle_add(show_progress, "Downloading slip opinion PDF...")
                try:
                    slip = self.client.fetch_cluster_slip_opinion(
                        cluster,
                        force=True,
                        max_age_days=DEFAULT_SLIP_OPINION_MAX_AGE_DAYS,
                        populate_research_cache=False,
                    )
                except (SlipOpinionError, ValueError, OSError):
                    slip = None
                if slip is not None:
                    cache_slip(slip)
                    GLib.idle_add(show_progress, "Rendering slip opinion...")
                    self._stage_case(
                        cluster, [slip.display], generation=generation, cache_generation=cache_generation,
                        opinion_source='California Courts', source_provider=SOURCE_PROVIDER_CALIFORNIA_COURTS,
                        pagination_mode=READER_PAGINATION_SLIP, slip_source_url=slip.source_url,
                        slip_case_number=slip.case_number,
                    )
                    return

            # CourtListener opinions are always checked before any cached or
            # newly downloaded slip opinion, so newly added reporter pagination
            # supersedes an older slip copy.
            opinions = self.client.fetch_cluster_opinions(
                cluster,
                populate_research_cache=False,
            )
            if not current():
                return
            opinion_source = self.client.last_opinion_source
            pairs = self.client.reader_opinion_displays(opinions, extract=extract)
            if not current():
                return
            reader_opinions = [opinion for opinion, _ in pairs]
            opinion_ids = tuple(
                str(opinion.get("id") or "").strip()
                for opinion in opinions
                if str(opinion.get("id") or "").strip()
            )
            displays = [display for _, display in pairs]
            quality = official_pagination_quality(cluster, displays)
            if not quality.eligible:
                cached_slip = OpenLawLensWindow._cached_slip_opinion_for_cluster(self, cluster)
                if cached_slip is not None:
                    self._stage_case(
                        cluster,
                        [cached_slip.display],
                        generation=generation,
                        cache_generation=cache_generation,
                        opinion_ids=(),
                        opinion_source="Research Cache",
                        source_provider=SOURCE_PROVIDER_CALIFORNIA_COURTS,
                        pagination_mode=READER_PAGINATION_SLIP,
                        slip_source_url=cached_slip.source_url,
                        slip_case_number=cached_slip.case_number,
                    )
                    return
                try:
                    slip = self.client.fetch_cluster_slip_opinion(
                        cluster,
                        force=False,
                        max_age_days=DEFAULT_SLIP_OPINION_MAX_AGE_DAYS,
                        populate_research_cache=False,
                    )
                except (SlipOpinionError, ValueError, OSError):
                    slip = None
                if slip is not None:
                    cache_slip(slip)
                    self._stage_case(
                        cluster,
                        [slip.display],
                        generation=generation,
                        cache_generation=cache_generation,
                        opinion_ids=(),
                        opinion_source="California Courts",
                        source_provider=SOURCE_PROVIDER_CALIFORNIA_COURTS,
                        pagination_mode=READER_PAGINATION_SLIP,
                        slip_source_url=slip.source_url,
                        slip_case_number=slip.case_number,
                    )
                    return
            self._stage_case(
                cluster,
                displays,
                quality=quality,
                generation=generation,
                cache_generation=cache_generation,
                opinion_ids=opinion_ids,
                displayed_opinion_ids=tuple(str(o.get('id') or '').strip() for o in reader_opinions),
                opinion_source=opinion_source,
                source_provider=displayed_case_source_provider(
                    cluster,
                    reader_opinions,
                ),
                source_url=next(
                    (
                        str(opinion.get("source_url") or "")
                        for opinion in reader_opinions
                        if str(opinion.get("source_url") or "").strip()
                    ),
                    "",
                ),
            )
        except CancelledError:
            return
        except (CourtListenerError, ValueError, OSError, sqlite3.Error) as exc:
            if current():
                GLib.idle_add(self._apply_case_error, cluster_id, str(exc), generation)

    def _apply_case_error(self, cluster_id: str, message: str, generation: int = 0) -> bool:
        if generation and not self._case_load_is_current(generation, cluster_id):
            return False
        self._set_reader_busy(False)
        if cluster_id and cluster_id == self._pending_auto_scholar_cluster_id:
            self._pending_auto_scholar_cluster_id = ""
            self._pending_auto_scholar_query = ""
        return self._apply_error(message)

    def _finish_case_quality_status(
        self,
        cluster_id: str,
        eligible: bool,
        reason: str,
        source: str,
        pagination_mode: str = READER_PAGINATION_NONE,
        cache_generation: int | None = None,
        *,
        cluster: dict[str, Any],
    ) -> bool:
        self._reader_has_official_pagination = eligible
        self._reader_pagination_mode = pagination_mode
        pending_query = ""
        if cluster_id and cluster_id == self._pending_auto_scholar_cluster_id:
            pending_query = self._pending_auto_scholar_query
            self._pending_auto_scholar_cluster_id = ""
            self._pending_auto_scholar_query = ""
        if eligible:
            self._set_status(self._official_pagination_status(source))
        elif pending_query and not is_known_unpublished(cluster):
            self._set_status("Recovering official reporter text through Google Scholar...")
            self._start_browser_recovery(
                pending_query,
                expected_citation=official_citation_from_cluster(cluster) or bare_official_citation(pending_query) or "",
                cluster_id=cluster_id,
                existing_cluster=cluster,
                transient_notice=True,
                cache_generation=cache_generation,
            )
        elif pagination_mode == READER_PAGINATION_SLIP:
            self._set_status("Loaded California Courts slip opinion PDF with slip-opinion pagination.")
        elif reason:
            self._set_status(f"Transient view only: {reason} Use Find Official Text or Import Official Text.")
        self._update_reader_clipboard_button()
        update_paginated = getattr(self, "_update_find_paginated_copy_button", None)
        if update_paginated is not None:
            update_paginated()
        return False

    def _official_pagination_status(self, source: str) -> str:
        if source == "Library":
            return "Loaded from Library with official reporter pagination."
        if source == "Fetched":
            return "Saved to Library with official reporter pagination."
        return "Loaded with official reporter pagination."

    def _compose_general_agent_prompt(
        self,
        question: str,
        current_case_export: FactPatternExport | None = None,
        current_case_selected: bool = False,
        current_case_warning: str = "",
    ) -> str:
        return agent_prompts.law_request(
            question, current_case_export, current_case_selected, current_case_warning,
        )

    def _compose_brief_agent_prompt(
        self,
        question: str,
        database_path: Path,
        brief_count: int,
        current_case_export: FactPatternExport | None = None,
        current_case_selected: bool = False,
        current_case_warning: str = "",
    ) -> str:
        return agent_prompts.briefs_request(
            question, database_path, brief_count,
            current_case_export, current_case_selected, current_case_warning,
        )

    @staticmethod
    def _compose_current_case_context(
        current_case_export: FactPatternExport | None,
        selected: bool,
        warning: str = "",
    ) -> str:
        return agent_prompts.current_case_context(current_case_export, selected, warning)

    def _compose_appeal_issue_agent_prompt(
        self,
        issue: str,
        export: FactPatternExport,
    ) -> str:
        return agent_prompts.assessment_request(issue, export)

    def _write_prompt_file(self, prompt: str) -> Path:
        parent = workspace_root() if standalone() else None
        if parent is not None:
            parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        handle = tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            prefix="open-law-lens-agent-",
            dir=parent,
            suffix=".txt",
            delete=False,
        )
        with handle:
            handle.write(prompt)
        return Path(handle.name)

    def _create_agent_workspace(self) -> Path:
        parent = workspace_root()
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix="workspace.", dir=parent))

    def start_appeal_issue_assessment(self, issue: str, fact_pattern_path: Path) -> bool:
        issue = issue.strip()
        if not issue:
            self._set_status("Enter a legal question to assess.")
            return False
        if _AGENT_REQUEST.get() is None:
            return self._begin_agent_request(
                True, lambda: self.start_appeal_issue_assessment(issue, fact_pattern_path), AGENT_PROFILE_ASSESS_ARGUMENT)
        self._agent_last_question = issue
        try:
            workspace = self._create_agent_workspace()
        except OSError as exc:
            self._set_status(f"Unable to create agent workspace: {exc}")
            return False
        self._set_status("Preparing legal question assessment...")
        thread = self._update_thread(
            target=self._agent_worker(self._prepare_appeal_issue_worker),
            args=(issue, fact_pattern_path, workspace),
            daemon=True,
        )
        thread.start()
        return True

    def _prepare_appeal_issue_worker(
        self,
        issue: str,
        fact_pattern_path: Path,
        workspace: Path,
    ) -> None:
        try:
            export = export_fact_pattern(fact_pattern_path, workspace / "fact_pattern")
            prompt_path = self._write_prompt_file(
                self._compose_appeal_issue_agent_prompt(issue, export)
            )
            self._agent_prepare_idle(self._finish_appeal_issue_prepare, prompt_path, workspace)
        except (FactPatternError, OSError, ValueError) as exc:
            self._agent_prepare_idle(self._set_status, f"Unable to prepare fact pattern: {exc}")

    def _finish_appeal_issue_prepare(self, prompt_path: Path, workspace: Path) -> bool:
        self._case_agent_text_sources = []
        self._agent_mode = AGENT_MODE_APPEAL
        self._launch_agent_with_prompt(
            prompt_path,
            workspace,
            AGENT_MODE_APPEAL,
        )
        return False

    def _argument_analysis_busy(self) -> bool:
        if getattr(self, "_agent_active", False):
            message = "Filing review not started. Save any answer and use /exit in Terminal first."
            self._set_composer_error(message)
            self._show_toast(message, error=True)  # Answer polling can refresh the composer status.
            return True
        if (getattr(self, "_agent_request_pending", False)
                or getattr(self, "_agent_answer_working", False)
                or getattr(self, "_agent_answer_finishing", False)
                or getattr(self, "_argument_analysis_dialog", None) is not None):
            # Don't replace the instructions for an already pending filing choice.
            if getattr(self, "_argument_analysis_filing_choice", None) is None:
                self._set_composer_error("Filing review not started. Open Law Lens is busy; try again when ready.")
            return True
        return False

    def _on_argument_analysis_clicked(self, _button: Gtk.Button) -> None:
        if getattr(self, "_argument_analysis_filing_choice", None) is not None:
            self._argument_analysis_choice_slot.child_focus(Gtk.DirectionType.TAB_FORWARD)
            return
        if self._argument_analysis_busy():
            return
        try:
            root = resolve_case_dir(read_current_case(), resolve_links=False)
        except (CurrentCaseError, OSError, UnicodeError):
            if not standalone():
                self._set_composer_error("Select a Current Case before opening Scrutinize Arguments.")
                return
            chooser = Gtk.FileChooserNative.new(
                "Choose the case folder for filing review", self, Gtk.FileChooserAction.SELECT_FOLDER,
                "Choose", "Cancel",
            )
            self._argument_analysis_dialog = chooser
            generation = self._agent_request_generation

            def response(dialog: Gtk.FileChooserNative, result: int) -> None:
                if self._argument_analysis_dialog is not dialog:
                    return
                self._argument_analysis_dialog = None
                folder = dialog.get_file() if result == Gtk.ResponseType.ACCEPT else None
                dialog.destroy()
                if folder is None or self._agent_requests_closed or generation != self._agent_request_generation:
                    return
                path = folder.get_path()
                if path is not None:
                    self._open_argument_analysis_catalog(Path(path))
                else:
                    self._set_composer_error("Choose a local case folder.")

            chooser.connect("response", response)
            chooser.show()
            return
        self._open_argument_analysis_catalog(root)

    def _open_argument_analysis_catalog(self, root: Path) -> None:
        try:
            case = argument_analysis.validate_case_root(root)
        except argument_analysis.AnalysisError as exc:
            self._set_composer_error(str(exc))
            return
        self._agent_request_generation += 1
        # Browsing is local: do not require an installed/authenticated model or
        # a CourtListener token until the attorney asks to analyze a filing.
        request = self._capture_agent_request(TASK_SCRUTINIZE)
        self._scan_argument_analysis_catalog(request, case)

    def _scan_argument_analysis_catalog(self, request: AgentRequest, case: argument_analysis.CaseRoot,
                                        *, allow_ocr: bool = False) -> None:
        self._agent_request_pending = True
        self._show_filing_browser(True)
        self._set_composer_busy(f"Searching for appellate filings in {case.path.name}…")

        def work() -> None:
            workspace = None
            try:
                workspace = self._create_agent_workspace()
                catalog = argument_analysis.discover_catalog(case, workspace, allow_ocr=allow_ocr)
            except (OSError, ValueError) as exc:
                if workspace is not None:
                    shutil.rmtree(workspace, ignore_errors=True)
                message = str(exc) if isinstance(exc, argument_analysis.AnalysisError) else "Could not inspect the case PDFs."
                catalog = None
            else:
                message = ""

            def finish() -> bool:
                if not self._agent_request_current(request):
                    if catalog is not None:
                        shutil.rmtree(workspace, ignore_errors=True)
                    return False
                if catalog is None:
                    self._show_filing_browser(False)
                    self._agent_request_pending = False
                    self._set_composer_error(message)
                else:
                    self._choose_argument_analysis_target(request, case, workspace, catalog)
                return False

            GLib.idle_add(finish)

        self._update_thread(target=work, daemon=True).start()

    def request_argument_analysis(self, kind: str, case_dir: str | Path, *,
                                  legacy_dismissal: bool = False) -> bool:
        """Compatibility for explicitly typed Lens CLI selectors, not the GUI catalog."""
        variant = argument_analysis.VARIANTS.get(kind)
        if variant is None:
            self._set_composer_error("Unknown filing review action.")
            return False
        if self._argument_analysis_busy():
            return False
        if self._has_unsaved_agent_answer():
            self._set_composer_error(
                "Filing review not started. Save the previous answer first, or use Scrutinize Arguments "
                "in the Lens AI panel to explicitly replace it."
            )
            return False
        try:
            case = argument_analysis.validate_case_root(case_dir)
        except argument_analysis.AnalysisError as exc:
            self._set_composer_error(str(exc))
            return False
        accepted = self._begin_agent_request(True, lambda: self._start_argument_analysis_worker(
            case, kind, False, legacy_dismissal), TASK_SCRUTINIZE)
        if accepted:
            self._set_composer_busy(f"Starting {variant.label} for {case.path.name}… "
                                    "Filing and record text may be sent to your model provider.")
        return accepted

    def _has_unsaved_agent_answer(self) -> bool:
        text = self._agent_last_answer_text.strip()
        return bool(text and text != self._agent_saved_answer_text)

    def _start_argument_analysis_worker(self, case: argument_analysis.CaseRoot, kind: str, allow_ocr: bool,
                                        legacy_dismissal: bool = False) -> None:
        self._set_composer_busy(f"Checking filings for {case.path.name}… "
                                "Filing and record text may be sent to your model provider.")
        request = _AGENT_REQUEST.get()

        def work() -> None:
            workspace = None
            try:
                workspace = self._create_agent_workspace()
                discovery = argument_analysis.discover(case, kind, workspace, allow_ocr=allow_ocr,
                                                       legacy_dismissal=legacy_dismissal)
            except (OSError, ValueError) as exc:
                if workspace is not None:
                    shutil.rmtree(workspace, ignore_errors=True)
                message = str(exc) if isinstance(exc, argument_analysis.AnalysisError) else "Could not read the case or create private evidence for filing review."
                self._agent_prepare_idle(self._set_composer_error, message)
                return
            GLib.idle_add(self._choose_argument_analysis_filings, request, case, workspace, discovery)

        self._update_thread(target=self._agent_worker(work), daemon=True).start()

    def _choose_argument_analysis_filings(self, request: AgentRequest, case: argument_analysis.CaseRoot,
                                   workspace: Path, discovery: argument_analysis.Discovery) -> bool:
        if not self._agent_request_current(request):
            shutil.rmtree(workspace, ignore_errors=True)
            return False
        if discovery.kind == "motion":
            self._choose_argument_analysis_target(
                request, case, workspace, argument_analysis.FilingCatalog.for_motion_request(discovery))
            return False
        selected = {role: options[0] for role, options in discovery.choices.items() if len(options) == 1}
        ambiguous = {role: options for role, options in discovery.choices.items() if len(options) > 1}
        if not ambiguous:
            self._stage_argument_analysis(request, case, workspace, discovery, selected)
            return False
        self._set_composer_message(f"Case: {case.path.name} · Choose the operative filings to continue. "
                                   "Filing and record text may be sent to your model provider.")
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        options_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_max_content_height(170)
        scroller.set_propagate_natural_height(True)
        scroller.set_child(options_box)
        panel.append(scroller)
        actions = Gtk.Box(spacing=6, halign=Gtk.Align.END)
        cancel = Gtk.Button(label="Cancel")
        proceed = Gtk.Button(label="Continue")
        proceed.add_css_class("suggested-action")
        proceed.set_sensitive(False)
        actions.append(cancel)
        actions.append(proceed)
        panel.append(actions)
        chosen: dict[str, argument_analysis.Filing] = {}

        def toggled(button: Gtk.CheckButton, role: str, filing: argument_analysis.Filing) -> None:
            if button.get_active():
                chosen[role] = filing
            elif chosen.get(role) == filing:
                chosen.pop(role)
            proceed.set_sensitive(chosen.keys() == ambiguous.keys())

        for role, options in ambiguous.items():
            heading = Gtk.Label(label=argument_analysis.ROLES[role].capitalize(), xalign=0)
            heading.add_css_class("heading")
            options_box.append(heading)
            group = None
            for filing in options:
                path = filing.path.as_posix()
                button = Gtk.CheckButton()
                label = Gtk.Label(label=path, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
                button.set_child(label)
                button.update_property([Gtk.AccessibleProperty.LABEL], [path])
                if group is None:
                    group = button
                else:
                    button.set_group(group)
                button.connect("toggled", toggled, role, filing)
                options_box.append(button)

        def respond(_button: Gtk.Button, start: bool) -> None:
            current = self._argument_analysis_filing_choice
            if current is None or current[1] != workspace:
                return
            if not self._agent_request_current(request):
                self._discard_argument_analysis_filing_choice()
            elif not start:
                self._discard_argument_analysis_filing_choice()
                self._agent_request_pending = False
                self._set_composer_message("Filing review canceled.")
            elif chosen.keys() == ambiguous.keys():
                self._discard_argument_analysis_filing_choice(keep_workspace=True)
                self._stage_argument_analysis(request, case, workspace, discovery, selected | chosen)

        cancel.connect("clicked", respond, False)
        proceed.connect("clicked", respond, True)
        self._argument_analysis_filing_choice = (panel, workspace)
        self._argument_analysis_choice_slot.append(panel)
        self._argument_analysis_choice_slot.set_visible(True)
        self._show_filing_browser(True)
        return False

    def _choose_argument_analysis_target(self, request: AgentRequest, case: argument_analysis.CaseRoot,
                                         workspace: Path, catalog: argument_analysis.FilingCatalog) -> None:
        self._set_composer_message(f"Case: {case.path.name} · " + (catalog.notice or "Choose a filing to analyze."))
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        listing = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        scroller = Gtk.ScrolledWindow(visible=bool(catalog.targets))
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_max_content_height(170)
        scroller.set_propagate_natural_height(True)
        scroller.set_child(listing)
        panel.append(scroller)
        side_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, visible=False)
        side_box.append(Gtk.Label(label="Whose filing is this?", xalign=0))
        side_picker = Gtk.DropDown.new_from_strings(["Choose whose filing", "Mine", "Opposing party’s"])
        side_picker.update_property([Gtk.AccessibleProperty.LABEL], ["Whose filing is this?"])
        side_box.append(side_picker)
        panel.append(side_box)
        context_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, visible=False)
        panel.append(context_box)
        confirm = Gtk.CheckButton(visible=False)
        panel.append(confirm)
        disclosure = Gtk.Label(label="Filing and record text may be sent to your model provider.", xalign=0, wrap=True)
        disclosure.add_css_class("dim-label")
        panel.append(disclosure)
        actions = Gtk.Box(spacing=6, halign=Gtk.Align.END)
        another = Gtk.Button(label="Choose another PDF…")
        another.set_tooltip_text("Check another PDF inside the pinned case folder")
        cancel = Gtk.Button(label="Cancel")
        proceed = Gtk.Button(label="Analyze selected filing", sensitive=False)
        for button in (another, cancel, proceed):
            actions.append(button)
        panel.append(actions)
        selected = None
        contexts = ()
        dropdown = None
        inspecting = False
        group = None

        def target_side() -> str:
            if selected is not None and selected.role == "motion":
                return "opposing"
            return {1: "own", 2: "opposing"}.get(side_picker.get_selected(), "")

        def update_proceed(*_args: object) -> None:
            ready = not inspecting and selected is not None and bool(target_side()) and (
                (selected.role != "motion" or confirm.get_active()) and
                (selected.role != "rb" or (dropdown is not None and 0 < dropdown.get_selected() <= len(contexts)))
            )
            proceed.set_sensitive(ready)
            if ready:
                proceed.add_css_class("suggested-action")
            else:
                proceed.remove_css_class("suggested-action")

        def update_context(*_args: object) -> None:
            nonlocal contexts, dropdown
            while (child := context_box.get_first_child()) is not None:
                context_box.remove(child)
            dropdown = None
            side = target_side()
            contexts = catalog.contexts_for(selected) if selected is not None and side else ()
            needs_opening = selected is not None and selected.role == "rb" and bool(side)
            opening_label = "the opposing party’s opening brief" if side == "own" else "your opening brief"
            context_box.set_visible(bool(contexts) or needs_opening)
            if contexts:
                prompt = f"Compare with {opening_label}" if needs_opening else "No opening brief context"
                if needs_opening:
                    context_box.append(Gtk.Label(label=prompt, xalign=0, wrap=True))
                dropdown = Gtk.DropDown.new_from_strings([
                    "Choose a filed opening brief" if needs_opening else prompt,
                    *(f"{f.filer + ' — ' if f.filer else ''}{f.path.as_posix()}" for f in contexts),
                ])
                dropdown.update_property([Gtk.AccessibleProperty.LABEL], [prompt])
                dropdown.connect("notify::selected", update_proceed)
                context_box.append(dropdown)
            elif needs_opening:
                context_box.append(Gtk.Label(label=f"No verified copy of {opening_label} was found. Choose its PDF to continue.",
                                             xalign=0, wrap=True))
            update_proceed()

        def toggled(button: Gtk.CheckButton, filing: argument_analysis.Filing) -> None:
            nonlocal selected
            if button.get_active():
                selected = filing
            elif selected is filing:
                selected = None
            else:
                return
            motion = selected is not None and selected.role == "motion"
            side_box.set_visible(selected is not None and not motion)
            side_picker.set_selected(0)
            confirm.set_active(False)
            confirm.set_visible(motion)
            if motion:
                confirm.set_label(f"Confirm {selected.filer} is an opposing filer")
            update_context()

        for filing in catalog.targets:
            title = filing.title + (f" — {filing.filer}" if filing.filer else "")
            text = f"{title}\n{filing.path.as_posix()}"
            button = Gtk.CheckButton()
            button.set_child(Gtk.Label(label=text, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR))
            button.update_property([Gtk.AccessibleProperty.LABEL], [text])
            if group is None:
                group = button
            else:
                button.set_group(group)
            button.connect("toggled", toggled, filing)
            listing.append(button)

        def current() -> bool:
            choice = self._argument_analysis_filing_choice
            if choice is None or choice[0] is not panel:
                return False
            if not self._agent_request_current(request):
                self._discard_argument_analysis_filing_choice()
                return False
            return True

        def dismiss(_button: Gtk.Button) -> None:
            if current():
                self._discard_argument_analysis_filing_choice()
                self._agent_request_generation += 1
                self._agent_request_pending = False
                self._set_composer_message("Filing review canceled.")

        def analyze(_button: Gtk.Button) -> None:
            if (not current() or selected is None or not proceed.get_sensitive()
                    or getattr(self, "_argument_analysis_dialog", None) is not None):
                return
            index = dropdown.get_selected() if dropdown is not None else 0
            opening = contexts[index - 1] if 0 < index <= len(contexts) else None
            try:
                discovery, filings = catalog.selection(selected, opening, target_side=target_side())
            except argument_analysis.AnalysisError as exc:
                self._set_composer_error(str(exc))
                return
            result = task_prerequisites.cheap_check(
                research=True, token=request.token, terminal=Vte is not None and self._agent_terminal is not None,
                launcher=AGENT_WRAPPER.is_file(),
            )
            if result.reason is not None:
                self._set_composer_error(result.message)
                return
            filer = selected.filer if selected.role == "motion" else None

            def start() -> None:
                self._discard_argument_analysis_filing_choice(keep_workspace=True)
                self._stage_argument_analysis(request, case, workspace, discovery, filings,
                                              opposing_filer=filer, check_model=not catalog.motion_only)

            if not self._has_unsaved_agent_answer():
                start()
                return
            dialog = Adw.MessageDialog.new(self, "Replace the unsaved answer?",
                                           "Starting a new analysis replaces the previous conversation.")
            dialog.add_response("cancel", "Keep Answer")
            dialog.add_response("start", "Start Analysis")
            dialog.set_default_response("cancel")
            dialog.set_close_response("cancel")
            self._argument_analysis_dialog = dialog

            def response(dialog: Adw.MessageDialog, result: str) -> None:
                if getattr(self, "_argument_analysis_dialog", None) is not dialog:
                    return
                self._argument_analysis_dialog = None
                dialog.destroy()
                if result == "start" and current():
                    start()

            dialog.connect("response", response)
            dialog.present()

        def browse(_button: Gtk.Button) -> None:
            if not current() or getattr(self, "_argument_analysis_dialog", None) is not None:
                return
            chooser = Gtk.FileChooserNative.new("Choose a PDF in this case", self, Gtk.FileChooserAction.OPEN,
                                                "Check PDF", "Cancel")
            chooser.set_current_folder(Gio.File.new_for_path(str(case.path)))
            pdf_filter = Gtk.FileFilter()
            pdf_filter.set_name("PDFs")
            pdf_filter.add_suffix("pdf")
            chooser.add_filter(pdf_filter)
            self._argument_analysis_dialog = chooser

            def response(dialog: Gtk.FileChooserNative, result: int) -> None:
                nonlocal inspecting
                if getattr(self, "_argument_analysis_dialog", None) is not dialog:
                    return
                self._argument_analysis_dialog = None
                file = dialog.get_file() if result == Gtk.ResponseType.ACCEPT else None
                dialog.destroy()
                if file is None or not current():
                    return
                path = file.get_path()
                if not path:
                    self._set_composer_error("Choose a local PDF inside the pinned case folder.")
                    return
                inspecting = True
                for child in (scroller, side_box, context_box, confirm, another, ocr):
                    child.set_sensitive(False)
                update_proceed()
                self._set_composer_busy("Checking the selected PDF’s cover…")

                def work() -> None:
                    filing = None
                    message = ""
                    try:
                        # Cancel can clean the launch workspace without racing this worker.
                        with tempfile.TemporaryDirectory(prefix="lens-filing-check-") as temp:
                            filing = argument_analysis.inspect_filing(case, catalog, Path(path), Path(temp))
                    except (OSError, ValueError) as exc:
                        message = str(exc) if isinstance(exc, argument_analysis.AnalysisError) else "Could not read the selected PDF."

                    def finish() -> bool:
                        nonlocal inspecting
                        if not current():
                            return False
                        if filing is not None:
                            self._discard_argument_analysis_filing_choice(keep_workspace=True)
                            self._choose_argument_analysis_target(request, case, workspace, catalog.with_filing(filing))
                        else:
                            inspecting = False
                            for child in (scroller, side_box, context_box, confirm, another, ocr):
                                child.set_sensitive(True)
                            update_proceed()
                            self._set_composer_error(message)
                        return False

                    GLib.idle_add(finish)

                self._update_thread(target=work, daemon=True).start()

            chooser.connect("response", response)
            chooser.show()

        def scan_with_ocr(_button: Gtk.Button) -> None:
            if current() and not inspecting:
                self._discard_argument_analysis_filing_choice()
                self._scan_argument_analysis_catalog(request, case, allow_ocr=True)

        ocr = Gtk.Button(label="Check scanned PDFs with local OCR", halign=Gtk.Align.START,
                         visible=not catalog.motion_only and not catalog.allow_ocr)
        ocr.add_css_class("flat")
        ocr.set_tooltip_text("Try the provisioned local OCR service on staged copies only")
        ocr.connect("clicked", scan_with_ocr)
        panel.insert_child_after(ocr, disclosure)
        side_picker.connect("notify::selected", update_context)
        confirm.connect("toggled", update_proceed)
        another.connect("clicked", browse)
        cancel.connect("clicked", dismiss)
        proceed.connect("clicked", analyze)
        self._argument_analysis_filing_choice = (panel, workspace)
        self._argument_analysis_choice_slot.append(panel)
        self._argument_analysis_choice_slot.set_visible(True)
        self._show_filing_browser(True)
        (group or another).grab_focus()

    def _discard_argument_analysis_filing_choice(self, *, keep_workspace: bool = False) -> None:
        self._show_filing_browser(False)
        choice = getattr(self, "_argument_analysis_filing_choice", None)
        if choice is None:
            return
        self._argument_analysis_filing_choice = None
        panel, workspace = choice
        self._argument_analysis_choice_slot.remove(panel)
        self._argument_analysis_choice_slot.set_visible(False)
        if not keep_workspace:
            shutil.rmtree(workspace, ignore_errors=True)

    def _stage_argument_analysis(self, request: AgentRequest, case: argument_analysis.CaseRoot, workspace: Path,
                                 discovery: argument_analysis.Discovery, selected: dict[str, argument_analysis.Filing],
                                 *, opposing_filer: str | None = None, check_model: bool = False) -> None:
        self._set_composer_busy("Preparing private filing and record text… "
                                "Filing and record text may be sent to your model provider.")
        self._agent_request_pending = True

        def work() -> None:
            try:
                if check_model:
                    result = task_prerequisites.model_check(request.profile)
                    if result.reason is not None:
                        raise argument_analysis.AnalysisError(result.message)
                staged = argument_analysis.stage_evidence(case, discovery, selected, workspace,
                                                          opposing_filer=opposing_filer)
                prompt = workspace / "request.txt"
                prompt.write_text(agent_prompts.argument_analysis_request(discovery.kind, staged.manifest, staged.filings),
                                  encoding="utf-8")
            except (OSError, ValueError) as exc:
                shutil.rmtree(workspace, ignore_errors=True)
                message = str(exc) if isinstance(exc, argument_analysis.AnalysisError) else "Could not prepare private evidence for filing review."
                prompt = None
            else:
                message = ""

            def finish() -> bool:
                if not self._agent_request_current(request):
                    shutil.rmtree(workspace, ignore_errors=True)
                    return False
                self._agent_request_pending = False
                if prompt is None:
                    self._set_composer_error(message)
                    return False
                analysis = staged.provenance
                context = _AGENT_REQUEST.set(request)
                try:
                    self._launch_agent_with_prompt_ready(
                        prompt, workspace, AGENT_MODE_GENERAL, f"Started filing review: {analysis.label}.",
                        profile_key=f"analyze_{analysis.kind}", analysis=analysis,
                    )
                finally:
                    _AGENT_REQUEST.reset(context)
                if getattr(self, "_agent_workspace_path", None) != workspace:
                    shutil.rmtree(workspace, ignore_errors=True)
                return False

            GLib.idle_add(finish)

        self._update_thread(target=work, daemon=True).start()

    def _on_agent_launch(self, _widget: Gtk.Widget) -> None:
        self._agent_request_generation = getattr(self, "_agent_request_generation", 0) + 1
        self._agent_request_pending = False
        if getattr(self, '_filing_browser_open', False):
            self._discard_argument_analysis_filing_choice()
        mode = self._selected_agent_mode
        question = self.agent_question_entry.get_text()
        if mode != AGENT_MODE_GENERAL:
            question = question.strip()
        if not question.strip():
            self._set_status(
                "Enter an exact phrase to search across prior briefs."
                if mode == QUERY_MODE_BRIEF_SEARCH
                else (
                    "Enter a legal question to assess."
                    if mode == AGENT_MODE_APPEAL
                    else "Enter an agent question."
                )
            )
            return
        if mode == QUERY_MODE_BRIEF_SEARCH:
            self._start_brief_phrase_search(question)
            return
        if mode == AGENT_MODE_APPEAL:
            self._start_custom_appeal_issue_assessment(question)
            return
        authority_view = getattr(self, '_reader_authority_view', None)
        briefs = self.prior_briefs
        library = self.client.library.path
        self._begin_agent_request(False, lambda: self._prepare_law(question, authority_view, briefs, library),
                                  AGENT_PROFILE_ROUTER)

    def _prepare_law(self, question: str, view: AuthorityReaderPayload | None,
                     briefs: PriorBriefLibrary, library: Path) -> None:
        request = _AGENT_REQUEST.get()
        if request is None:
            return
        sources = law_session.Sources(view.authority if view else None, briefs, library, request.token)
        routing_input = agent_prompts.law_session_request(question, sources.authority)

        def cancelled() -> bool:
            return self._agent_requests_closed or request.generation != self._agent_request_generation

        def prepare() -> None:
            workspace = None
            try:
                with tempfile.TemporaryDirectory(prefix='lens-route-') as directory:
                    root = Path(directory)
                    data = root / 'request.txt'
                    data.write_text(routing_input, encoding='utf-8')
                    env = os.environ.copy()
                    for key in (*PI_SELECTION_ENV_KEYS, 'COURTLISTENER_TOKEN', 'OPEN_LAW_LENS_CONCORDANCE_FILE',
                                'OPEN_LAW_LENS_CONTROL_SOCKET', 'OPEN_LAW_LENS_CONTROL_NONCE',
                                'OPEN_LAW_LENS_AGENT_FOLLOWUP_TOKEN', 'OPEN_LAW_LENS_AGENT_FOLLOWUP_SOCKET',
                                'OPEN_LAW_LENS_AGENT_FOLLOWUP_RUNTIME_DIR'):
                        env.pop(key, None)
                    env.update(build_agent_launch_env(self.client, data, root, AGENT_PROFILE_ROUTER,
                                                      request.profile, AGENT_PROFILE_ROUTER))
                    skill = law_session.select_skill(AGENT_WRAPPER, env, cancelled)
                if cancelled():
                    return
                task = AGENT_PROFILE_BY_MODE[law_session.MODES[skill]]
                if request.catalog is None:
                    raise law_session.Unavailable(law_session.ROUTER_ERROR)
                checked = task_prerequisites.check_catalog(shared_agent_profile(request.config, task), request.catalog)
                if checked.reason is not None:
                    raise law_session.Unavailable(f'{REVIEW_TASKS[task]}: {checked.message}')
                if cancelled():
                    return
                # The answering process is a new, separately authorized launch.
                # Keep the original generation, configuration and source snapshot.
                _AGENT_REQUEST.set(replace(request, profile=checked.profile))
                workspace = self._create_agent_workspace()
                prompt = workspace / 'question.txt'
                with os.fdopen(os.open(prompt, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w', encoding='utf-8') as out:
                    # Preserve references such as “is this case still good law?”
                    # without forwarding any router-generated prose or model history.
                    out.write(routing_input if sources.authority and skill == 'law-question' else question)
                channel = law_session.LawSession(workspace, sources, skill)
            except law_session.Unavailable as exc:
                self._agent_prepare_idle(self._set_composer_error, str(exc))
                return
            except (OSError, ValueError):
                if workspace:
                    shutil.rmtree(workspace, ignore_errors=True)
                self._agent_prepare_idle(self._set_composer_error, law_session.STARTUP)
                return

            def discard() -> None:
                channel.close()
                shutil.rmtree(workspace, ignore_errors=True)

            def launch() -> None:
                if not self._launch_agent_with_prompt_ready(
                    prompt, workspace, AGENT_MODE_LAW_SESSION, f'Opening {REVIEW_TASKS[task]}…', task,
                    channel=channel,
                ):
                    discard()
                    return

                def publish(binding: law_session.Binding) -> bool:
                    if (self._law_session is not channel or not self._agent_active or self._agent_requests_closed
                            or load_config() != request.config or courtlistener_token() != request.token):
                        return False
                    self._agent_mode = self._agent_followup_live_mode = binding.mode
                    self._agent_last_question = question
                    self._case_agent_text_sources = list(binding.sources)
                    self._agent_brief_snapshot = binding.snapshot
                    if binding.mode == AGENT_MODE_AUTHORITY:
                        self._agent_authority_view = view
                        self._agent_authority_question = question
                    self._refresh_agent_followup_state()
                    self._set_composer_busy(f'{self._live_agent_workflow_label()} Agent is running…')
                    return True

                channel.start(GLib.idle_add, publish, lambda reason: self._fail_law(channel, reason))

            self._agent_prepare_idle(launch, on_stale=discard)

        # Allow shutdown to reap an in-flight selector instead of orphaning Pi.
        worker = self._agent_worker(prepare)
        self._set_composer_busy('Selecting a Law skill…')
        self._update_thread(target=worker, daemon=False).start()

    def _fail_law(self, channel: law_session.LawSession, reason: str) -> None:
        if channel is not self._law_session or self._agent_requests_closed:
            return
        self._agent_mode = AGENT_MODE_LAW_SESSION
        self._stop_agent_answer_polling()
        self._agent_failure_visible = True
        self._stop_agent()
        # Keep VTE scrollback, but never leave an unbound Pi accepting input.
        if self._agent_terminal is not None:
            detail = reason.removesuffix(' See Terminal and try again.')
            self._agent_terminal.feed(f'\r\nLaw: {detail}\r\n'.encode())
        self._set_composer_error(reason)

    def submit_speech_question(self) -> None:
        try:
            raw_question = DEFAULT_SPEECH_QUESTION_FILE.read_text(
                encoding="utf-8",
                errors="ignore",
            )
        except FileNotFoundError:
            self._set_status(f"Speech question file not found: {DEFAULT_SPEECH_QUESTION_FILE}")
            return
        except OSError as exc:
            self._set_status(f"Could not read speech question file: {exc}")
            return
        question = normalize_speech_question_text(raw_question)
        if not question:
            self._set_status("Speech question file is empty.")
            return
        self._set_agent_mode(AGENT_MODE_GENERAL)
        self.agent_question_entry.set_text(question)
        self.agent_question_entry.set_position(-1)
        self._on_agent_launch(self.agent_question_entry)

    def _apply_search_error(self, message: str) -> bool:
        self._set_status(message)
        if self._agent_answer_buffer is not None:
            self._agent_answer_buffer.set_text(message)
            self._queue_agent_answer_height_update()
        return False

    def _agent_request_current(self, request: AgentRequest) -> bool:
        if (request.generation != getattr(self, "_agent_request_generation", 0)
                or getattr(self, "_agent_requests_closed", False)):
            return False
        if (load_config() != request.config or courtlistener_token() != request.token
                or getattr(self, "_appeal_fact_pattern_path_override", None) != request.fact_pattern):
            self._agent_request_generation += 1
            self._agent_request_pending = False
            if getattr(self, '_filing_browser_open', False):
                self._discard_argument_analysis_filing_choice()
            self._set_status("Settings changed. Submit the question again.")
            return False
        return True

    def _capture_agent_request(self, task: str) -> AgentRequest:
        config = load_config()
        return AgentRequest(
            self._agent_request_generation, config, courtlistener_token(), shared_agent_profile(config, task),
            getattr(self, "_appeal_fact_pattern_path_override", None),
        )

    def _begin_agent_request(self, research: bool, continuation: Callable, task: str = AGENT_PROFILE_LAW) -> bool:
        self._agent_request_generation = getattr(self, "_agent_request_generation", 0) + 1
        self._agent_request_pending = False
        if getattr(self, '_filing_browser_open', False):
            self._discard_argument_analysis_filing_choice()
        config = load_config()
        token = courtlistener_token()
        launcher_ready = AGENT_WRAPPER.is_file()
        unified = task == AGENT_PROFILE_ROUTER
        result = task_prerequisites.cheap_check(
            research=research, token=token,
            terminal=Vte is not None and self._agent_terminal is not None,
            launcher=launcher_ready,
        )
        if result.reason is not None:
            self._set_status(result.message)
            return False
        request = AgentRequest(
            self._agent_request_generation, config, token, shared_agent_profile(config, task),
            getattr(self, "_appeal_fact_pattern_path_override", None),
        )
        self._agent_request_pending = True
        if unified:
            self._routing_generation = request.generation
            self._set_composer_busy('Checking Skill Selection model…')

        def check() -> None:
            result = (task_prerequisites.Result(task_prerequisites.Reason.LAUNCHER)
                      if unified and not _law_launch_resources_ready()
                      else task_prerequisites.model_check(request.profile))

            def finish() -> bool:
                if not self._agent_request_current(request):
                    return False
                if result.reason is not None:
                    self._agent_request_pending = False
                    self._set_status(result.message)
                    return False
                self._agent_request_pending = False
                checked = request
                if unified and result.profile is not None:
                    checked = replace(request, profile=result.profile, catalog=result.catalog)
                context = _AGENT_REQUEST.set(checked)
                try:
                    continuation()
                finally:
                    _AGENT_REQUEST.reset(context)
                return False
            GLib.idle_add(finish)
        self._update_thread(target=check, daemon=True).start()
        return True

    def _agent_worker(self, worker: Callable) -> Callable:
        request = _AGENT_REQUEST.get()
        self._agent_request_pending = True

        def run(*args: Any) -> None:
            context = _AGENT_REQUEST.set(request)
            try:
                # No GTK access in the worker; publishing is guarded on GTK.
                worker(*args)
            finally:
                _AGENT_REQUEST.reset(context)
        return run

    def _agent_prepare_idle(self, callback: Callable, *args: Any,
                            on_stale: Callable | None = None) -> None:
        request = _AGENT_REQUEST.get()

        def finish() -> bool:
            if request is None or not self._agent_request_current(request):
                if on_stale is not None:
                    on_stale()
                return False
            self._agent_request_pending = False
            context = _AGENT_REQUEST.set(request)
            try:
                callback(*args)
            finally:
                _AGENT_REQUEST.reset(context)
            return False
        GLib.idle_add(finish)

    def _launch_agent_with_prompt(self, prompt_path: Path, workspace: Path, mode: str,
                                  success_status: str = "Started embedded Pi agent.",
                                  profile_key: str | None = None) -> None:
        request = _AGENT_REQUEST.get()
        if request is None or not self._agent_request_current(request):
            return
        self._launch_agent_with_prompt_ready(prompt_path, workspace, mode, success_status, profile_key)

    def _launch_agent_with_prompt_ready(
        self,
        prompt_path: Path,
        workspace: Path,
        mode: str,
        success_status: str = "Started embedded Pi agent.",
        profile_key: str | None = None,
        *,
        analysis: argument_analysis.AnalysisProvenance | None = None,
        channel: law_session.LawSession | None = None,
    ) -> bool:
        request = _AGENT_REQUEST.get()
        if request is None or not self._agent_request_current(request):
            return False
        if not AGENT_WRAPPER.is_file() or (channel is not None and not _law_launch_resources_ready()):
            self._set_status(task_prerequisites.MESSAGES[task_prerequisites.Reason.LAUNCHER])
            return False
        self._agent_request_pending = False
        self._routing_generation = None
        self._agent_request_generation += 1  # consume this launch exactly once
        replacing = getattr(self, '_agent_setup_generation', 0) > 0 or getattr(self, '_agent_active', False)
        self._stop_agent()
        if replacing:
            self._agent_session_widget.remove(self._agent_terminal)
            self._install_terminal(self._agent_session_widget)
        self._stop_agent_answer_polling()
        self._clear_agent_answer()
        self._set_law_badge(profile_key if channel is not None else None, request)
        self._agent_failure_visible = False
        self._agent_output_collapsed = False
        self._agent_followup_live_mode = mode
        self._agent_analysis = analysis
        self._agent_authority_view = None
        self._agent_authority_question = ''
        self._law_session = channel
        self._agent_brief_snapshot = None
        if channel is not None:
            self._case_agent_text_sources = []
            self._agent_mode = mode
        if analysis is not None:
            self._case_agent_text_sources = []
            self._agent_mode = mode
            self._set_agent_mode(mode)  # expose the normal live follow-up composer
        self._agent_answer_turn_count = 0
        self._agent_answer_eligible = False
        self._agent_waiting_after_turn = -1
        self._agent_answer_snapshot = PiSessionSnapshot()
        self._agent_answer_failure_status = ""
        self._agent_followup_pending = False
        self._agent_followup_draft = ""
        self._agent_followup_generation += 1
        followup_runtime = None
        if AGENT_FOLLOWUP_EXTENSION.is_file():
            try:
                followup_runtime = create_followup_runtime(
                    generation=self._agent_followup_generation
                )
                self._agent_followup_endpoint = followup_runtime.endpoint
                self._agent_followup_runtime_dir = followup_runtime.directory
            except OSError:
                followup_runtime = None
                self._agent_followup_endpoint = None
                self._agent_followup_runtime_dir = None
        else:
            self._agent_followup_endpoint = None
            self._agent_followup_runtime_dir = None
        if self._agent_followup_entry is not None:
            self._agent_followup_entry.set_text("")
        env = os.environ.copy()
        for key in (*PI_SELECTION_ENV_KEYS, 'OPEN_LAW_LENS_AGENT_FOLLOWUP_TOKEN',
                    'OPEN_LAW_LENS_AGENT_FOLLOWUP_SOCKET', 'OPEN_LAW_LENS_AGENT_FOLLOWUP_RUNTIME_DIR',
                    'OPEN_LAW_LENS_CONTROL_SOCKET', 'OPEN_LAW_LENS_CONTROL_NONCE'):
            env.pop(key, None)
        profile = request.profile
        env.update(
            build_agent_launch_env(
                self.client,
                prompt_path,
                workspace,
                mode,
                profile,
                profile_key=profile_key,
            )
        )
        if channel is not None:
            env.pop('COURTLISTENER_TOKEN', None)
            env.pop('OPEN_LAW_LENS_CONCORDANCE_FILE', None)
            env['OPEN_LAW_LENS_CASE_RECOVERY'] = 'closed'
            env['OPEN_LAW_LENS_CONTROL_SOCKET'] = str(channel.path)
            env['OPEN_LAW_LENS_CONTROL_NONCE'] = channel.nonce
        if self._agent_followup_endpoint is not None:
            env.update(
                {
                    "OPEN_LAW_LENS_AGENT_FOLLOWUP_SOCKET": str(
                        self._agent_followup_endpoint.socket_path
                    ),
                    "OPEN_LAW_LENS_AGENT_FOLLOWUP_TOKEN": self._agent_followup_endpoint.token,
                    "OPEN_LAW_LENS_AGENT_FOLLOWUP_RUNTIME_DIR": str(
                        self._agent_followup_runtime_dir
                    ),
                }
            )
        argv = ["bash", str(AGENT_WRAPPER)]
        try:
            self._agent_terminal.reset(True, True)
            _apply_terminal_theme(self._agent_terminal)
            if channel is not None:
                self._agent_terminal.feed(f'Skill Selection → {REVIEW_TASKS[profile_key]}\r\n'.encode())
            env.update(TERM="xterm-256color", COLORTERM="truecolor",
                       COLORFGBG="15;0" if Adw.StyleManager.get_default().get_dark() else "0;15")
            self._agent_terminal.spawn_async(
                Vte.PtyFlags.DEFAULT,
                str(PROJECT_DIR),
                argv,
                [f"{key}={value}" for key, value in env.items()],
                GLib.SpawnFlags.DEFAULT,
                None,
                None,
                -1,
                None,
                self._on_agent_spawned,
                getattr(self, '_agent_setup_generation', 0),
            )
            self._agent_active = True
            self._agent_workspace_path = workspace
            self._agent_session_log_path = None
            self._agent_last_answer_text = ""
            self._set_agent_subview(AGENT_SUBVIEW_SESSION)
            self._start_agent_answer_polling()
            if analysis is not None or channel is not None:
                self._set_composer_busy(success_status)
            else:
                self._set_status(success_status)
            self._refresh_agent_followup_state()
            self._agent_terminal.grab_focus()
            return True
        except Exception as exc:
            self._stop_agent()
            self._set_status(f"Unable to start embedded agent: {exc}")
            return False

    def _on_agent_spawned(
        self,
        _terminal: Any,
        pid: int,
        error: GLib.Error | None,
        _user_data: object,
    ) -> None:
        if _user_data is not None and _user_data != getattr(self, '_agent_setup_generation', 0):
            if pid > 0:
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGTERM)
            return
        if error is not None:
            self._stop_agent()
            self._agent_failure_visible = True
            self._stop_agent_answer_polling()
            self._sync_agent_subviews()
            self._set_status(f"Unable to start embedded agent: {error.message}")
            return
        self._agent_pid = int(pid)

    def _on_agent_exited(self, _terminal: Any, status: int) -> None:
        if _terminal is not None and _terminal is not getattr(self, '_agent_terminal', _terminal):
            return
        if getattr(self, '_agent_mode', '') == AGENT_MODE_LAW_SESSION:
            if self._agent_active and self._law_session is not None:
                self._agent_pid = None
                self._fail_law(self._law_session, law_session.STARTUP)
            return
        self._agent_pid = None
        self._agent_active = False
        self._invalidate_agent_followup()
        remove_followup_runtime(getattr(self, "_agent_followup_runtime_dir", None))
        self._agent_followup_runtime_dir = None
        if getattr(self, "_agent_answer_poll_id", None) is not None:
            GLib.source_remove(self._agent_answer_poll_id)
            self._agent_answer_poll_id = None
        self._poll_agent_answer()
        try:
            exit_code = os.waitstatus_to_exitcode(status)
        except ValueError:
            exit_code = None
        if exit_code == 0:
            # JSONL completion, not a shell exit, authorizes Answer/Save.
            self._sync_agent_subviews()
            if not self._agent_failure_visible:
                self._set_status("Embedded agent session ended.")
            return
        self._agent_failure_visible = True
        self._sync_agent_subviews()
        if exit_code is None:
            detail = f"status {status}"
        elif exit_code < 0:
            detail = f"signal {-exit_code}"
        else:
            detail = f"exit code {exit_code}"
        self._set_status(
            f"Embedded agent failed with {detail}. Review Terminal."
        )

    def _clear_agent_answer(self) -> None:
        self._agent_authority_qa = None
        self._agent_last_answer_text = ""
        self._agent_saved_answer_text = None
        self._agent_answer_content_height = AGENT_ANSWER_MIN_HEIGHT
        self._agent_answer_layout_width = -1
        self._agent_search_output_visible = False
        self._agent_search_query = ""
        self._agent_search_results = []
        self._agent_search_next_url = ""
        self._agent_search_heading = ""
        self._agent_search_scope_text = ""
        self._agent_cited_by_published_only = True
        self._agent_cited_by_total_count = 0
        self._agent_link_lookup.clear()
        self._agent_citation_link_lookup.clear()
        self._agent_statute_link_lookup.clear()
        self._agent_rule_link_lookup.clear()
        self._agent_external_url_link_lookup.clear()
        self._agent_search_link_lookup.clear()
        self._agent_search_next_link_tags.clear()
        self._agent_search_action_link_lookup.clear()
        self._agent_search_highlight_tags.clear()
        if self._agent_answer_buffer is not None:
            self._agent_answer_buffer.set_text("")
        self._sync_agent_subviews()

    def _stop_agent_answer_polling(self) -> None:
        self._agent_answer_generation = getattr(self, "_agent_answer_generation", 0) + 1
        self._agent_answer_working = False
        self._agent_answer_finishing = False
        self._agent_answer_recheck = False
        render_id = getattr(self, "_agent_answer_render_id", None)
        if render_id is not None:
            GLib.source_remove(render_id)
            self._agent_answer_render_id = None
        if self._agent_answer_poll_id is not None:
            GLib.source_remove(self._agent_answer_poll_id)
            self._agent_answer_poll_id = None
        self._agent_session_log_path = None
        self._agent_snapshot_cache = PiSessionSnapshotCache()
        self._agent_answer_eligible = False

    def _start_agent_answer_polling(self) -> None:
        self._stop_agent_answer_polling()
        self._agent_answer_poll_id = GLib.timeout_add(1200, self._poll_agent_answer)
        self._poll_agent_answer()

    def _poll_agent_answer(self) -> bool:
        if getattr(self, '_agent_mode', '') == AGENT_MODE_LAW_SESSION:
            return self._agent_active
        if getattr(self, '_agent_followup_endpoint', None) is not None:
            self._refresh_agent_followup_state()
        workspace = self._agent_workspace_path
        if workspace is None:
            self._agent_answer_poll_id = None
            return False
        if not self._agent_active:
            self._agent_answer_poll_id = None
            self._agent_answer_finishing = True
            self._set_composer_idle()
        if getattr(self, "_agent_answer_working", False):
            # The exit signal may arrive during an earlier poll. Read once more
            # after it completes so a just-written final JSONL record isn't lost.
            if not self._agent_active:
                self._agent_answer_recheck = True
            return self._agent_active
        generation = getattr(self, "_agent_answer_generation", 0)
        self._agent_answer_working = True
        source = self._agent_session_log_path
        cache = getattr(self, "_agent_snapshot_cache", None)
        if cache is None:
            cache = self._agent_snapshot_cache = PiSessionSnapshotCache()
        previous = self._agent_last_answer_text
        previous_turn = self._agent_answer_turn_count
        previous_answer_id = getattr(self, "_agent_answer_snapshot", PiSessionSnapshot()).answer_id
        mode = self._agent_mode
        sources = list(self._case_agent_text_sources)
        authority_view = getattr(self, '_agent_authority_view', None)
        authority = authority_view.authority if authority_view else None

        def worker() -> None:
            try:
                path = source or find_latest_pi_session_log_for_cwd(
                    workspace / "pi-sessions", workspace,
                )
                snapshot = cache.read(path) if path is not None else PiSessionSnapshot()
                answer = strip_agent_legal_authority_backticks(snapshot.answer)
                formatter = _AgentAnswerTextFormatter().format
                if mode == AGENT_MODE_AUTHORITY:
                    answer = normalize_malformed_quote_stacks(answer).strip()
                    # The saved answer uses exactly the same raw offsets.
                    formatter = _AgentAnswerTextFormatter().format_authority
                turn_count = snapshot.successful_answer_count
                new_turn = turn_count != previous_turn or snapshot.answer_id != previous_answer_id
                plan = prepare_answer(
                    answer, mode, sources, formatter,
                    OpenLawLensWindow._external_url_links, authority,
                ) if answer and (answer != previous or new_turn) else None
                GLib.idle_add(
                    self._agent_answer_prepared,
                    generation, path, answer, turn_count, plan, None, snapshot,
                )
            except Exception as exc:
                GLib.idle_add(
                    self._agent_answer_prepared, generation, source, "", 0, None, str(exc)
                )

        self._update_thread(target=worker, daemon=True, name="oll-final-answer").start()
        return self._agent_active

    def _agent_answer_prepared(
        self, generation: int, path: Path | None, answer: str,
        turn_count: int, plan: PreparedAnswer | None, error: str | None,
        snapshot: PiSessionSnapshot | None = None,
    ) -> bool:
        if (generation != getattr(self, "_agent_answer_generation", 0)
                or getattr(self, '_agent_mode', '') == AGENT_MODE_LAW_SESSION):
            return False
        self._agent_session_log_path = path
        completion_changed = False
        if snapshot is not None:
            state_changed = snapshot != getattr(self, "_agent_answer_snapshot", None)
            previously_eligible = getattr(self, "_agent_answer_eligible", False)
            if turn_count < self._agent_answer_turn_count:
                # A truncated/replaced log starts a new count domain, not an
                # impossible requirement to surpass the previous file's count.
                self._agent_waiting_after_turn = -1
            self._agent_answer_turn_count = turn_count
            self._agent_answer_snapshot = snapshot
            self._agent_answer_eligible = (
                snapshot.current_completed
                and turn_count > getattr(self, "_agent_waiting_after_turn", -1)
            )
            completion_changed = self._agent_answer_eligible and (state_changed or not previously_eligible)
            if self._agent_answer_eligible:
                self._agent_failure_visible = False
                self._agent_answer_failure_status = ""
                self._agent_waiting_after_turn = -1
            else:
                if state_changed or previously_eligible:
                    self._set_agent_subview(AGENT_SUBVIEW_SESSION)
                failures = {
                    "aborted": "Agent cancelled. Review Terminal; partial output is not final.",
                    "error": "Agent response failed. Review Terminal; partial output is not final.",
                    "length": "Agent output limit reached. Review Terminal; partial output is not final.",
                }
                if snapshot.status in failures:
                    self._agent_failure_visible = True
                    self._agent_answer_failure_status = failures[snapshot.status]
                    if state_changed or previously_eligible or not self._agent_active:
                        self._set_status(self._agent_answer_failure_status)
                elif not self._agent_active:
                    self._agent_failure_visible = True
                    self._agent_answer_failure_status = "No completed current agent answer. Review Terminal."
                    self._set_status(self._agent_answer_failure_status)
            self._sync_agent_subviews()
        if error is not None:
            self._agent_answer_eligible = False
            self._agent_answer_working = False
            self._agent_answer_finishing = False
            self._agent_answer_recheck = False
            self._agent_failure_visible = True
            self._sync_agent_subviews()
            self._set_status("Unable to prepare agent answer. Review Terminal.")
            return False
        if plan is None:
            # Identical follow-up text can reuse the previous rendering.
            if completion_changed and answer:
                self._set_agent_subview(AGENT_SUBVIEW_ANSWER)
            self._finish_agent_answer_work(generation)
            return False
        self._agent_answer_finishing = True
        self._set_composer_idle()
        self._sync_agent_subviews()
        steps = self._agent_answer_render_steps(plan)

        def apply_batch() -> bool:
            if generation != getattr(self, "_agent_answer_generation", 0):
                return False
            deadline = time.monotonic() + 0.006
            try:
                while time.monotonic() < deadline:
                    next(steps)
            except StopIteration:
                self._agent_answer_render_id = None
                self._agent_last_answer_text = answer
                self._agent_authority_qa = plan.authority_qa
                self._agent_answer_turn_count = turn_count
                if not self._agent_failure_visible and getattr(self, '_agent_answer_eligible', False):
                    self._set_agent_subview(AGENT_SUBVIEW_ANSWER)
                # Let GTK lay out and paint the completed answer before stopping
                # the finishing indicator. The generation check also guards this idle.
                GLib.idle_add(self._finish_agent_answer_work, generation,
                              priority=GLib.PRIORITY_LOW)
                return False
            except Exception:
                self._agent_answer_render_id = None
                self._agent_answer_prepared(
                    generation, path, "", turn_count, None, "render failed"
                )
                return False
            return True

        self._agent_answer_render_id = GLib.idle_add(apply_batch)
        return False

    def _finish_agent_answer_work(self, generation: int) -> None:
        if generation != getattr(self, "_agent_answer_generation", 0):
            return
        self._agent_answer_working = False
        if getattr(self, "_agent_answer_recheck", False):
            self._agent_answer_recheck = False
            self._poll_agent_answer()
            return
        was_finishing = getattr(self, "_agent_answer_finishing", False)
        self._agent_answer_finishing = False
        if was_finishing and self._agent_failure_visible:
            # Preparing a reference answer, or an exit recheck of a cached
            # failure, must not leave GTK showing a permanent preparing spinner.
            self._set_status(getattr(self, "_agent_answer_failure_status", "")
                             or "Agent did not produce a completed current answer. Review Terminal.")
        if not self._agent_active and not self._agent_last_answer_text and not self._agent_failure_visible:
            self._agent_failure_visible = True
            self._set_status("Unable to find an agent final answer. Review Terminal.")
        self._sync_agent_subviews()
        # Polling the previous answer must not clear a new routing status or error.
        routing = getattr(self, '_routing_generation', None)
        if not self._agent_failure_visible and not (
            routing is not None and routing == self._agent_request_generation
            and (self._agent_request_pending or self._composer_message_is_error)
        ):
            self._set_composer_idle()

    @staticmethod
    def _quote_mark_tag(buffer: Gtk.TextBuffer) -> Gtk.TextTag:
        return (buffer.get_tag_table().lookup('verified-quote-mark')
                or buffer.create_tag('verified-quote-mark', invisible=True))

    def _agent_answer_render_steps(self, plan: PreparedAnswer) -> Iterator[None]:
        """GTK-only work, in bounded idle batches; source scanning is already done."""
        buffer = self._agent_answer_buffer
        if buffer is None:
            return
        table = buffer.get_tag_table()
        for tag in self._agent_link_tags:
            if table is not None:
                table.remove(tag)
            yield
        self._agent_link_tags.clear()
        for lookup in (self._agent_link_lookup, self._agent_citation_link_lookup,
                       self._agent_statute_link_lookup, self._agent_rule_link_lookup,
                       self._agent_external_url_link_lookup, self._agent_search_link_lookup,
                       self._agent_search_action_link_lookup):
            lookup.clear()
        self._agent_search_next_link_tags.clear()
        self._agent_search_highlight_tags.clear()
        buffer.set_text("")
        for start in range(0, len(plan.text), 8192):
            buffer.insert(buffer.get_end_iter(), plan.text[start:start + 8192])
            yield
        color = self._resolve_agent_quote_color()
        lookups = {"quote": self._agent_link_lookup, "title": self._agent_link_lookup,
                   "citation": self._agent_citation_link_lookup,
                   "statute": self._agent_statute_link_lookup,
                   "rule": self._agent_rule_link_lookup,
                   "external": self._agent_external_url_link_lookup}
        for span in plan.styles:
            start, end = max(0, span.start), min(len(plan.text), span.end)
            if end <= start:
                continue
            if span.kind == 'quote-mark':
                buffer.apply_tag(self._quote_mark_tag(buffer), buffer.get_iter_at_offset(start),
                                 buffer.get_iter_at_offset(end))
            elif span.kind == "markdown":
                self._apply_agent_markdown_spans(buffer, [(start, end, span.target)])
            else:
                if span.kind == "italic":
                    tag = table.lookup("agent-citation-italic") if table else None
                    if tag is None:
                        tag = buffer.create_tag("agent-citation-italic", style=Pango.Style.ITALIC)
                else:
                    tag = buffer.create_tag(
                        None, foreground_rgba=color,
                        underline=Pango.Underline.SINGLE if span.kind in {"title", "external"} else Pango.Underline.NONE,
                        weight=Pango.Weight.BOLD if span.kind == "quote" else Pango.Weight.MEDIUM,
                    )
                    self._agent_link_tags.append(tag)
                    lookups[span.kind][tag] = (
                        AgentExternalUrlLink(span.target) if span.kind == "external" else span.target
                    )
                buffer.apply_tag(tag, buffer.get_iter_at_offset(start), buffer.get_iter_at_offset(end))
            yield
        # Link tags use medium weight; explicit Markdown bold takes precedence.
        bold_tag = table.lookup("md-bold") if table else None
        if bold_tag is not None:
            bold_tag.set_priority(table.get_size() - 1)
        install_tables(getattr(self, '_agent_answer_view', None),
                       ((s.start, s.end, s.target) for s in plan.styles if s.kind == 'markdown'))
        self._queue_agent_answer_height_update()

    def _render_markdown_text(
        self,
        text: str,
    ) -> tuple[str, list[tuple[int, int, str]], list[int]]:
        out: list[str] = []
        spans: list[tuple[int, int, str]] = []
        orig_to_clean = [0] * (len(text) + 1)
        clean_offset = 0
        pos = 0
        lines = text.splitlines(keepends=True)
        tables = iter(table_lines(lines, self._render_inline_markdown))
        table_line = next(tables, None)
        for line_number, line in enumerate(lines):
            line_start = pos
            line_end = pos + len(line)
            has_newline = line.endswith("\n")
            content = line[:-1] if has_newline else line
            prefix_len = 0
            heading = ""
            blockquote = False
            if content.startswith("#### "):
                prefix_len = 5
                heading = "heading4"
            elif content.startswith("### "):
                prefix_len = 4
                heading = "heading3"
            elif content.startswith("## "):
                prefix_len = 3
                heading = "heading2"
            elif content.startswith("# "):
                prefix_len = 2
                heading = "heading1"
            elif content.startswith("> "):
                prefix_len = 2
                blockquote = True
            for idx in range(line_start, line_start + prefix_len):
                orig_to_clean[idx] = clean_offset
            content_start = line_start + prefix_len
            line_text = text[content_start:line_start + len(content)]
            if re.match(r"\s*[-*]\s+", line_text):
                bullet_match = re.match(r"(\s*)\*\s+", line_text)
                if bullet_match:
                    line_text = f"{bullet_match.group(1)}- {line_text[bullet_match.end():]}"
            if table_line is not None and line_number == table_line[0]:
                line_out, relative_spans, line_map = table_line[1]
                line_spans = [(clean_offset + a, clean_offset + b, kind)
                              for a, b, kind in relative_spans]
                content_start = line_start
                heading, blockquote = '', False
                table_line = next(tables, None)
            else:
                line_out, line_spans, line_map = self._render_inline_markdown(line_text, clean_offset)
            out.append(line_out)
            for idx in range(len(line_map)):
                orig_to_clean[content_start + idx] = clean_offset + line_map[idx]
            if heading and line_out:
                spans.append((clean_offset, clean_offset + len(line_out), heading))
            if blockquote and line_out:
                spans.append((clean_offset, clean_offset + len(line_out), "blockquote"))
            spans.extend(line_spans)
            clean_offset += len(line_out)
            if has_newline:
                newline_orig = line_start + len(content)
                orig_to_clean[newline_orig] = clean_offset
                out.append("\n")
                clean_offset += 1
                orig_to_clean[line_end] = clean_offset
            pos = line_end
        orig_to_clean[len(text)] = clean_offset
        return "".join(out), spans, orig_to_clean

    def _render_inline_markdown(
        self,
        text: str,
        base_offset: int,
    ) -> tuple[str, list[tuple[int, int, str]], list[int]]:
        out: list[str] = []
        spans: list[tuple[int, int, str]] = []
        orig_to_clean = [0] * (len(text) + 1)
        cursor = 0
        clean_offset = 0
        for match in MARKDOWN_TOKEN_RE.finditer(text):
            start, end = match.span()
            before = text[cursor:start]
            out.append(before)
            for idx in range(cursor, start):
                orig_to_clean[idx] = clean_offset + (idx - cursor)
            clean_offset += len(before)
            if match.group(2) is not None:
                content_group = 2
                kind = f"prior_brief:{match.group(3)}"
            elif match.group(4) is not None:
                content_group = 4
                kind = "bold"
            else:
                content_group = 5
                kind = "italic"
            # Parse nested emphasis (e.g. ** *case name* citation **) before
            # authority links are added, retaining source-to-display offsets.
            content, nested_spans, content_map = OpenLawLensWindow._render_inline_markdown(
                self, match.group(content_group), 0
            )
            span_start = clean_offset
            out.append(content)
            clean_offset += len(content)
            if content:
                spans.append((base_offset + span_start, base_offset + clean_offset, kind))
            spans.extend(
                (
                    base_offset + span_start + nested_start,
                    base_offset + span_start + nested_end,
                    nested_kind,
                )
                for nested_start, nested_end, nested_kind in nested_spans
            )
            content_start, content_end = match.span(content_group)
            for idx in range(start, content_start):
                orig_to_clean[idx] = span_start
            for idx in range(content_start, content_end + 1):
                orig_to_clean[idx] = span_start + content_map[idx - content_start]
            for idx in range(content_end + 1, end + 1):
                orig_to_clean[idx] = clean_offset
            cursor = end
        tail = text[cursor:]
        out.append(tail)
        for idx in range(cursor, len(text)):
            orig_to_clean[idx] = clean_offset + (idx - cursor)
        clean_offset += len(tail)
        orig_to_clean[len(text)] = clean_offset
        return "".join(out), spans, orig_to_clean

    def _map_offset(self, offset: int, offset_map: list[int]) -> int:
        if not offset_map:
            return offset
        offset = max(0, min(offset, len(offset_map) - 1))
        return offset_map[offset]

    @staticmethod
    def _remove_direct_quote_marks(
        text: str,
        spans: list[tuple[int, int, str]],
    ) -> tuple[str, list[int]]:
        omitted: set[int] = set()
        for start, end, _phrase in spans:
            opening = start - 1
            closing = end
            if opening < 0 or closing >= len(text):
                continue
            if (text[opening], text[closing]) not in {
                ('"', '"'),
                ("\u201c", "\u201d"),
            }:
                continue
            omitted.update((opening, closing))

        out: list[str] = []
        offset_map = [0] * (len(text) + 1)
        clean_offset = 0
        for index, char in enumerate(text):
            offset_map[index] = clean_offset
            if index in omitted:
                continue
            out.append(char)
            clean_offset += 1
        offset_map[len(text)] = clean_offset
        return "".join(out), offset_map

    def _render_agent_answer(self, text: str) -> None:
        if self._agent_answer_buffer is None:
            return
        text = strip_agent_legal_authority_backticks(text)
        buffer = self._agent_answer_buffer
        table = buffer.get_tag_table()
        if table is not None:
            for tag in self._agent_link_tags:
                try:
                    table.remove(tag)
                except TypeError:
                    pass
        self._agent_link_tags.clear()
        self._agent_link_lookup.clear()
        self._agent_citation_link_lookup.clear()
        self._agent_statute_link_lookup.clear()
        self._agent_rule_link_lookup.clear()
        self._agent_external_url_link_lookup.clear()
        self._agent_search_link_lookup.clear()
        self._agent_search_next_link_tags.clear()
        self._agent_search_highlight_tags.clear()
        self._agent_search_action_link_lookup.clear()
        quote_spans = (
            resolved_agent_quote_spans(text, self._case_agent_text_sources)
            if self._agent_mode in {'case', AGENT_MODE_BRIEF}
            else []
        )
        display_text, quote_offset_map = OpenLawLensWindow._remove_direct_quote_marks(
            text,
            extract_quoted_phrases(text),
        )
        rendered, markdown_spans, markdown_offset_map = self._render_markdown_text(
            display_text
        )
        offset_map = [
            self._map_offset(offset, markdown_offset_map)
            for offset in quote_offset_map
        ]
        buffer.set_text(rendered)
        self._apply_agent_markdown_spans(buffer, markdown_spans)
        if self._agent_mode == AGENT_MODE_BRIEF:
            self._apply_agent_prior_brief_title_links(buffer, rendered)
        self._apply_agent_citation_italics(buffer, rendered)
        quote_color = self._resolve_agent_quote_color()
        for span in quote_spans:
            if span.target is None:
                continue
            mapped_start = self._map_offset(span.start_offset, offset_map)
            mapped_end = self._map_offset(span.end_offset, offset_map)
            if mapped_end <= mapped_start:
                continue
            tag = buffer.create_tag(
                None,
                foreground_rgba=quote_color,
                underline=Pango.Underline.NONE,
                weight=Pango.Weight.BOLD,
            )
            buffer.apply_tag(
                tag,
                buffer.get_iter_at_offset(mapped_start),
                buffer.get_iter_at_offset(mapped_end),
            )
            self._agent_link_tags.append(tag)
            self._agent_link_lookup[tag] = span.target
        occupied = [(self._map_offset(span.start_offset, offset_map),
                     self._map_offset(span.end_offset, offset_map))
                    for span in quote_spans if span.target is not None]
        occupied.extend((a, b) for a, b, _ in self._external_url_links(rendered))
        if self._agent_mode == AGENT_MODE_BRIEF:
            occupied.extend(match.span() for source in self._case_agent_text_sources
                            if source.authority_type == 'prior_brief' and source.title
                            for match in re.finditer(re.escape(source.title), rendered, re.I))
        kinds = ('case', 'statute', 'rule') if self._agent_mode in {AGENT_MODE_GENERAL, AGENT_MODE_APPEAL} else ('statute', 'rule')
        notes = document_footnotes(rendered, tuple(occupied))
        occupied.extend((n.start_offset, n.end_offset) for n in notes)
        for link in collect_authority_links(rendered, context=CitationContext(
                california=True, declaration_source=text),
                                            kinds=kinds, occupied_ranges=occupied) + notes:
            lookup = (self._agent_statute_link_lookup if isinstance(link, StatuteLink)
                      else self._agent_rule_link_lookup if isinstance(link, RuleLink)
                      else self._agent_citation_link_lookup)
            tag = buffer.create_tag(None, foreground_rgba=quote_color,
                                    underline=Pango.Underline.NONE)
            buffer.apply_tag(tag, buffer.get_iter_at_offset(link.start_offset),
                             buffer.get_iter_at_offset(link.end_offset))
            self._agent_link_tags.append(tag)
            lookup[tag] = link
        self._apply_agent_external_url_links(buffer, rendered)
        bold_tag = table.lookup("md-bold") if table else None
        if bold_tag is not None:
            bold_tag.set_priority(table.get_size() - 1)
        install_tables(getattr(self, '_agent_answer_view', None), markdown_spans)
        queue_height_update = getattr(self, "_queue_agent_answer_height_update", None)
        if callable(queue_height_update):
            queue_height_update()
        else:
            answer_scroller = getattr(self, "_agent_answer_scroller", None)
            if answer_scroller is not None:
                answer_scroller.queue_resize()

    def _apply_agent_prior_brief_title_links(
        self,
        buffer: Gtk.TextBuffer,
        text: str,
    ) -> None:
        occupied: list[tuple[int, int]] = []
        sources = sorted(
            (
                source
                for source in self._case_agent_text_sources
                if source.authority_type == "prior_brief"
                and source.prior_brief_id
                and source.title
            ),
            key=lambda source: len(source.title),
            reverse=True,
        )
        for source in sources:
            for match in re.finditer(re.escape(source.title), text, flags=re.IGNORECASE):
                start, end = match.span()
                if any(start < prior_end and end > prior_start for prior_start, prior_end in occupied):
                    continue
                tag = buffer.create_tag(
                    None,
                    foreground_rgba=self._resolve_agent_quote_color(),
                    underline=Pango.Underline.SINGLE,
                    weight=Pango.Weight.MEDIUM,
                )
                buffer.apply_tag(
                    tag,
                    buffer.get_iter_at_offset(start),
                    buffer.get_iter_at_offset(end),
                )
                self._agent_link_tags.append(tag)
                self._agent_link_lookup[tag] = QuoteTarget(
                    phrase=match.group(0),
                    cluster_id="",
                    opinion_id="",
                    title=source.title,
                    citation=source.citation,
                    text_path=source.text_path,
                    offset=0,
                    end_offset=0,
                    authority_type="prior_brief",
                    prior_brief_id=source.prior_brief_id,
                )
                occupied.append((start, end))

    def _apply_agent_citation_italics(self, buffer: Gtk.TextBuffer, text: str) -> None:
        table = buffer.get_tag_table()
        if table is None:
            return
        italic_tag = table.lookup("agent-citation-italic")
        if italic_tag is None:
            italic_tag = buffer.create_tag("agent-citation-italic", style=Pango.Style.ITALIC)
        for span in citation_italic_spans(text):
            start = max(0, min(span.start_offset, len(text)))
            end = max(start, min(span.end_offset, len(text)))
            if start == end:
                continue
            buffer.apply_tag(
                italic_tag,
                buffer.get_iter_at_offset(start),
                buffer.get_iter_at_offset(end),
            )

    def _apply_agent_citation_links(self, buffer: Gtk.TextBuffer, text: str) -> None:
        for link in cited_case_links(text):
            start = max(0, min(link.start_offset, len(text)))
            end = max(start, min(link.end_offset, len(text)))
            if start == end:
                continue
            tag = buffer.create_tag(
                None,
                foreground_rgba=self._resolve_agent_quote_color(),
                underline=Pango.Underline.NONE,
                weight=Pango.Weight.MEDIUM,
            )
            buffer.apply_tag(
                tag,
                buffer.get_iter_at_offset(start),
                buffer.get_iter_at_offset(end),
            )
            self._agent_link_tags.append(tag)
            self._agent_citation_link_lookup[tag] = link

    def _apply_agent_statute_links(self, buffer: Gtk.TextBuffer, text: str) -> None:
        for link in cited_statute_links(text):
            start = max(0, min(link.start_offset, len(text)))
            end = max(start, min(link.end_offset, len(text)))
            if start == end:
                continue
            tag = buffer.create_tag(
                None,
                foreground_rgba=self._resolve_agent_quote_color(),
                underline=Pango.Underline.NONE,
                weight=Pango.Weight.MEDIUM,
            )
            buffer.apply_tag(
                tag,
                buffer.get_iter_at_offset(start),
                buffer.get_iter_at_offset(end),
            )
            self._agent_link_tags.append(tag)
            self._agent_statute_link_lookup[tag] = link

    def _apply_agent_rule_links(self, buffer: Gtk.TextBuffer, text: str) -> None:
        for link in cited_rule_links(text):
            start = max(0, min(link.start_offset, len(text)))
            end = max(start, min(link.end_offset, len(text)))
            if start == end:
                continue
            tag = buffer.create_tag(
                None,
                foreground_rgba=self._resolve_agent_quote_color(),
                underline=Pango.Underline.NONE,
                weight=Pango.Weight.MEDIUM,
            )
            buffer.apply_tag(
                tag,
                buffer.get_iter_at_offset(start),
                buffer.get_iter_at_offset(end),
            )
            self._agent_link_tags.append(tag)
            self._agent_rule_link_lookup[tag] = link

    def _apply_agent_external_url_links(self, buffer: Gtk.TextBuffer, text: str) -> None:
        for start, end, url in self._external_url_links(text):
            tag = buffer.create_tag(
                None,
                foreground_rgba=self._resolve_agent_quote_color(),
                underline=Pango.Underline.SINGLE,
                weight=Pango.Weight.MEDIUM,
            )
            buffer.apply_tag(
                tag,
                buffer.get_iter_at_offset(start),
                buffer.get_iter_at_offset(end),
            )
            self._agent_link_tags.append(tag)
            self._agent_external_url_link_lookup[tag] = AgentExternalUrlLink(url)

    @staticmethod
    def _external_url_links(text: str) -> list[tuple[int, int, str]]:
        links: list[tuple[int, int, str]] = []
        for match in EXTERNAL_URL_RE.finditer(text):
            start, end = match.span()
            url = match.group(0)
            while url and url[-1] in ".,;:)]}":
                url = url[:-1]
                end -= 1
            if url:
                links.append((start, end, url))
        return links

    def _render_search_results(
        self,
        query: str,
        results: list[CourtListenerSearchResult],
        include_unpublished: bool,
        total_count: int,
        next_url: str,
        *,
        heading: str = "",
        scope_text: str = "",
        summary_text: str = "",
        action_text: str = "",
        action_target: str = "",
    ) -> None:
        if self._agent_answer_buffer is None:
            return
        buffer = self._agent_answer_buffer
        table = buffer.get_tag_table()
        if table is not None:
            for tag in self._agent_link_tags:
                try:
                    table.remove(tag)
                except TypeError:
                    pass
            for tag in self._agent_search_highlight_tags:
                try:
                    table.remove(tag)
                except TypeError:
                    pass
        self._agent_link_tags.clear()
        self._agent_link_lookup.clear()
        self._agent_citation_link_lookup.clear()
        self._agent_statute_link_lookup.clear()
        self._agent_rule_link_lookup.clear()
        self._agent_external_url_link_lookup.clear()
        self._agent_search_link_lookup.clear()
        self._agent_search_next_link_tags.clear()
        self._agent_search_action_link_lookup.clear()
        self._agent_search_highlight_tags.clear()

        scope = scope_text or (
            "California published and unpublished cases"
            if include_unpublished
            else "California published cases"
        )
        title_line = heading or f"CourtListener Results: {query}"
        lines = [
            title_line,
            summary_text or f"{scope} | Showing {len(results)} of {total_count}",
        ]
        action_span: tuple[int, int] | None = None
        offset = sum(len(line) + 1 for line in lines)
        if action_text and action_target:
            action_span = (offset, offset + len(action_text))
            lines.append(action_text)
            offset += len(action_text) + 1
        lines.append("")
        offset += 1
        spans: list[tuple[int, int, CourtListenerSearchResult]] = []
        meta_spans: list[tuple[int, int]] = []
        highlight_spans: list[tuple[int, int]] = []
        next_span: tuple[int, int] | None = None
        if not results:
            no_matches = "No matching cases found."
            lines.append(no_matches)
            offset += len(no_matches) + 1
            lines.append("")
            offset += 1
        else:
            for result in results:
                title = search_result_full_citation(result)
                start = offset
                end = offset + len(title)
                lines.append(title)
                offset += len(title) + 1
                spans.append((start, end, result))
                meta_parts = [
                    part
                    for part in (
                        result.court or result.court_id,
                        us_long_date(result.date_filed),
                        result.status,
                    )
                    if part
                ]
                if meta_parts:
                    meta = " | ".join(meta_parts)
                    meta_start = offset
                    lines.append(meta)
                    offset += len(meta) + 1
                    meta_spans.append((meta_start, meta_start + len(meta)))
                if result.snippet:
                    snippet = self._search_snippet_text(result.snippet)
                    snippet_start = offset
                    lines.append(snippet)
                    highlight_spans.extend(
                        (snippet_start + start, snippet_start + end)
                        for start, end in self._search_highlight_ranges(snippet, query)
                    )
                    offset += len(snippet) + 1
                lines.append("")
                offset += 1
        if next_url:
            next_text = "Next results"
            next_span = (offset, offset + len(next_text))
            lines.append(next_text)
            offset += len(next_text) + 1

        buffer.set_text("\n".join(lines))
        self._apply_search_text_tags(buffer, highlight_spans, meta_spans)
        link_color = self._resolve_agent_quote_color()
        for start, end, result in spans:
            tag = buffer.create_tag(
                None,
                foreground_rgba=link_color,
                underline=Pango.Underline.SINGLE,
                weight=Pango.Weight.MEDIUM,
            )
            buffer.apply_tag(
                tag,
                buffer.get_iter_at_offset(start),
                buffer.get_iter_at_offset(end),
            )
            self._agent_link_tags.append(tag)
            self._agent_search_link_lookup[tag] = result
        self._apply_search_action_tag(buffer, action_span, action_target)
        if next_span is not None:
            tag = buffer.create_tag(
                None,
                foreground_rgba=link_color,
                underline=Pango.Underline.SINGLE,
                weight=Pango.Weight.MEDIUM,
            )
            buffer.apply_tag(
                tag,
                buffer.get_iter_at_offset(next_span[0]),
                buffer.get_iter_at_offset(next_span[1]),
            )
            self._agent_link_tags.append(tag)
            self._agent_search_next_link_tags.add(tag)
        queue_height_update = getattr(self, "_queue_agent_answer_height_update", None)
        if callable(queue_height_update):
            queue_height_update()
        else:
            answer_scroller = getattr(self, "_agent_answer_scroller", None)
            if answer_scroller is not None:
                answer_scroller.queue_resize()

    def _apply_search_action_tag(
        self,
        buffer: Gtk.TextBuffer,
        action_span: tuple[int, int] | None,
        action_target: str,
    ) -> None:
        if action_span is None or not action_target:
            return
        link_color = self._resolve_agent_quote_color()
        tag = buffer.create_tag(
            None,
            foreground_rgba=link_color,
            underline=Pango.Underline.SINGLE,
            weight=Pango.Weight.MEDIUM,
        )
        buffer.apply_tag(
            tag,
            buffer.get_iter_at_offset(action_span[0]),
            buffer.get_iter_at_offset(action_span[1]),
        )
        self._agent_link_tags.append(tag)
        self._agent_search_action_link_lookup[tag] = action_target

    def _apply_search_text_tags(
        self,
        buffer: Gtk.TextBuffer,
        highlight_spans: list[tuple[int, int]],
        meta_spans: list[tuple[int, int]] | None = None,
    ) -> None:
        search_text_tag = buffer.create_tag(None, size_points=SEARCH_RESULTS_FONT_SIZE_PT)
        start_iter = buffer.get_start_iter()
        end_iter = buffer.get_end_iter()
        buffer.apply_tag(search_text_tag, start_iter, end_iter)
        self._agent_search_highlight_tags.append(search_text_tag)
        if meta_spans:
            meta_color = self._resolve_search_metadata_color()
            meta_tag = buffer.create_tag(None, foreground_rgba=meta_color)
            for start, end in meta_spans:
                if end <= start:
                    continue
                buffer.apply_tag(
                    meta_tag,
                    buffer.get_iter_at_offset(start),
                    buffer.get_iter_at_offset(end),
                )
            self._agent_search_highlight_tags.append(meta_tag)
        highlight_tag = buffer.create_tag(
            None,
            foreground_rgba=self._resolve_agent_quote_color(),
            underline=Pango.Underline.NONE,
            weight=Pango.Weight.BOLD,
        )
        applied_highlight = False
        for start, end in highlight_spans:
            if end <= start:
                continue
            buffer.apply_tag(
                highlight_tag,
                buffer.get_iter_at_offset(start),
                buffer.get_iter_at_offset(end),
            )
            applied_highlight = True
        if applied_highlight:
            self._agent_search_highlight_tags.append(highlight_tag)
        else:
            try:
                table = buffer.get_tag_table()
                if table is not None:
                    table.remove(highlight_tag)
            except TypeError:
                pass

    def _search_snippet_text(self, snippet: str) -> str:
        text = re.sub(r"\s+", " ", snippet).strip()
        max_length = 650
        if len(text) <= max_length:
            return text
        return f"{text[: max_length - 3].rstrip()}..."

    def _search_highlight_ranges(self, text: str, query: str) -> list[tuple[int, int]]:
        exact = re.sub(r"\s+", " ", query.strip())
        ranges = self._literal_ranges_case_insensitive(text, exact) if exact else []
        if ranges:
            return ranges
        terms = [
            term
            for term in re.findall(r"[A-Za-z0-9']+", query)
            if len(term) >= 3 and term.casefold() not in {"and", "or", "the"}
        ]
        ranges = []
        for term in terms:
            ranges.extend(self._literal_ranges_case_insensitive(text, term))
        return self._merge_ranges(ranges)

    def _literal_ranges_case_insensitive(self, text: str, needle: str) -> list[tuple[int, int]]:
        if not needle:
            return []
        ranges: list[tuple[int, int]] = []
        folded_text = text.casefold()
        folded_needle = needle.casefold()
        start = 0
        while True:
            index = folded_text.find(folded_needle, start)
            if index < 0:
                break
            end = index + len(folded_needle)
            ranges.append((index, end))
            start = end
        return ranges

    def _merge_ranges(self, ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
        if not ranges:
            return []
        merged: list[tuple[int, int]] = []
        for start, end in sorted(ranges):
            if not merged or start > merged[-1][1]:
                merged.append((start, end))
                continue
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        return merged

    def _resolve_agent_quote_color(self) -> Gdk.RGBA:
        fallback = Gdk.RGBA()
        fallback.parse("#ffffff")
        view = self._agent_answer_view
        if view is None:
            return fallback
        if hasattr(view, "get_color"):
            base = view.get_color()
        else:
            context = view.get_style_context()
            try:
                base = context.get_color()
            except TypeError:
                base = context.get_color(Gtk.StateFlags.NORMAL)
        quote = Gdk.RGBA()
        quote.red = base.red
        quote.green = base.green
        quote.blue = base.blue
        quote.alpha = 1.0
        return quote

    def _resolve_search_metadata_color(self) -> Gdk.RGBA:
        base = self._resolve_agent_quote_color()
        luminance = (0.2126 * base.red) + (0.7152 * base.green) + (0.0722 * base.blue)
        color = Gdk.RGBA()
        color.parse("#4f6f8f" if luminance < 0.5 else "#86a6c4")
        color.alpha = 1.0
        return color

    def _apply_agent_markdown_spans(
        self,
        buffer: Gtk.TextBuffer,
        spans: list[tuple[int, int, str]],
    ) -> None:
        if not spans:
            return
        table = buffer.get_tag_table()
        if table is None:
            return

        def ensure_tag(name: str, **props: object) -> Gtk.TextTag:
            tag = table.lookup(name)
            if tag is None:
                tag = buffer.create_tag(name, **props)
            return tag

        bold_tag = ensure_tag("md-bold", weight=Pango.Weight.BOLD)
        italic_tag = ensure_tag("md-italic", style=Pango.Style.ITALIC)
        blockquote_tag = ensure_tag(
            "md-blockquote",
            style=Pango.Style.ITALIC,
            left_margin=AGENT_BLOCKQUOTE_LEFT_MARGIN,
            right_margin=AGENT_BLOCKQUOTE_RIGHT_MARGIN,
            indent=AGENT_BLOCKQUOTE_INDENT,
            pixels_above_lines=AGENT_BLOCKQUOTE_SPACING_PX,
            pixels_below_lines=AGENT_BLOCKQUOTE_SPACING_PX,
        )
        heading_tags: dict[str, Gtk.TextTag] = {}
        for level, scale in AGENT_MARKDOWN_HEADING_SCALES.items():
            heading_tags[f"heading{level}"] = ensure_tag(
                f"md-h{level}",
                weight=Pango.Weight.BOLD,
                scale=scale,
            )

        for start, end, kind in spans:
            if end <= start:
                continue
            start_iter = buffer.get_iter_at_offset(start)
            end_iter = buffer.get_iter_at_offset(end)
            if kind == "bold":
                buffer.apply_tag(bold_tag, start_iter, end_iter)
            elif kind == "italic":
                buffer.apply_tag(italic_tag, start_iter, end_iter)
            elif kind == "blockquote":
                buffer.apply_tag(blockquote_tag, start_iter, end_iter)
            elif kind.startswith("heading"):
                tag = heading_tags.get(kind)
                if tag is not None:
                    buffer.apply_tag(tag, start_iter, end_iter)
            elif kind.startswith("prior_brief:"):
                brief_id = kind.partition(":")[2]
                source = next(
                    (
                        item
                        for item in self._case_agent_text_sources
                        if item.authority_type == "prior_brief"
                        and item.prior_brief_id == brief_id
                    ),
                    None,
                )
                if source is None:
                    continue
                tag = buffer.create_tag(
                    None,
                    foreground_rgba=self._resolve_agent_quote_color(),
                    underline=Pango.Underline.SINGLE,
                    weight=Pango.Weight.MEDIUM,
                )
                buffer.apply_tag(tag, start_iter, end_iter)
                self._agent_link_tags.append(tag)
                self._agent_link_lookup[tag] = QuoteTarget(
                    phrase=source.title,
                    cluster_id="",
                    opinion_id="",
                    title=source.title,
                    citation=source.citation,
                    text_path=source.text_path,
                    offset=0,
                    end_offset=0,
                    authority_type="prior_brief",
                    prior_brief_id=brief_id,
                )

    def _install_agent_answer_link_controllers(self) -> None:
        view = self._agent_answer_view
        if view is None:
            return
        if self._agent_motion_controller is None:
            motion = Gtk.EventControllerMotion()
            motion.connect("motion", self._on_agent_answer_motion)
            motion.connect("enter", self._on_agent_answer_motion)
            motion.connect("leave", self._on_agent_answer_leave)
            view.add_controller(motion)
            self._agent_motion_controller = motion
        if self._agent_click_gesture is None:
            click = Gtk.GestureClick.new()
            click.set_button(Gdk.BUTTON_PRIMARY)
            click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            click.connect("pressed", self._on_agent_answer_pressed)
            click.connect("released", self._on_agent_answer_click)
            click.connect("stopped", self._clear_agent_link_press)
            click.connect("cancel", self._clear_agent_link_press)
            view.add_controller(click)
            self._agent_click_gesture = click

    def _agent_link_at_coords(
        self,
        x: float,
        y: float,
    ) -> CitedCaseLink | StatuteLink | RuleLink | FootnoteLink | AgentExternalUrlLink | QuoteTarget | AuthorityQuoteAnchor | CourtListenerSearchResult | str | None:
        view = self._agent_answer_view
        if view is None:
            return None
        iter_ = text_iter_at_point(view, x, y)
        if iter_ is None:
            return None
        for tag in iter_.get_tags():
            if tag in self._agent_search_next_link_tags:
                return SEARCH_NEXT_PAGE_TARGET
            action_target = self._agent_search_action_link_lookup.get(tag)
            if action_target is not None:
                return action_target
            target = self._agent_link_lookup.get(tag)
            if target is not None:
                return target
            citation_link = self._agent_citation_link_lookup.get(tag)
            if citation_link is not None:
                return citation_link
            statute_link = self._agent_statute_link_lookup.get(tag)
            if statute_link is not None:
                return statute_link
            rule_link = self._agent_rule_link_lookup.get(tag)
            if rule_link is not None:
                return rule_link
            external_url = self._agent_external_url_link_lookup.get(tag)
            if external_url is not None:
                return external_url
            search_result = self._agent_search_link_lookup.get(tag)
            if search_result is not None:
                return search_result
        return None

    def _on_agent_answer_motion(
        self,
        _controller: Gtk.EventControllerMotion,
        x: float,
        y: float,
    ) -> None:
        if self._agent_answer_view is None:
            return
        if self._agent_link_at_coords(x, y):
            self._agent_answer_view.set_cursor_from_name("pointer")
        else:
            self._agent_answer_view.set_cursor_from_name(None)

    def _on_agent_answer_leave(self, _controller: Gtk.EventControllerMotion) -> None:
        if self._agent_answer_view is not None:
            self._agent_answer_view.set_cursor_from_name(None)

    def _on_agent_answer_pressed(
        self,
        gesture: Gtk.GestureClick,
        n_press: int,
        x: float,
        y: float,
    ) -> None:
        button = gesture.get_current_button()
        target = self._agent_link_at_coords(x, y)
        if (
            n_press == 1
            and target is not None
            and (not button or button == Gdk.BUTTON_PRIMARY)
        ):
            self._agent_link_press = LinkPressState(target, x, y)
            # Claim link presses before TextView's caret-placement gesture can
            # consume the sequence. Release still rejects drags and moved links.
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            return
        self._agent_link_press = None

    def _clear_agent_link_press(self, *_args: object) -> None:
        self._agent_link_press = None

    def _on_agent_answer_click(
        self,
        gesture: Gtk.GestureClick,
        n_press: int,
        x: float,
        y: float,
    ) -> None:
        button = gesture.get_current_button()
        press = self._agent_link_press
        self._agent_link_press = None
        if button and button != Gdk.BUTTON_PRIMARY:
            return
        target = self._agent_link_at_coords(x, y)
        view = self._agent_answer_view
        if view is None or not self._link_release_is_click(view, press, target, n_press, x, y):
            return
        if isinstance(target, FootnoteLink):
            buffer = view.get_buffer()
            start, end = target.destination
            tag = buffer.get_tag_table().lookup('agent-note-destination')
            if tag is None:
                tag = buffer.create_tag('agent-note-destination', underline=Pango.Underline.DOUBLE)
            tag.set_priority(buffer.get_tag_table().get_size() - 1)
            buffer.remove_tag(tag, *buffer.get_bounds())
            position = buffer.get_iter_at_offset(start)
            buffer.apply_tag(tag, position, buffer.get_iter_at_offset(end))
            buffer.place_cursor(position)
            view.scroll_to_iter(position, 0.15, True, 0.0, 0.2)
            return
        if target == SEARCH_NEXT_PAGE_TARGET:
            return
        if isinstance(target, CourtListenerSearchResult):
            self._open_search_result(target)
        elif isinstance(target, CitedCaseLink):
            self._open_agent_cited_case_link(target)
        elif isinstance(target, StatuteLink):
            self._open_statute_link(target)
        elif isinstance(target, RuleLink):
            self._open_rule_link(target)
        elif isinstance(target, AgentExternalUrlLink):
            self._launch_external_url(target.url)
        elif isinstance(target, AuthorityQuoteAnchor):
            if self._agent_authority_view is not None:
                self._jump_to_authority_quote(self._agent_authority_view, target)
        elif (isinstance(target, QuoteTarget) and target.authority_type == 'prior_brief'
              and getattr(self, '_agent_brief_snapshot', None) is not None):
            self._open_prior_brief(target.prior_brief_id, target, snapshot=self._agent_brief_snapshot)
        elif target is not None:
            self._open_quote_target(target)

    def _open_search_result(self, result: CourtListenerSearchResult) -> None:
        OpenLawLensWindow._begin_reader_change(self)
        self._set_status(f"Opening {result.case_name}...")
        cache_generation = self._research_cache_generation
        self._case_load_generation += 1
        generation = self._case_load_generation
        self._set_reader_busy(True, f'Opening {result.case_name}…')
        self._start_background_worker(
            lambda: self.client.fetch_url(
                f"/api/rest/v4/clusters/{result.cluster_id}/",
                kind="clusters",
                still_current=lambda: (generation == self._case_load_generation
                                       and cache_generation == self._research_cache_generation),
            ),
            on_success=lambda cluster: self._finish_search_result_open(
                cluster,
                result.case_name,
                cache_generation,
            ) if generation == self._case_load_generation else False,
            on_error=lambda exc: self._apply_error(f"Unable to open {result.case_name}: {exc}")
            if generation == self._case_load_generation else False,
            handled_exceptions=(CourtListenerError,),
        )

    @reader_continuation
    def _finish_search_result_open(
        self,
        cluster: dict[str, Any],
        title: str,
        cache_generation: int,
    ) -> bool:
        if cache_generation != self._research_cache_generation:
            return False
        cluster_id = self.client.cache.upsert_cluster(cluster) or cluster_id_from_cluster(cluster)
        self._set_sidebar_clusters(
            self.client.cached_clusters(),
            select_cluster_id=cluster_id,
        )
        self._refresh_case_suggestion_index_async(force=True)
        if self.case_list.get_selected_row() is None:
            OpenLawLensWindow._new_reader_request(self)
            self._set_reader_busy(False)
            self._set_status(f"Cached {title}, but could not select the case.")
        else:
            self._set_status(f"Opened {title}.")
        return False

    def _open_quote_target(self, target: QuoteTarget) -> None:
        if target.authority_type == "socf":
            resolved = self._refresh_current_case_context()
            if resolved is None or str(resolved.path) != target.text_path:
                self._set_status("Quoted Statement of Case and Facts is no longer the current case.")
                return
            if self._quote_target_is_selected(target) and self._reader_text:
                self._highlight_reader_quote_target(target)
                return
            self._pending_quote_target = target
            self._open_current_case_socf()
            return
        if target.authority_type == "prior_brief":
            if self._quote_target_is_selected(target) and self._reader_text:
                self._highlight_reader_quote_target(target)
                return
            self._open_prior_brief(target.prior_brief_id, target)
            return
        authority_id = self._quote_target_authority_id(target)
        row = self._research_cache_authority_row(target.authority_type, authority_id)
        if row is None:
            self._set_status("Quoted authority is no longer in Research Cache.")
            return
        if self._quote_target_is_selected(target) and self._reader_text:
            self._highlight_reader_quote_target(target)
            return
        self._pending_quote_target = target
        if self.case_list.get_selected_row() is not row:
            self.case_list.select_row(row)

    def _open_prior_brief(
        self,
        brief_id: str,
        target: QuoteTarget | None = None,
        *, snapshot: PriorBriefLibrary | None = None,
    ) -> None:
        brief = (snapshot or self.prior_briefs).read(brief_id)
        if snapshot is not None and brief is None:
            self._set_status('Prior brief is unavailable in the session snapshot.')
            return
        added_to_cache = False
        cached_payload = self.client.cache.read_prior_brief(brief_id)
        if brief is None:
            try:
                brief = (
                    PriorBrief.from_json(cached_payload)
                    if isinstance(cached_payload, dict)
                    else None
                )
            except (TypeError, ValueError):
                brief = None
            if brief is None:
                self._set_status("Prior brief is no longer available in the Brief Library.")
                return
        elif cached_payload is None:
            added_to_cache = bool(
                self.client.cache.upsert_prior_brief(brief.to_json())
            )
            if added_to_cache:
                self._load_cached_cases()
        elif snapshot is None:
            live_payload = brief.to_json()
            cached_headings = cached_payload.get("heading_spans")
            if (
                str(cached_payload.get("sha256") or "") != brief.sha256
                or cached_headings != live_payload["heading_spans"]
            ):
                self.client.cache.upsert_prior_brief(
                    live_payload,
                    mark_dirty=False,
                )
        OpenLawLensWindow._display_prior_brief(
            self,
            brief,
            target=target,
            added_to_cache=added_to_cache,
        )

    def _display_prior_brief(
        self,
        brief: PriorBrief,
        *,
        target: QuoteTarget | None = None,
        added_to_cache: bool = False,
        set_status: bool = True,
        persist_position: bool = True,
    ) -> None:
        OpenLawLensWindow._begin_reader_change(self)
        self._reader_has_official_pagination = False
        self._reader_pagination_mode = READER_PAGINATION_NONE
        if not persist_position:
            clear_position_key = getattr(self, "_clear_reader_position_key", None)
            if clear_position_key is not None:
                clear_position_key()
        if hasattr(self, "case_list"):
            self.case_list.unselect_all()
        self._selected_cluster = None
        self._selected_statute = None
        self._selected_rule = None
        self._selected_agent_answer = None
        self._selected_prior_brief = brief
        if persist_position:
            self._set_reader_position_key("prior_brief", brief.brief_id)
        masthead = prior_brief_reader_masthead(brief)
        self._set_reader_header(masthead.title, None, None, masthead.metadata)
        if target is not None and target.end_offset > target.offset:
            self._pending_quote_target = target
        self._set_reader_text(
            brief.text, kind='brief', heading_levels=tuple(h.level for h in brief.heading_spans),
            style_spans=_prior_brief_style_spans(brief),
        )
        if hasattr(self, '_history'):
            self._commit_reader(('prior_brief', brief.brief_id), Brief(brief, persist_position))
        if set_status:
            self._set_status(
                f"Opened prior brief: {brief.title}."
                + (" Added to Research Cache." if added_to_cache else "")
            )

    def _update_prior_brief_cache_button(self, header_visible: bool = True) -> None:
        button = getattr(self, "reader_cache_prior_brief_button", None)
        if button is None:
            return
        brief = getattr(self, "_selected_prior_brief", None)
        cached = False
        if brief is not None:
            try:
                cached = self.client.cache.read_prior_brief(brief.brief_id) is not None
            except (OSError, ValueError, TypeError, sqlite3.Error):
                cached = False
        available = bool(header_visible and brief is not None and not cached)
        button.set_visible(available)
        button.set_sensitive(available)

    def _on_cache_prior_brief_clicked(self, _button: Gtk.Button) -> None:
        brief = getattr(self, "_selected_prior_brief", None)
        if brief is None:
            self._set_status("Open a prior brief before adding it to the Research Cache.")
            return
        try:
            if self.client.cache.read_prior_brief(brief.brief_id) is not None:
                self._update_prior_brief_cache_button()
                self._set_status(
                    f"Prior brief is already in the Research Cache: {brief.title}."
                )
                return
        except (OSError, ValueError, TypeError, sqlite3.Error):
            pass
        try:
            added = self.client.cache.upsert_prior_brief(brief.to_json())
        except (OSError, ValueError, TypeError, sqlite3.Error) as exc:
            self._set_status(f"Unable to add prior brief to the Research Cache: {exc}")
            return
        if not added:
            self._set_status("Unable to add prior brief to the Research Cache.")
            return
        self._load_cached_cases()
        self._update_prior_brief_cache_button()
        self._set_status(f"Added prior brief to Research Cache: {brief.title}.")

    def _on_save_prior_brief_clicked(self, _button: Gtk.Button) -> None:
        brief = self._selected_prior_brief
        if brief is None or not Path(brief.source_path).is_file():
            self._set_status("Original prior brief ODT is unavailable.")
            return
        dialog = Gtk.FileDialog(title="Save Prior Brief ODT")
        source_path = Path(brief.source_path)
        dialog.set_initial_name(source_path.name)
        self._prior_brief_save_dialogs = getattr(self, "_prior_brief_save_dialogs", 0) + 1
        dialog.save(self, None, self._on_save_prior_brief_ready, source_path)

    def _on_save_prior_brief_ready(
        self,
        dialog: Gtk.FileDialog,
        result: Gio.AsyncResult,
        source_path: Path,
    ) -> None:
        self._prior_brief_save_dialogs = max(0, getattr(self, "_prior_brief_save_dialogs", 0) - 1)
        try:
            destination = dialog.save_finish(result)
        except GLib.Error:
            return
        destination_path = destination.get_path() if destination is not None else None
        if not destination_path:
            self._set_status("Choose a local destination for the ODT.")
            return
        self._start_background_worker(
            lambda: shutil.copy2(source_path, Path(destination_path)),
            on_success=lambda _value: self._set_status(
                f"Saved prior brief ODT: {Path(destination_path).name}."
            ),
            on_error=lambda exc: self._set_status(f"Unable to save prior brief ODT: {exc}"),
            handled_exceptions=(OSError,),
        )

    @staticmethod
    def _quote_target_authority_id(target: QuoteTarget) -> str:
        if target.authority_type == "statute":
            return target.statute_id
        if target.authority_type == "rule":
            return target.rule_id
        if target.authority_type == "prior_brief":
            return target.prior_brief_id
        return target.cluster_id

    def _research_cache_authority_row(
        self,
        authority_type: str,
        authority_id: str,
    ) -> Gtk.ListBoxRow | None:
        index = 0
        while row := self.case_list.get_row_at_index(index):
            if (
                getattr(row, "_open_law_lens_authority_type", "") == authority_type
                and getattr(row, "_open_law_lens_authority_id", "") == authority_id
            ):
                return row
            index += 1
        return None

    def _quote_target_is_selected(self, target: QuoteTarget) -> bool:
        if target.authority_type == "socf":
            return bool(
                self._reader_position_key == ("socf", self._current_case_name)
                and self._current_case_socf_path is not None
                and str(self._current_case_socf_path) == target.text_path
            )
        if target.authority_type == "prior_brief":
            return bool(
                self._selected_prior_brief is not None
                and target.prior_brief_id == self._selected_prior_brief.brief_id
            )
        if target.authority_type == "statute":
            selected_id = str((self._selected_statute or {}).get("statute_id") or "")
            return bool(target.statute_id and selected_id == target.statute_id)
        if target.authority_type == "rule":
            selected_id = str((self._selected_rule or {}).get("rule_id") or "")
            return bool(target.rule_id and selected_id == target.rule_id)
        selected_id = cluster_id_from_cluster(self._selected_cluster or {})
        return bool(target.cluster_id and selected_id == target.cluster_id)

    def _jump_to_authority_quote(self, view: AuthorityReaderPayload, anchor: AuthorityQuoteAnchor) -> None:
        source = view.authority
        if source is None or not source.contains(anchor.matches):
            self._set_status('Quote links unavailable: the source ranges could not be verified.')
            return
        current = self._reader_authority_view
        if current is not None and current.authority.identity == source.identity:
            self._show_authority_quote(source.identity, anchor)
            return
        if isinstance(view, DocumentReaderPayload):
            OpenLawLensWindow._display_snapshot(self, view)
            self._show_authority_quote(source.identity, anchor)
            return
        # Update selection when a row exists, but never open or fetch through the sidebar.
        kind, authority_id = source.identity.kind, source.identity.authority_id
        row = self._research_cache_authority_row(kind, authority_id)
        suppress = self._suppress_sidebar_selection_lookup
        self._suppress_sidebar_selection_lookup = True
        try:
            self.case_list.select_row(row)
        finally:
            self._suppress_sidebar_selection_lookup = suppress
        self._pending_quote_target = None
        if isinstance(view, CaseReaderPayload):
            self._pending_auto_scholar_cluster_id = ''
            self._pending_auto_scholar_query = ''
            generation = self._begin_case_load(view.cluster)
            self._reader_authority_jump = (generation, source.identity, anchor)
            self._start_reader_payload_render(replace(view, generation=generation, cache_generation=-1))
        else:
            if kind == 'statute':
                self._open_statute_in_reader(view.data)
            else:
                self._open_rule_in_reader(view.data)
            self._show_authority_quote(source.identity, anchor)

    def _display_snapshot(self, view: DocumentReaderPayload) -> None:
        source = view.authority
        OpenLawLensWindow._begin_reader_change(self)
        self._clear_reader_position_key()
        self.case_list.unselect_all()
        self._selected_cluster = self._selected_statute = self._selected_rule = None
        self._selected_agent_answer = self._selected_prior_brief = None
        self._reader_has_official_pagination = False
        self._reader_pagination_mode = READER_PAGINATION_NONE
        self._pending_quote_target = None
        self._set_reader_header(source.title, None, None, 'Snapshot at question time')
        self._set_reader_text(source.text, kind=source.identity.kind, rendered_snapshot=True)
        if hasattr(self, '_history'):
            self._commit_reader(('snapshot:' + source.identity.kind, source.identity.fingerprint), view)

    def _show_authority_quote(self, identity: AuthorityIdentity, anchor: AuthorityQuoteAnchor) -> None:
        view = self._reader_authority_view
        if (view is None or view.authority.identity != identity
                or not view.authority.contains(anchor.matches)):
            self._set_status('Quote links unavailable: the displayed source changed.')
            return
        self._close_reader_find(clear_entry=True)
        self._authority_quote_position_generation = self._case_load_generation
        if len(anchor.matches) > 1:
            self._reader_find_verified_quote = True
            self._reader_find_matches = list(anchor.matches)
            self._reader_find_index = 0
            self._reader_find_entry.set_editable(False)
            self._reader_find_entry.set_placeholder_text('Verified quotation matches')
            self._reader_find_bar.set_visible(True)
            self._update_reader_find_count()
            self._set_status(f'{len(anchor.matches)} verified matches in this authority.')
        self._highlight_linked_reader_range(*anchor.matches[0], authority=True)

    def _highlight_reader_quote_target(self, target: QuoteTarget) -> None:
        if self._reader_highlight_tag is None:
            return
        spans = quote_match_spans(self._reader_text, target.phrase)
        if not spans:
            self.reader_buffer.remove_tag(self._reader_highlight_tag, self.reader_buffer.get_start_iter(),
                                          self.reader_buffer.get_end_iter())
            self._set_status("Quoted phrase was not found in the loaded authority text.")
            return
        self._highlight_linked_reader_range(*min(spans, key=lambda span: abs(span[0] - target.offset)))

    def _highlight_linked_reader_range(self, start: int, end: int, *, authority: bool = False) -> None:
        tag = self._reader_highlight_tag
        buffer = self.reader_buffer
        buffer.remove_tag(tag, buffer.get_start_iter(), buffer.get_end_iter())
        start_iter = buffer.get_iter_at_offset(start)
        cursor = start
        if authority:
            tag.set_priority(buffer.get_tag_table().get_size() - 1)
            for a, b in self._reader_authority_view.authority.markers:
                if start < a and b < end:
                    buffer.apply_tag(tag, buffer.get_iter_at_offset(cursor), buffer.get_iter_at_offset(a))
                    cursor = b
        buffer.apply_tag(tag, buffer.get_iter_at_offset(cursor), buffer.get_iter_at_offset(end))
        buffer.place_cursor(start_iter)
        # Wait for the reader header and wrapped lines to acquire their new
        # sizes. A scroll during set_text can land pages short of the quote.
        GLib.idle_add(self._scroll_linked_quote, self._case_load_generation, navigate(self), start, 0)

    def _scroll_linked_quote(self, generation: int, serial: int, start: int, attempt: int) -> bool:
        if generation != self._case_load_generation or serial != self._reader_navigation:
            return False
        mark = self.reader_buffer.get_insert()
        position = self.reader_buffer.get_iter_at_mark(mark)
        if position.get_offset() != start:
            return False
        view = self.reader_view
        if attempt:
            line = view.get_iter_location(position)
            visible = view.get_visible_rect()
            if visible.y <= line.y and line.y + max(1, line.height) <= visible.y + visible.height:
                return False
        view.scroll_to_mark(mark, 0.15, True, 0.0, 0.2)
        if attempt + 1 < READER_SCROLL_MAX_ATTEMPTS:
            GLib.timeout_add(
                READER_SCROLL_RETRY_MS, self._scroll_linked_quote,
                generation, serial, start, attempt + 1,
            )
        return False

    def _on_agent_terminal_style_changed(self, *_args: object) -> None:
        if self._agent_terminal is not None:
            _apply_terminal_theme(self._agent_terminal)

    def _on_agent_terminal_key_pressed(
        self,
        _controller: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        state: Gdk.ModifierType,
    ) -> bool:
        terminal = self._agent_terminal
        if Vte is None or terminal is None:
            return False
        required = Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK
        if state & required != required:
            return False
        if keyval in (Gdk.KEY_C, Gdk.KEY_c):
            terminal.copy_clipboard_format(Vte.Format.TEXT)
            return True
        if keyval in (Gdk.KEY_V, Gdk.KEY_v):
            terminal.paste_clipboard()
            return True
        return False

    def _stop_agent(self) -> None:
        if getattr(self, '_law_session', None) is not None:
            self._law_session.close()
            self._law_session = None
        self._agent_setup_generation = getattr(self, "_agent_setup_generation", 0) + 1
        if self._agent_pid is not None:
            try:
                os.kill(self._agent_pid, signal.SIGTERM)
            except OSError:
                pass
            self._agent_pid = None
        self._agent_active = False
        self._invalidate_agent_followup()
        remove_followup_runtime(getattr(self, "_agent_followup_runtime_dir", None))
        self._agent_followup_runtime_dir = None
        self._sync_agent_subviews()


class _AgentAnswerTextFormatter:
    """Reuse pure text transforms without passing a GTK window to a worker."""

    _render_inline_markdown = OpenLawLensWindow._render_inline_markdown
    _render_markdown_text = OpenLawLensWindow._render_markdown_text

    def format_authority(self, text: str) -> tuple[str, list[tuple[int, int, str]], list[int]]:
        return self._render_markdown_text(text)

    def format(self, text: str) -> tuple[str, list[tuple[int, int, str]], list[int]]:
        display, quote_map = OpenLawLensWindow._remove_direct_quote_marks(
            text, extract_quoted_phrases(text),
        )
        rendered, spans, markdown_map = self._render_markdown_text(display)
        return rendered, spans, [markdown_map[offset] for offset in quote_map]


def install_reader_accelerators(app: Gtk.Application) -> None:
    for _, name, key, _icon in READER_DIRECTIONS:
        app.set_accels_for_action('win.reader_' + name.lower(), [f'<Alt>{key}'])


class OpenLawLensApp(Adw.Application):
    def __init__(self) -> None:
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
        )
        self._resource_context = contextlib.ExitStack()
        self._installed_bundled_icon_path = False
        self.connect("activate", self._on_activate)
        self.connect("command-line", self._on_command_line)
        self.connect("startup", self._start_zen_companion)
        self.connect("shutdown", self._on_shutdown)
        self.add_main_option(
            "open-authority",
            0,
            GLib.OptionFlags.NONE,
            GLib.OptionArg.STRING,
            "Open authority text after launching the app",
            "TEXT",
        )
        for name, help_text in (
            ("argument-analysis", f"Open {argument_analysis.FEATURE_LABEL}: rb, aob, or motion"),
            ("brief-prep", "Legacy analysis selector"),
            ("case-dir", "Absolute case folder for filing review"),
        ):
            flags = GLib.OptionFlags.HIDDEN if name == "brief-prep" else GLib.OptionFlags.NONE
            self.add_main_option(name, 0, flags, GLib.OptionArg.STRING, help_text, "TEXT")
        self._install_actions()
        install_reader_accelerators(self)
        self.set_accels_for_action("win.focus_citation", ["<Primary>l"])
        self.set_accels_for_action("win.focus_law_question", ["<Primary>q"])
        self.set_accels_for_action("win.focus_brief_search", ["<Primary>s"])
        self.set_accels_for_action("win.show_shortcuts", ["F1"])

    def _install_bundled_icon_path(self) -> None:
        if self._installed_bundled_icon_path:
            return
        display = Gdk.Display.get_default()
        if display is None:
            return
        icons_ref = resources.files(__package__).joinpath("icons")
        icons_path = self._resource_context.enter_context(resources.as_file(icons_ref))
        Gtk.IconTheme.get_for_display(display).add_search_path(str(icons_path))
        self._installed_bundled_icon_path = True

    def _start_zen_companion(self, _app: Adw.Application) -> None:
        from .zen_bridge import start_lease

        self._resource_context.callback(start_lease().set)

    def _on_shutdown(self, _app: Adw.Application) -> None:
        self._resource_context.close()

    def _install_actions(self) -> None:
        open_authority = Gio.SimpleAction.new("open_authority", GLib.VariantType.new("s"))
        open_authority.connect(
            "activate",
            self._on_open_authority,
        )
        self.add_action(open_authority)

        submit_speech_law_question = Gio.SimpleAction.new("submit_speech_law_question", None)
        submit_speech_law_question.connect(
            "activate",
            self._on_submit_speech_law_question,
        )
        self.add_action(submit_speech_law_question)

        focus_agent_followup = Gio.SimpleAction.new("focus_agent_followup", None)
        focus_agent_followup.connect(
            "activate",
            self._on_focus_agent_followup,
        )
        self.add_action(focus_agent_followup)

        submit_speech_agent_followup = Gio.SimpleAction.new(
            "submit_speech_agent_followup", None
        )
        submit_speech_agent_followup.connect(
            "activate",
            self._on_submit_speech_agent_followup,
        )
        self.add_action(submit_speech_agent_followup)

    def _on_activate(self, _app: Adw.Application) -> None:
        install_bundled_icons = getattr(self, "_install_bundled_icon_path", None)
        if install_bundled_icons is not None:
            install_bundled_icons()
        window = self._main_window()
        self._open_startup_authority_if_requested(window)

    def _on_command_line(
        self,
        _app: Adw.Application,
        command_line: Gio.ApplicationCommandLine,
    ) -> int:
        options = command_line.get_options_dict()
        def option(name: str) -> str | None:
            value = options.lookup_value(name, GLib.VariantType.new("s"))
            return value.get_string() if value is not None else None

        authority = option("open-authority")
        open_text = (authority or "").strip()
        install_bundled_icons = getattr(self, "_install_bundled_icon_path", None)
        if install_bundled_icons is not None:
            install_bundled_icons()
        window = self._main_window()
        kind, legacy, case_dir = (option(name) for name in ("argument-analysis", "brief-prep", "case-dir"))
        if any(value is not None for value in (kind, legacy, case_dir)):
            window.present()
            accepted = False
            try:
                variant, path, restricted = argument_analysis.parse_selection(kind, legacy, case_dir, authority)
            except argument_analysis.AnalysisError as exc:
                window._set_composer_error(str(exc))
            else:
                accepted = window.request_argument_analysis(variant, path, legacy_dismissal=restricted)
            # Reports dispatch only, never completion or model launch.
            selector = "brief-prep" if legacy is not None and kind is None else "argument-analysis"
            receipt = f"{selector}: {'requested' if accepted else 'rejected'}"
            if command_line.get_is_remote():
                remote_print = getattr(command_line, "print_literal", None)
                if remote_print is not None:
                    remote_print(receipt + "\n")
            else:
                try:
                    print(receipt, flush=True)
                except OSError:
                    pass
            return 0 if accepted else 2
        if open_text:
            window.show_open_authority_pending()
            GLib.idle_add(window.open_authority_text, open_text, window._case_load_generation)
        else:
            self._open_startup_authority_if_requested(window)
        return 0

    def _open_startup_authority_if_requested(self, window: OpenLawLensWindow) -> None:
        open_text = pop_open_authority_request()
        if open_text:
            window.show_open_authority_pending()
            GLib.idle_add(window.open_authority_text, open_text, window._case_load_generation)

    def _main_window(self) -> OpenLawLensWindow:
        active = self.get_active_window()
        if isinstance(active, OpenLawLensWindow):
            return active
        for window in self.get_windows():
            if isinstance(window, OpenLawLensWindow):
                window.present()
                return window
        window = OpenLawLensWindow(self)
        window.present()
        return window

    def _on_submit_speech_law_question(
        self,
        _action: Gio.SimpleAction,
        _parameter: GLib.Variant | None,
    ) -> None:
        self._main_window().submit_speech_question()

    def _on_focus_agent_followup(
        self,
        _action: Gio.SimpleAction,
        _parameter: GLib.Variant | None,
    ) -> None:
        self._main_window()._focus_agent_followup_entry()

    def _on_submit_speech_agent_followup(
        self,
        _action: Gio.SimpleAction,
        _parameter: GLib.Variant | None,
    ) -> None:
        self._main_window().submit_speech_followup()

    def _on_open_authority(
        self,
        _action: Gio.SimpleAction,
        parameter: GLib.Variant | None,
    ) -> None:
        if parameter is None:
            return
        self._main_window().open_authority_text(parameter.get_string())


def main(argv: list[str] | None = None) -> int:
    app = OpenLawLensApp()
    run_argv = None if argv is None else [sys.argv[0], *argv]
    return int(app.run(run_argv))
