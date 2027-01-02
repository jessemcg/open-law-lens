from __future__ import annotations

import html
import json
import os
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Iterator

from .argument_analysis import AnalysisProvenance, PrepProvenance
from .authority_qa import AuthorityQA
from .cache import JsonCache, cluster_id_from_cluster, normalize_citation, resource_id_from_url
from .case_titles import cluster_short_title_value, normalize_case_title
from .citation_model import (
    canonicalize_cluster_citations,
    canonicalize_lookup_result,
    cluster_year,
    official_citation_from_cluster,
    official_citation_from_parts,
    official_citation_parts_from_cluster,
    official_citation_parts_from_text,
)
from .external_import import repair_reporter_only_imported_cluster
from .import_text import basic_external_opinion_html, clean_imported_opinion_text
from .opinion_formatting import (
    DisplayStyleSpan,
    HeadingEvidence,
    infer_opinion_heading_spans,
    is_flat_opinion_text,
    regroup_flat_opinion_text,
)
from .storage import (
    external_import_matches_lookup as _external_import_matches_lookup,
    filter_lookup_result_for_citation as _filter_lookup_result_for_citation,
    filter_lookup_result_to_official_citation as _filter_lookup_result_to_official_citation,
    lookup_result_had_clusters as _lookup_result_had_clusters,
    repair_lookup_result_clusters as _repair_lookup_result_clusters,
)
from .text_formatting import quote_stack_replacements

from .paths import RESOURCE_ROOT as PROJECT_ROOT, data_root, library_path

PROJECT_LIBRARY_DIR = data_root() / "library"
DEFAULT_LIBRARY_DB = PROJECT_LIBRARY_DIR / "open_law_lens.sqlite3"
SCHEMA_VERSION = "4"
TAVILY_OPINIONS_MIGRATED_KEY = "tavily_opinions_migrated_v1"
OFFICIAL_CITATION_ONLY_NORMALIZED_KEY = "official_citation_only_normalized_v2"
CASE_TITLES_NORMALIZED_KEY = "case_titles_normalized_v4"
REPORTER_ONLY_IMPORTED_NAMES_NORMALIZED_KEY = "imported_case_names_normalized_v2"
RESEARCH_SET_SLIP_PAYLOAD_KEY = "_open_law_lens_slip_opinion"
TEXT_FIELDS = (
    "html_with_citations",
    "plain_text",
    "html",
    "html_lawbox",
    "html_columbia",
    "html_anon_2020",
    "xml_harvard",
)
RAW_STAR_PAGE_MARKER_RE = re.compile(
    r"(?<![\w\[])\*(?:Page\s+)?(?P<label>\d{2,5})(?!\d)"
)
BRACKETED_STAR_PAGE_MARKER_RE = re.compile(r"\[\*(?P<label>\d{1,5})\]")

CP1252_CONTROL_TRANSLATION = str.maketrans(
    {
        "\u0080": "\u20ac",
        "\u0082": "\u201a",
        "\u0083": "\u0192",
        "\u0084": "\u201e",
        "\u0085": "\u2026",
        "\u0086": "\u2020",
        "\u0087": "\u2021",
        "\u0088": "\u02c6",
        "\u0089": "\u2030",
        "\u008a": "\u0160",
        "\u008b": "\u2039",
        "\u008c": "\u0152",
        "\u008e": "\u017d",
        "\u0091": "\u2018",
        "\u0092": "\u2019",
        "\u0093": "\u201c",
        "\u0094": "\u201d",
        "\u0095": "\u2022",
        "\u0096": "\u2013",
        "\u0097": "\u2014",
        "\u0098": "\u02dc",
        "\u0099": "\u2122",
        "\u009a": "\u0161",
        "\u009b": "\u203a",
        "\u009c": "\u0153",
        "\u009e": "\u017e",
        "\u009f": "\u0178",
    }
)


def library_db_path() -> Path:
    return library_path()


def _utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _json_loads(value: str) -> Any:
    return json.loads(value)


def decode_cp1252_control_chars(value: str) -> str:
    return value.translate(CP1252_CONTROL_TRANSLATION)


def _opinion_import_text(opinion: dict[str, Any]) -> str:
    for field in TEXT_FIELDS:
        value = opinion.get(field)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _cluster_title(cluster: dict[str, Any]) -> str:
    title = cluster_short_title_value(cluster)
    if title:
        return title
    cluster_id = cluster_id_from_cluster(cluster)
    return f"Cluster {cluster_id}" if cluster_id else "Untitled case"


def _cluster_citation_line(cluster: dict[str, Any]) -> str:
    return official_citation_from_cluster(cluster)


def _citation_text_from_dict(citation: dict[str, Any]) -> str:
    pieces = [
        str(piece).strip()
        for piece in (citation.get("volume"), citation.get("reporter"), citation.get("page"))
        if str(piece).strip()
    ]
    return " ".join(pieces)


def _case_number_from_cluster_payload(cluster: dict[str, Any]) -> str:
    candidates: list[object] = [
        cluster.get("docket_number"),
        cluster.get("docketNumber"),
        cluster.get("case_number"),
        cluster.get("caseNumber"),
        cluster.get("slug"),
        cluster.get("absolute_url"),
    ]
    docket = cluster.get("docket")
    if isinstance(docket, dict):
        candidates.extend(
            [
                docket.get("docket_number"),
                docket.get("docketNumber"),
                docket.get("case_number"),
                docket.get("caseNumber"),
            ]
        )
    for candidate in candidates:
        if not isinstance(candidate, str):
            continue
        match = re.search(r"\b([A-Z]\d{6})\b", candidate, flags=re.IGNORECASE)
        if match:
            return match.group(1).upper()
    return ""


@dataclass(frozen=True)
class DurableCaseMatch:
    """A durable, officially paginated library case that conservatively
    reconciles an incoming CourtListener cluster under another identity."""

    cluster_id: str
    title: str
    official_citation: str
    cluster: dict[str, Any]
    text: str
    marker_count: int
    source_url: str
    footnote_spans: tuple[FootnoteSpan, ...] = ()


@dataclass(frozen=True)
class PageMarker:
    page_label: str
    marker_text: str
    start_offset: int
    end_offset: int
    source_field: str


@dataclass(frozen=True)
class FootnoteSpan:
    start_offset: int
    end_offset: int
    individual: bool


@dataclass(frozen=True)
class ReaderElement:
    """Source evidence only; never persisted or used for edition identity."""
    kind: str
    start: int
    end: int
    label: str = ""
    fragment: str = ""
    target: str = ""
    matched: bool = True
    label_end: int | None = None


@dataclass(frozen=True)
class DisplayText:
    text: str
    source_field: str
    page_markers: list[PageMarker]
    style_spans: list[DisplayStyleSpan] = field(default_factory=list)
    footnote_spans: tuple[FootnoteSpan, ...] = ()
    reader_elements: tuple[ReaderElement, ...] = ()
    reader_provider: str = ""
    heading_evidence: HeadingEvidence | None = field(default=None, repr=False, compare=False)


def join_opinion_displays(displays: list[DisplayText]) -> tuple[str, tuple[FootnoteSpan, ...]]:
    """Join existing display text unchanged and carry exact footnote offsets."""
    texts: list[str] = []
    spans: list[FootnoteSpan] = []
    offset = 0
    for display in displays:
        if not display.text:
            continue
        spans.extend(replace(span, start_offset=offset + span.start_offset,
                             end_offset=offset + span.end_offset) for span in display.footnote_spans)
        texts.append(display.text)
        offset += len(display.text) + 2  # separator between opinions
    combined = "\n\n".join(texts)
    leading = len(combined) - len(combined.lstrip())
    text = combined.strip()
    return text, tuple(replace(span, start_offset=max(0, span.start_offset - leading),
                               end_offset=min(len(text), span.end_offset - leading))
                       for span in spans if span.start_offset < leading + len(text) and span.end_offset > leading)


@dataclass(frozen=True)
class LibraryPruneCandidate:
    cluster_id: str
    title: str
    citation_text: str
    opinion_count: int
    marker_count: int
    eligible: bool
    official_citation: str
    reason: str


@dataclass(frozen=True)
class LibraryPruneResult:
    backup_path: Path | None
    pruned: list[LibraryPruneCandidate]
    kept_count: int


@dataclass(frozen=True)
class InvalidResearchSet:
    set_id: int
    name: str
    uncited_case_titles: tuple[str, ...]


@dataclass(frozen=True)
class MissingCitationAudit:
    cases: list[LibraryPruneCandidate]
    retained_case_count: int
    attached_opinion_count: int
    orphan_opinion_count: int
    orphan_marker_count: int
    lookup_result_count: int
    reparented_opinion_count: int
    repaired_case_reference_count: int
    invalid_research_sets: list[InvalidResearchSet]


@dataclass(frozen=True)
class MissingCitationPruneResult:
    backup_path: Path | None
    pruned: list[LibraryPruneCandidate]
    kept_count: int
    removed_attached_opinion_count: int
    removed_orphan_opinion_count: int
    removed_orphan_marker_count: int
    rewritten_lookup_result_count: int
    reparented_opinion_count: int
    repaired_case_reference_count: int
    removed_research_sets: list[InvalidResearchSet]


@dataclass(frozen=True)
class _MissingCitationCleanupState:
    audit: MissingCitationAudit
    uncited_case_ids: set[str]
    retained_case_ids: set[str]
    attached_opinion_ids: set[str]
    orphan_opinion_ids: set[str]
    retained_opinion_ids: set[str]
    repaired_opinion_parents: dict[str, str]


@dataclass(frozen=True)
class ResearchSetItem:
    item_type: str
    authority_id: str
    title: str
    citation: str
    payload: dict[str, Any]
    position: int
    agent_selected: bool


@dataclass(frozen=True)
class ResearchSet:
    set_id: int
    name: str
    created_at: str
    updated_at: str
    last_accessed: str
    item_count: int
    case_count: int
    statute_count: int
    rule_count: int
    agent_answer_count: int
    prior_brief_count: int = 0
    items: list[ResearchSetItem] = field(default_factory=list)


class _DisplayTextExtractor(HTMLParser):
    BLOCK_TAGS = {"p", "div", "li", "tr", "h1", "h2", "h3", "h4", "center", "author"}
    SEMANTIC_HEADING_TAGS = {"h2", "h3", "h4"}
    EXCLUDED = {'blockquote', 'q', 'quote', 'ul', 'ol', 'li', 'dl', 'list', 'item', 'cite'}
    EVIDENCE = EXCLUDED | {'em', 'i', 'strong', 'b', 'heading', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}

    def __init__(self, source_field: str) -> None:
        super().__init__()
        self.source_field = source_field
        self.parts: list[str] = []
        self.page_markers: list[PageMarker] = []
        self.style_spans: list[DisplayStyleSpan] = []
        self._hint_stack: list[tuple[str, int]] = []
        self._hints: list[tuple[str, int, int]] = []
        self._invalid_hints = False
        self._semantic_headings: list[tuple[str, int | None]] = []
        self._note_tags: list[tuple[str, int | None, bool]] = []
        self.footnote_spans: list[FootnoteSpan] = []
        self._pending_note_label = ""
        self._in_footnotemark = False
        self._reader_stack: list[tuple[str, ReaderElement | None]] = []
        self._reader_elements: list[ReaderElement] = []
        self._reader_labels: dict[int, tuple[str, int]] = {}
        self._page_label: str | None = None
        self._page_text_parts: list[str] = []
        self._pending_space = False
        self._pending_break = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        self._start_reader_element(tag, attr_map)
        if tag in self.EVIDENCE:
            self._hint_stack.append((tag, len(self.parts)))
        if tag == "footnotemark":
            self._in_footnotemark = True
        if tag == "footnote":
            self._queue_block_break()
            # The first paragraph may queue another break. Emit its label only
            # when we actually write text, so it stays beside that paragraph.
            self._pending_note_label = (attr_map.get("label") or "").strip()
        if tag in {"div", "footnote"}:
            classes = (attr_map.get("class") or "").split()
            individual = tag == "footnote" or "footnote" in classes
            start = len("".join(self.parts)) if individual or "footnotes" in classes else None
            self._note_tags.append((tag, start, individual))
        if tag == "page-number" or self._is_star_pagination(tag, attr_map):
            self._start_page_marker(attr_map)
            return
        if tag == "br":
            self._queue_block_break()
            return
        if tag in self.BLOCK_TAGS:
            self._queue_block_break()
        if tag in self.SEMANTIC_HEADING_TAGS:
            self._semantic_headings.append((tag, None))

    def _start_reader_element(self, tag: str, attrs: dict[str, str | None]) -> None:
        if tag not in {'a', 'sup', 'div', 'footnote', 'footnotemark', 'p'}:
            return
        classes = (attrs.get('class') or '').split()
        fragment = attrs.get('id') or attrs.get('name') or ''
        href = attrs.get('href') or ''
        target = href[1:] if href.startswith('#') else ''
        kind = ''
        label = ''
        if tag == 'a' and 'page-label' in classes:
            kind, label = 'page', (attrs.get('data-label') or '').strip()
        elif tag == 'footnote' or (tag == 'div' and 'footnote' in classes):
            # Only <footnote> synthesizes a label. In CAP HTML the div's
            # label corroborates a number printed by its child backlink.
            kind = 'deferred-note' if tag == 'footnote' else 'note'
            label = (attrs.get('label') or '').strip()
        elif tag == 'div' and 'footnotes' in classes:
            kind = 'wrapper'
        elif tag == 'footnotemark' or (tag == 'a' and 'footnote' in classes):
            kind = 'mark'
        elif tag == 'sup':
            kind = 'sup'
        elif tag == 'a' and (target or fragment):
            kind = 'anchor'
        elif tag in {'p', 'div'} and fragment:
            kind = 'paragraph' if tag == 'p' else 'container'
        # Pending breaks and deferred labels are emitted after this boundary.
        element = ReaderElement(kind, len(self.parts), 0, label, fragment, target) if kind else None
        self._reader_stack.append((tag, element))

    def _close_reader_elements(self, tag: str | None) -> None:
        if tag is not None and tag not in {'a', 'sup', 'div', 'footnote', 'footnotemark', 'p'}:
            return
        for i in reversed(range(len(self._reader_stack))):
            if tag is None or self._reader_stack[i][0] == tag:
                for j, (_, element) in enumerate(self._reader_stack[i:]):
                    if element:
                        self._reader_elements.append(replace(
                            element, end=len(self.parts), matched=tag is not None and j == 0))
                del self._reader_stack[i:]
                if tag is not None:
                    break

    @staticmethod
    def _part_range(text: str, offsets: list[int], first: int, last: int) -> tuple[int, int]:
        start, end = offsets[first], min(len(text), offsets[last])
        while start < end and text[start].isspace():
            start += 1
        while end > start and text[end - 1].isspace():
            end -= 1
        return start, end

    def _reader_ranges(self, text: str, offsets: list[int]) -> tuple[ReaderElement, ...]:
        self._close_reader_elements(None)
        result = []
        for element in self._reader_elements:
            start, end = self._part_range(text, offsets, element.start, element.end)
            if start < end:
                emitted = self._reader_labels.get(start)
                if emitted and element.kind == 'page':
                    start = emitted[1] + 1
                if element.kind == 'deferred-note':
                    element = replace(element, kind='note')
                    if element.label:
                        if emitted and emitted[0] == element.label:
                            element = replace(element, label_end=emitted[1])
                        else:
                            element = replace(element, matched=False)
                elif element.kind in {'mark', 'sup'}:
                    element = replace(element, label=text[start:end].removeprefix('[').removesuffix(']'),
                                      label_end=end)
                result.append(replace(element, start=start, end=end))
        return tuple(sorted(result, key=lambda e: (e.start, -e.end)))

    def handle_endtag(self, tag: str) -> None:
        self._close_reader_elements(tag)
        if tag in self.EVIDENCE:
            if not self._hint_stack or self._hint_stack[-1][0] != tag:
                self._invalid_hints = True
            else:
                _, start = self._hint_stack.pop()
                self._hints.append((tag, start, len(self.parts)))
        if tag == "footnotemark":
            self._in_footnotemark = False
        if tag == "footnote":
            self._pending_note_label = ""
            self._queue_block_break()
        if tag in {"div", "footnote"}:
            for index in range(len(self._note_tags) - 1, -1, -1):
                if self._note_tags[index][0] == tag:
                    self._finish_note_tags(index, matched=True)
                    break
        if tag in {"page-number", "span"} and self._page_label is not None:
            self._finish_page_marker()
            return
        if tag in self.SEMANTIC_HEADING_TAGS:
            self._finish_semantic_heading(tag)
        if tag in self.BLOCK_TAGS:
            self._queue_block_break()

    def handle_data(self, data: str) -> None:
        if self._page_label is not None:
            self._page_text_parts.append(data)
            return
        if self._in_footnotemark and data.strip():
            data = f"[{data.strip()}]"
        self._append_data(data)

    def _heading_evidence(self, text: str, offsets: list[int]) -> HeadingEvidence | None:
        if self._invalid_hints or self._hint_stack:
            return None
        ranges = []
        for tag, first, last in self._hints:
            a, b = self._part_range(text, offsets, first, last)
            if a < b and (tag in self.EXCLUDED or b - a <= 180):
                ranges.append(('exclude' if tag in self.EXCLUDED else tag, a, b))
        return HeadingEvidence(text, tuple(ranges))

    def display_text(self) -> DisplayText:
        while self._semantic_headings:
            self._finish_semantic_heading(self._semantic_headings[-1][0])
        self._finish_note_tags(0, matched=False)
        text = "".join(self.parts).strip()
        offsets = [0]
        for part in self.parts:
            offsets.append(offsets[-1] + len(part))
        return DisplayText(
            text=text,
            source_field=self.source_field,
            page_markers=self.page_markers,
            style_spans=self.style_spans,
            footnote_spans=tuple(self.footnote_spans),
            reader_elements=self._reader_ranges(text, offsets),
            heading_evidence=self._heading_evidence(text, offsets),
        )

    def _finish_note_tags(self, index: int, *, matched: bool) -> None:
        tags = self._note_tags[index:]
        del self._note_tags[index:]
        for relative, (_, start, individual) in enumerate(tags):
            if start is not None:
                end = len("".join(self.parts))
                if start < end:
                    self.footnote_spans.append(FootnoteSpan(start, end, individual and matched and relative == 0))

    def _append_data(self, data: str) -> None:
        if not data:
            return
        data = decode_cp1252_control_chars(data)
        has_leading_space = data[:1].isspace()
        has_trailing_space = data[-1:].isspace()
        text = re.sub(r"\s+", " ", data.strip())
        if not text:
            if self._has_text() and not self._ends_with_break():
                self._pending_space = True
            return
        if has_leading_space:
            self._pending_space = True
        self._append_text(text)
        if has_trailing_space:
            self._pending_space = True

    def _append_text(self, text: str) -> int:
        self._flush_pending(text[:1])
        if self._pending_note_label:
            start = len(''.join(self.parts))
            self._reader_labels[start] = (self._pending_note_label, start + len(self._pending_note_label) + 2)
            self.parts.append(f"[{self._pending_note_label}] ")
            self._pending_note_label = ""
        start = len("".join(self.parts))
        if self._semantic_headings and self._semantic_headings[-1][1] is None:
            tag, _heading_start = self._semantic_headings[-1]
            self._semantic_headings[-1] = (tag, start)
        self.parts.append(text)
        return start

    def _append_marker_text(self, marker_text: str) -> int:
        return self._append_text(marker_text)

    def _start_page_marker(self, attr_map: dict[str, str | None]) -> None:
        label = attr_map.get("label")
        self._page_label = label.strip() if isinstance(label, str) else ""
        self._page_text_parts = []

    def _finish_page_marker(self) -> None:
        raw_text = decode_cp1252_control_chars(html.unescape("".join(self._page_text_parts))).strip()
        label = _page_marker_label(self._page_label or raw_text)
        if label:
            marker_text = f"[*{label}]"
            start = self._append_marker_text(marker_text)
            end = start + len(marker_text)
            self.page_markers.append(
                PageMarker(
                    page_label=label,
                    marker_text=marker_text,
                    start_offset=start,
                    end_offset=end,
                    source_field=self.source_field,
                )
            )
        self._page_label = None
        self._page_text_parts = []

    def _finish_semantic_heading(self, tag: str) -> None:
        matching_index = next(
            (
                index
                for index in range(len(self._semantic_headings) - 1, -1, -1)
                if self._semantic_headings[index][0] == tag
            ),
            None,
        )
        if matching_index is None:
            return
        _tag, start = self._semantic_headings.pop(matching_index)
        end = len("".join(self.parts))
        if start is not None and end > start:
            self.style_spans.append(
                DisplayStyleSpan(
                    kind="heading",
                    start_offset=start,
                    end_offset=end,
                )
            )

    @staticmethod
    def _is_star_pagination(tag: str, attr_map: dict[str, str | None]) -> bool:
        class_value = attr_map.get("class")
        if tag != "span" or not isinstance(class_value, str):
            return False
        return "star-pagination" in class_value.split()

    def _queue_block_break(self) -> None:
        if self._has_text() and not self._ends_with_break():
            self._pending_break = True
        self._pending_space = False

    def _flush_pending(self, next_char: str) -> None:
        if self._pending_break:
            self._trim_trailing_spaces()
            if self._has_text() and not self._ends_with_break():
                self.parts.append("\n\n")
            self._pending_break = False
            self._pending_space = False
            return
        if self._pending_space and self._should_insert_space(next_char):
            self.parts.append(" ")
        self._pending_space = False

    def _should_insert_space(self, next_char: str) -> bool:
        if not self.parts or not next_char:
            return False
        previous = self.parts[-1][-1:] if self.parts[-1] else ""
        if not previous or previous.isspace():
            return False
        return next_char not in ".,;:)]}?!"

    def _trim_trailing_spaces(self) -> None:
        while self.parts and self.parts[-1] == "":
            self.parts.pop()
        if self.parts:
            self.parts[-1] = self.parts[-1].rstrip(" ")

    def _has_text(self) -> bool:
        return bool("".join(self.parts).strip())

    def _ends_with_break(self) -> bool:
        return "".join(self.parts).endswith("\n\n")


def _page_marker_label(value: str) -> str:
    label = html.unescape(value).strip()
    label = re.sub(r"\s+", " ", label)
    label = label.lstrip("*").strip()
    label = re.sub(r"(?i)^page\s+", "", label).strip()
    return label


def _reconciliation_title_key(title: str) -> str:
    """Canonical normalized title key used by durable-case reconciliation."""
    return re.sub(r"\s+", " ", normalize_case_title(title or "").strip()).casefold()


def _research_set_normalized_name(name: str) -> str:
    return re.sub(r"\s+", " ", name.strip()).casefold()


def _normalize_raw_star_page_markers(display: DisplayText) -> DisplayText:
    if not display.text:
        return display
    existing_ranges = [
        (marker.start_offset, marker.end_offset)
        for marker in display.page_markers
    ]
    replacements: list[tuple[int, int, str, str]] = []
    for match in BRACKETED_STAR_PAGE_MARKER_RE.finditer(display.text):
        start, end = match.span()
        if any(range_start <= start < range_end for range_start, range_end in existing_ranges):
            continue
        label = _page_marker_label(match.group("label"))
        if not label:
            continue
        replacements.append((start, end, f"[*{label}]", label))
    for match in RAW_STAR_PAGE_MARKER_RE.finditer(display.text):
        start, end = match.span()
        if any(range_start <= start < range_end for range_start, range_end in existing_ranges):
            continue
        label = _page_marker_label(match.group(0))
        if not label:
            continue
        replacements.append((start, end, f"[*{label}]", label))
    replacements.sort(key=lambda replacement: replacement[0])
    if not replacements:
        return display

    parts: list[str] = []
    raw_markers: list[PageMarker] = []
    position = 0
    text_length = 0
    for start, end, marker_text, label in replacements:
        prefix = display.text[position:start]
        parts.append(prefix)
        text_length += len(prefix)
        marker_start = text_length
        parts.append(marker_text)
        text_length += len(marker_text)
        raw_markers.append(
            PageMarker(
                page_label=label,
                marker_text=marker_text,
                start_offset=marker_start,
                end_offset=marker_start + len(marker_text),
                source_field=display.source_field,
            )
        )
        position = end
    suffix = display.text[position:]
    parts.append(suffix)
    text = "".join(parts)

    def translated_offset(offset: int) -> int:
        translated = offset
        for start, end, marker_text, _label in replacements:
            if end <= offset:
                translated += len(marker_text) - (end - start)
                continue
            if start < offset < end:
                return start + max(0, min(offset - start, len(marker_text)))
        return translated

    page_markers = [
        PageMarker(
            page_label=marker.page_label,
            marker_text=marker.marker_text,
            start_offset=translated_offset(marker.start_offset),
            end_offset=translated_offset(marker.end_offset),
            source_field=marker.source_field,
        )
        for marker in display.page_markers
    ]
    page_markers.extend(raw_markers)
    page_markers.sort(key=lambda marker: marker.start_offset)
    return DisplayText(
        text=text,
        source_field=display.source_field,
        page_markers=page_markers,
        style_spans=[
            DisplayStyleSpan(
                kind=span.kind,
                start_offset=translated_offset(span.start_offset),
                end_offset=translated_offset(span.end_offset),
            )
            for span in display.style_spans
        ],
        **_translated_metadata(display, translated_offset, text),
    )


def _translated_metadata(display: DisplayText, translate: Callable[[int], int], text: str) -> dict[str, Any]:
    evidence = display.heading_evidence
    translated = None
    if evidence and evidence.text == display.text:
        translated = HeadingEvidence(text, tuple(
            (tag, translate(a), translate(b)) for tag, a, b in evidence.ranges
            if 0 <= a < b <= len(display.text)))
    return dict(
        heading_evidence=translated,
        reader_elements=tuple(replace(
            e, start=translate(e.start), end=translate(e.end),
            label_end=translate(e.label_end) if e.label_end is not None else None,
        ) for e in display.reader_elements),
        reader_provider=display.reader_provider,
        footnote_spans=_translate_footnote_spans(display, translate),
    )


def _translate_footnote_spans(display: DisplayText, translate: Callable[[int], int]) -> tuple[FootnoteSpan, ...]:
    return tuple(replace(span, start_offset=translate(span.start_offset), end_offset=translate(span.end_offset))
                 for span in display.footnote_spans)


def normalize_display_quote_stacks(display: DisplayText) -> DisplayText:
    if not display.text:
        return display
    return _replace_display_ranges(display, quote_stack_replacements(display.text))


def normalize_display_parenthesis_spacing(display: DisplayText) -> DisplayText:
    """Remove upstream inline padding after '(' without rewriting saved text.

    CourtListener may already contain '( <cite>…' in its HTML; this is not
    spacing added by our link tags. Translate every display anchor before links
    are prepared. Preserve line breaks and empty parenthetical form fields.
    """
    replacements = [(m.start(), m.end(), '') for m in
                    re.finditer(r'(?<=\()[ \t\u00a0]+(?=[^\s)])', display.text)]
    return _replace_display_ranges(display, replacements)


def _replace_display_ranges(
    display: DisplayText, replacements: list[tuple[int, int, str]],
) -> DisplayText:
    if not replacements:
        return display
    parts: list[str] = []
    position = 0
    for start, end, replacement in replacements:
        parts.append(display.text[position:start])
        parts.append(replacement)
        position = end
    parts.append(display.text[position:])
    text = "".join(parts)

    def translated_offset(offset: int) -> int:
        translated = offset
        for start, end, replacement in replacements:
            delta = len(replacement) - (end - start)
            if end <= offset:
                translated += delta
                continue
            if start < offset < end:
                return translated - (offset - start) + min(offset - start, len(replacement))
        return translated

    return DisplayText(
        text=text,
        source_field=display.source_field,
        page_markers=[
            PageMarker(
                page_label=marker.page_label,
                marker_text=marker.marker_text,
                start_offset=translated_offset(marker.start_offset),
                end_offset=translated_offset(marker.end_offset),
                source_field=marker.source_field,
            )
            for marker in display.page_markers
        ],
        style_spans=[
            DisplayStyleSpan(
                kind=span.kind,
                start_offset=translated_offset(span.start_offset),
                end_offset=translated_offset(span.end_offset),
            )
            for span in display.style_spans
        ],
        **_translated_metadata(display, translated_offset, text),
    )


def _normalize_opinion_display(
    display: DisplayText,
    *,
    infer_headings: bool = True,
) -> DisplayText:
    normalized = _normalize_raw_star_page_markers(
        normalize_display_parenthesis_spacing(normalize_display_quote_stacks(display))
    )
    style_spans = (
        infer_opinion_heading_spans(normalized.text, normalized.style_spans)
        if infer_headings
        else list(normalized.style_spans)
    )
    return replace(normalized, style_spans=style_spans)


def opinion_display_text(opinion: dict[str, Any]) -> DisplayText:
    for field in TEXT_FIELDS:
        external_basic_html = opinion.get("formatting_mode") == "basic_external_html"
        value = opinion.get(field)
        if not isinstance(value, str) or not value.strip():
            continue
        if opinion.get("source_type") == "user_imported_official_text":
            value = clean_imported_opinion_text(value)
        if (
            field == "plain_text"
            and opinion.get("source_provider") == "external_web"
            and opinion.get("source_type") == "user_imported_official_text"
        ):
            value = basic_external_opinion_html(value)
            field = "html_with_citations"
            external_basic_html = True
        if field.startswith("html") or field.startswith("xml"):
            parser = _DisplayTextExtractor(field)
            parser.feed(value)
            parser.close()
            display = parser.display_text()
            is_pre = re.search(r"<\s*pre\b", value, flags=re.IGNORECASE) is not None
            regroupeed: str | None = None
            if is_pre or external_basic_html or is_flat_opinion_text(display.text):
                display = replace(display, heading_evidence=None)
            if is_pre:
                regroupeed = regroup_flat_opinion_text(display.text)
            if regroupeed is not None:
                # Drop stale extractor offsets; marker normalization re-derives
                # all ``[*n]`` markers from the regrouped text.
                display = DisplayText(
                    text=regroupeed,
                    reader_elements=((ReaderElement('blocked', 0, len(regroupeed)),)
                                     if any(e.kind in {'mark', 'note', 'wrapper', 'sup', 'page'}
                                            for e in display.reader_elements) else ()),
                    source_field=display.source_field,
                    page_markers=[],
                    style_spans=[],
                )
            return _normalize_opinion_display(
                display,
                infer_headings=(
                    not external_basic_html
                    and (not is_pre or regroupeed is not None)
                ),
            )
        text = decode_cp1252_control_chars(value).strip()
        regroupeed = regroup_flat_opinion_text(text)
        if regroupeed is not None:
            text = regroupeed
        return _normalize_opinion_display(DisplayText(
            text=text, source_field=field, page_markers=[],
            reader_provider=str(opinion.get('source_provider') or ''),
            heading_evidence=(HeadingEvidence(text) if regroupeed is None and not external_basic_html
                              and not is_flat_opinion_text(text) else None),
        ))
    return DisplayText(text="", source_field="", page_markers=[])


@dataclass
class CaseLibrary:
    path: Path

    @classmethod
    def default(cls) -> "CaseLibrary":
        library = cls(library_db_path())
        library.ensure()
        return library

    def connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 10000")
        return conn

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _is_schema_current(self, conn: sqlite3.Connection) -> bool:
        """Return True when the schema and every one-time migration are current.

        Concurrent CLI processes all run ``ensure()`` at startup, and the
        migration block is write-capable, so parallel startups used to collide
        with ``sqlite3.OperationalError: database is locked``. This read-only
        check lets an up-to-date library skip the writes entirely. Any new
        migration must either bump ``SCHEMA_VERSION`` or introduce a fresh
        marker key so this fast path opens again.
        """
        required_markers = (
            TAVILY_OPINIONS_MIGRATED_KEY,
            OFFICIAL_CITATION_ONLY_NORMALIZED_KEY,
            CASE_TITLES_NORMALIZED_KEY,
            REPORTER_ONLY_IMPORTED_NAMES_NORMALIZED_KEY,
        )
        try:
            version_row = conn.execute(
                "SELECT value FROM meta WHERE key = 'schema_version'"
            ).fetchone()
            if version_row is None or str(version_row["value"]) != SCHEMA_VERSION:
                return False
            marker_rows = conn.execute(
                "SELECT key FROM meta WHERE key IN (?, ?, ?, ?)",
                required_markers,
            ).fetchall()
        except sqlite3.OperationalError:
            return False
        return len(marker_rows) == len(required_markers)

    def ensure(self) -> None:
        with self.connection() as conn:
            if self._is_schema_current(conn):
                return
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS lookup_results (
                    normalized_citation TEXT PRIMARY KEY,
                    result_json TEXT NOT NULL,
                    added_at TEXT NOT NULL,
                    last_accessed TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS cases (
                    cluster_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    citation_text TEXT NOT NULL,
                    cluster_json TEXT NOT NULL,
                    opinion_ids_json TEXT NOT NULL DEFAULT '[]',
                    added_at TEXT NOT NULL,
                    last_accessed TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS citation_aliases (
                    normalized_citation TEXT NOT NULL,
                    cluster_id TEXT NOT NULL,
                    citation_text TEXT NOT NULL,
                    PRIMARY KEY (normalized_citation, cluster_id),
                    FOREIGN KEY (cluster_id) REFERENCES cases(cluster_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS opinions (
                    opinion_id TEXT PRIMARY KEY,
                    cluster_id TEXT NOT NULL,
                    opinion_json TEXT NOT NULL,
                    display_text TEXT NOT NULL,
                    source_field TEXT NOT NULL,
                    added_at TEXT NOT NULL,
                    last_accessed TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS page_markers (
                    opinion_id TEXT NOT NULL,
                    marker_index INTEGER NOT NULL,
                    page_label TEXT NOT NULL,
                    marker_text TEXT NOT NULL,
                    start_offset INTEGER NOT NULL,
                    end_offset INTEGER NOT NULL,
                    source_field TEXT NOT NULL,
                    PRIMARY KEY (opinion_id, marker_index),
                    FOREIGN KEY (opinion_id) REFERENCES opinions(opinion_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS research_sets (
                    set_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    normalized_name TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_accessed TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS research_set_items (
                    set_id INTEGER NOT NULL,
                    item_type TEXT NOT NULL,
                    authority_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    citation TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    position INTEGER NOT NULL,
                    agent_selected INTEGER NOT NULL DEFAULT 0,
                    added_at TEXT NOT NULL,
                    PRIMARY KEY (set_id, item_type, authority_id),
                    FOREIGN KEY (set_id) REFERENCES research_sets(set_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_cases_title ON cases(title);
                CREATE INDEX IF NOT EXISTS idx_opinions_cluster_id ON opinions(cluster_id);
                CREATE INDEX IF NOT EXISTS idx_aliases_citation ON citation_aliases(normalized_citation);
                CREATE INDEX IF NOT EXISTS idx_research_set_items_set_id
                ON research_set_items(set_id, position);
                """
            )
            self._drop_legacy_statute_rule_tables(conn)
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                ("schema_version", SCHEMA_VERSION),
            )
            self._normalize_official_citation_only(conn)
            self._normalize_case_titles(conn)
            self._normalize_reporter_only_imported_case_names(conn)
        self._migrate_remove_tavily_opinions()

    def _drop_legacy_statute_rule_tables(self, conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            DROP TABLE IF EXISTS statute_aliases;
            DROP TABLE IF EXISTS rule_aliases;
            DROP TABLE IF EXISTS statutes;
            DROP TABLE IF EXISTS rules;
            DROP TABLE IF EXISTS official_copy_search_cache;
            """
        )

    def _normalize_official_citation_only(self, conn: sqlite3.Connection) -> None:
        row = conn.execute(
            "SELECT value FROM meta WHERE key = ?",
            (OFFICIAL_CITATION_ONLY_NORMALIZED_KEY,),
        ).fetchone()
        if row is not None:
            return
        rows = conn.execute("SELECT cluster_id, cluster_json FROM cases").fetchall()
        conn.execute("DELETE FROM citation_aliases")
        for row in rows:
            cluster_id = str(row["cluster_id"])
            try:
                cluster = _json_loads(str(row["cluster_json"]))
            except json.JSONDecodeError:
                continue
            if not isinstance(cluster, dict):
                continue
            canonical = canonicalize_cluster_citations(cluster)
            citation_text = _cluster_citation_line(canonical)
            conn.execute(
                """
                UPDATE cases
                SET citation_text = ?, cluster_json = ?
                WHERE cluster_id = ?
                """,
                (citation_text, _json_dumps(canonical), cluster_id),
            )
            if citation_text:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO citation_aliases(normalized_citation, cluster_id, citation_text)
                    VALUES (?, ?, ?)
                    """,
                    (normalize_citation(citation_text).casefold(), cluster_id, citation_text),
                )
        lookup_rows = conn.execute(
            "SELECT normalized_citation, result_json FROM lookup_results"
        ).fetchall()
        for row in lookup_rows:
            normalized = str(row["normalized_citation"])
            if official_citation_parts_from_text(normalized) is None:
                conn.execute(
                    "DELETE FROM lookup_results WHERE normalized_citation = ?",
                    (normalized,),
                )
                continue
            try:
                result = _json_loads(str(row["result_json"]))
            except json.JSONDecodeError:
                continue
            canonical_lookup = canonicalize_lookup_result(result)
            if not isinstance(canonical_lookup, list):
                conn.execute(
                    "DELETE FROM lookup_results WHERE normalized_citation = ?",
                    (normalized,),
                )
                continue
            canonical_result = _filter_lookup_result_to_official_citation(canonical_lookup, normalized)
            if canonical_result:
                conn.execute(
                    """
                    UPDATE lookup_results
                    SET result_json = ?
                    WHERE normalized_citation = ?
                    """,
                    (_json_dumps(canonical_result), normalized),
                )
            else:
                conn.execute(
                    "DELETE FROM lookup_results WHERE normalized_citation = ?",
                    (normalized,),
                )
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
            (OFFICIAL_CITATION_ONLY_NORMALIZED_KEY, _utc_now()),
        )

    def _normalize_case_titles(self, conn: sqlite3.Connection) -> None:
        row = conn.execute(
            "SELECT value FROM meta WHERE key = ?",
            (CASE_TITLES_NORMALIZED_KEY,),
        ).fetchone()
        if row is not None:
            return
        rows = conn.execute("SELECT cluster_id, title, cluster_json FROM cases").fetchall()
        for row in rows:
            try:
                cluster = _json_loads(str(row["cluster_json"]))
            except json.JSONDecodeError:
                continue
            if not isinstance(cluster, dict):
                continue
            title = _cluster_title(cluster)
            if title and title != str(row["title"]):
                conn.execute(
                    "UPDATE cases SET title = ? WHERE cluster_id = ?",
                    (title, str(row["cluster_id"])),
                )
        item_rows = conn.execute(
            """
            SELECT set_id, authority_id, title, payload_json
            FROM research_set_items
            WHERE item_type = 'case'
            """
        ).fetchall()
        for row in item_rows:
            try:
                cluster = _json_loads(str(row["payload_json"]))
            except json.JSONDecodeError:
                continue
            if not isinstance(cluster, dict):
                continue
            title = _cluster_title(cluster)
            if title and title != str(row["title"]):
                conn.execute(
                    """
                    UPDATE research_set_items
                    SET title = ?
                    WHERE set_id = ? AND item_type = 'case' AND authority_id = ?
                    """,
                    (title, int(row["set_id"]), str(row["authority_id"])),
                )
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
            (CASE_TITLES_NORMALIZED_KEY, _utc_now()),
        )

    def _normalize_reporter_only_imported_case_names(self, conn: sqlite3.Connection) -> None:
        row = conn.execute(
            "SELECT value FROM meta WHERE key = ?",
            (REPORTER_ONLY_IMPORTED_NAMES_NORMALIZED_KEY,),
        ).fetchone()
        if row is not None:
            return
        repaired_clusters: dict[str, dict[str, Any]] = {}
        rows = conn.execute(
            "SELECT cluster_id, cluster_json, opinion_ids_json FROM cases"
        ).fetchall()
        for row in rows:
            cluster_id = str(row["cluster_id"])
            try:
                cluster = _json_loads(str(row["cluster_json"]))
                opinion_ids = _json_loads(str(row["opinion_ids_json"]))
            except json.JSONDecodeError:
                continue
            if not isinstance(cluster, dict) or not isinstance(opinion_ids, list):
                continue
            for opinion_id in opinion_ids:
                opinion_row = conn.execute(
                    "SELECT opinion_json FROM opinions WHERE opinion_id = ?",
                    (str(opinion_id),),
                ).fetchone()
                if opinion_row is None:
                    continue
                try:
                    opinion = _json_loads(str(opinion_row["opinion_json"]))
                except json.JSONDecodeError:
                    continue
                if not isinstance(opinion, dict):
                    continue
                repaired = repair_reporter_only_imported_cluster(
                    cluster,
                    _opinion_import_text(opinion),
                )
                if repaired is None:
                    continue
                canonical = canonicalize_cluster_citations(repaired)
                title = _cluster_title(canonical)
                citation_text = _cluster_citation_line(canonical)
                conn.execute(
                    """
                    UPDATE cases
                    SET title = ?, citation_text = ?, cluster_json = ?, last_accessed = ?
                    WHERE cluster_id = ?
                    """,
                    (title, citation_text, _json_dumps(canonical), _utc_now(), cluster_id),
                )
                repaired_clusters[cluster_id] = canonical
                break
        if repaired_clusters:
            self._normalize_lookup_clusters(conn, repaired_clusters)
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
            (REPORTER_ONLY_IMPORTED_NAMES_NORMALIZED_KEY, _utc_now()),
        )

    def _normalize_lookup_clusters(
        self,
        conn: sqlite3.Connection,
        repaired_clusters: dict[str, dict[str, Any]],
    ) -> None:
        rows = conn.execute(
            "SELECT normalized_citation, result_json FROM lookup_results"
        ).fetchall()
        for row in rows:
            try:
                result = _json_loads(str(row["result_json"]))
            except json.JSONDecodeError:
                continue
            repaired = _repair_lookup_result_clusters(result, repaired_clusters)
            if repaired is None:
                continue
            conn.execute(
                """
                UPDATE lookup_results
                SET result_json = ?
                WHERE normalized_citation = ?
                """,
                (_json_dumps(repaired), str(row["normalized_citation"])),
            )

    def import_json_cache_once(self, cache: JsonCache) -> None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT value FROM meta WHERE key = ?",
                ("json_cache_imported",),
            ).fetchone()
        if row is not None:
            return
        for entry in cache.list_case_entries():
            cluster_id = str(entry.get("cluster_id") or "").strip()
            if not cluster_id:
                continue
            cluster = cache.read_cached_cluster(cluster_id)
            if isinstance(cluster, dict):
                self.upsert_cluster(cluster)
                opinion_ids = entry.get("opinion_ids")
                if isinstance(opinion_ids, list):
                    for opinion_id in opinion_ids:
                        opinion = cache.read_resource("opinions", str(opinion_id))
                        if isinstance(opinion, dict):
                            self.upsert_opinion(opinion, cluster=cluster)
        with self.connection() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                ("json_cache_imported", _utc_now()),
            )

    def upsert_lookup(
        self,
        citation: str,
        result: list[dict[str, Any]],
        *,
        normalized_already: bool = False,
    ) -> None:
        normalized = citation if normalized_already else normalize_citation(citation)
        if not normalized:
            return
        result = canonicalize_lookup_result(result)
        now = _utc_now()
        if official_citation_parts_from_text(normalized) is not None:
            result_for_lookup = _filter_lookup_result_to_official_citation(result, normalized)
            with self.connection() as conn:
                existing = conn.execute(
                    "SELECT added_at FROM lookup_results WHERE normalized_citation = ?",
                    (normalized.casefold(),),
                ).fetchone()
                if result_for_lookup:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO lookup_results(
                            normalized_citation, result_json, added_at, last_accessed
                        ) VALUES (?, ?, ?, ?)
                        """,
                        (
                            normalized.casefold(),
                            _json_dumps(result_for_lookup),
                            existing["added_at"] if existing else now,
                            now,
                        ),
                    )
                else:
                    conn.execute(
                        "DELETE FROM lookup_results WHERE normalized_citation = ?",
                        (normalized.casefold(),),
                    )
        for cluster in self.clusters_from_lookup(result):
            self.upsert_cluster(cluster)

    def read_lookup(self, citation: str) -> list[dict[str, Any]] | None:
        normalized = normalize_citation(citation).casefold()
        if not normalized:
            return None
        with self.connection() as conn:
            row = conn.execute(
                "SELECT result_json FROM lookup_results WHERE normalized_citation = ?",
                (normalized,),
            ).fetchone()
            if row is not None:
                conn.execute(
                    "UPDATE lookup_results SET last_accessed = ? WHERE normalized_citation = ?",
                    (_utc_now(), normalized),
                )
                data = _json_loads(str(row["result_json"]))
                if isinstance(data, list):
                    data = canonicalize_lookup_result(data)
                    if official_citation_parts_from_text(normalized) is not None:
                        data = _filter_lookup_result_to_official_citation(data, normalized)
                    filtered = _filter_lookup_result_for_citation(data, normalized)
                    if filtered or not _lookup_result_had_clusters(data):
                        return filtered
            alias_rows = conn.execute(
                """
                SELECT cases.cluster_json
                FROM citation_aliases
                JOIN cases ON cases.cluster_id = citation_aliases.cluster_id
                WHERE citation_aliases.normalized_citation = ?
                ORDER BY cases.title COLLATE NOCASE
                """,
                (normalized,),
            ).fetchall()
        clusters = []
        for alias_row in alias_rows:
            data = _json_loads(str(alias_row["cluster_json"]))
            if isinstance(data, dict) and _external_import_matches_lookup(data, normalized):
                clusters.append(data)
        if not clusters:
            return None
        return [{"status": 200, "clusters": clusters}]

    def upsert_cluster(self, cluster: dict[str, Any]) -> str:
        cluster = canonicalize_cluster_citations(cluster)
        cluster_id = cluster_id_from_cluster(cluster)
        citation_text = _cluster_citation_line(cluster)
        if not cluster_id or not citation_text:
            return ""
        title = _cluster_title(cluster)
        now = _utc_now()
        with self.connection() as conn:
            existing = conn.execute(
                "SELECT added_at, opinion_ids_json FROM cases WHERE cluster_id = ?",
                (cluster_id,),
            ).fetchone()
            conn.execute(
                """
                INSERT OR REPLACE INTO cases(
                    cluster_id, title, citation_text, cluster_json, opinion_ids_json, added_at, last_accessed
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cluster_id,
                    title,
                    citation_text,
                    _json_dumps(cluster),
                    existing["opinion_ids_json"] if existing else "[]",
                    existing["added_at"] if existing else now,
                    now,
                ),
            )
        self.add_citation_alias(citation_text, cluster_id)
        return cluster_id

    def add_citation_alias(self, citation: str, cluster_id: str) -> None:
        normalized = normalize_citation(citation).casefold()
        if (
            not normalized
            or not cluster_id
            or official_citation_parts_from_text(citation) is None
        ):
            return
        with self.connection() as conn:
            row = conn.execute(
                "SELECT citation_text FROM cases WHERE cluster_id = ?",
                (cluster_id,),
            ).fetchone()
            if row is None:
                return
            stored_citation = str(row["citation_text"])
            if normalize_citation(stored_citation).casefold() != normalized:
                return
            conn.execute(
                """
                INSERT OR IGNORE INTO citation_aliases(normalized_citation, cluster_id, citation_text)
                VALUES (?, ?, ?)
                """,
                (normalized, cluster_id, stored_citation),
            )

    def read_cluster(self, cluster_id: str, *, touch_access: bool = True) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT cluster_json FROM cases WHERE cluster_id = ?",
                (cluster_id,),
            ).fetchone()
            if row is not None and touch_access:
                conn.execute(
                    "UPDATE cases SET last_accessed = ? WHERE cluster_id = ?",
                    (_utc_now(), cluster_id),
                )
        if row is None:
            return None
        data = _json_loads(str(row["cluster_json"]))
        return data if isinstance(data, dict) else None

    def upsert_opinion(self, opinion: dict[str, Any], *, cluster: dict[str, Any] | None = None) -> str:
        opinion_id = str(opinion.get("id") or resource_id_from_url(str(opinion.get("resource_uri", "")))).strip()
        if not opinion_id:
            return ""
        opinion_cluster_id = str(opinion.get("cluster_id") or "").strip()
        if not opinion_cluster_id:
            cluster_url = opinion.get("cluster")
            if isinstance(cluster_url, str) and cluster_url.strip():
                opinion_cluster_id = resource_id_from_url(cluster_url)
        supplied_cluster_id = cluster_id_from_cluster(cluster) if cluster is not None else ""
        if opinion_cluster_id and supplied_cluster_id and opinion_cluster_id != supplied_cluster_id:
            return ""
        cluster_id = opinion_cluster_id or supplied_cluster_id
        if not cluster_id:
            return ""
        if cluster is not None:
            canonical_cluster = canonicalize_cluster_citations(cluster)
            if not official_citation_from_cluster(canonical_cluster):
                return ""
            if self.upsert_cluster(canonical_cluster) != cluster_id:
                return ""
        else:
            with self.connection() as conn:
                parent = conn.execute(
                    "SELECT cluster_json FROM cases WHERE cluster_id = ?",
                    (cluster_id,),
                ).fetchone()
            if parent is None:
                return ""
            try:
                parent_cluster = _json_loads(str(parent["cluster_json"]))
            except json.JSONDecodeError:
                return ""
            if not isinstance(parent_cluster, dict) or not official_citation_from_cluster(parent_cluster):
                return ""
        display = opinion_display_text(opinion)
        now = _utc_now()
        with self.connection() as conn:
            existing = conn.execute(
                "SELECT added_at FROM opinions WHERE opinion_id = ?",
                (opinion_id,),
            ).fetchone()
            conn.execute(
                """
                INSERT OR REPLACE INTO opinions(
                    opinion_id, cluster_id, opinion_json, display_text, source_field, added_at, last_accessed
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    opinion_id,
                    cluster_id,
                    _json_dumps(opinion),
                    display.text,
                    display.source_field,
                    existing["added_at"] if existing else now,
                    now,
                ),
            )
            conn.execute("DELETE FROM page_markers WHERE opinion_id = ?", (opinion_id,))
            conn.executemany(
                """
                INSERT INTO page_markers(
                    opinion_id, marker_index, page_label, marker_text, start_offset, end_offset, source_field
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        opinion_id,
                        index,
                        marker.page_label,
                        marker.marker_text,
                        marker.start_offset,
                        marker.end_offset,
                        marker.source_field,
                    )
                    for index, marker in enumerate(display.page_markers)
                ],
            )
        self.update_case_opinion_ids(cluster_id, [opinion_id])
        return opinion_id

    def read_opinion(self, opinion_id: str, *, touch_access: bool = True) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT opinion_json FROM opinions WHERE opinion_id = ?",
                (opinion_id,),
            ).fetchone()
            if row is not None and touch_access:
                conn.execute(
                    "UPDATE opinions SET last_accessed = ? WHERE opinion_id = ?",
                    (_utc_now(), opinion_id),
                )
        if row is None:
            return None
        data = _json_loads(str(row["opinion_json"]))
        return data if isinstance(data, dict) else None

    def read_opinion_display(
        self, opinion_id: str, *,
        extract: Callable[[dict[str, Any]], DisplayText] = opinion_display_text,
    ) -> DisplayText | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT opinion_json, display_text, source_field FROM opinions WHERE opinion_id = ?",
                (opinion_id,),
            ).fetchone()
            if row is None:
                return None
            marker_rows = conn.execute(
                """
                SELECT page_label, marker_text, start_offset, end_offset, source_field
                FROM page_markers
                WHERE opinion_id = ?
                ORDER BY marker_index
                """,
                (opinion_id,),
            ).fetchall()
        try:
            opinion = _json_loads(str(row["opinion_json"]))
        except json.JSONDecodeError:
            opinion = None
        if isinstance(opinion, dict):
            display = extract(opinion)
            if display.text:
                return display
        return _normalize_opinion_display(
            DisplayText(
                text=str(row["display_text"]),
                source_field=str(row["source_field"]),
                page_markers=[
                    PageMarker(
                        page_label=str(marker["page_label"]),
                        marker_text=str(marker["marker_text"]),
                        start_offset=int(marker["start_offset"]),
                        end_offset=int(marker["end_offset"]),
                        source_field=str(marker["source_field"]),
                    )
                    for marker in marker_rows
                ],
            )
        )

    def update_case_opinions(self, cluster: dict[str, Any], opinion_ids: list[str]) -> None:
        cluster_id = self.upsert_cluster(cluster)
        if cluster_id:
            self.update_case_opinion_ids(cluster_id, opinion_ids)

    def update_case_opinion_ids(self, cluster_id: str, opinion_ids: list[str]) -> None:
        clean_ids = [str(value).strip() for value in opinion_ids if str(value).strip()]
        if not clean_ids:
            return
        with self.connection() as conn:
            row = conn.execute(
                "SELECT opinion_ids_json FROM cases WHERE cluster_id = ?",
                (cluster_id,),
            ).fetchone()
            if row is None:
                return
            existing_data = _json_loads(str(row["opinion_ids_json"]))
            existing = [str(value) for value in existing_data] if isinstance(existing_data, list) else []
            candidates = list(dict.fromkeys([*existing, *clean_ids]))
            placeholders = ",".join("?" for _ in candidates)
            matching_rows = conn.execute(
                f"""
                SELECT opinion_id FROM opinions
                WHERE cluster_id = ? AND opinion_id IN ({placeholders})
                """,
                (cluster_id, *candidates),
            ).fetchall()
            matching_ids = {str(value["opinion_id"]) for value in matching_rows}
            merged = [opinion_id for opinion_id in candidates if opinion_id in matching_ids]
            conn.execute(
                "UPDATE cases SET opinion_ids_json = ?, last_accessed = ? WHERE cluster_id = ?",
                (_json_dumps(merged), _utc_now(), cluster_id),
            )

    def read_case_opinion_ids(self, cluster_id: str, *, touch_access: bool = True) -> list[str]:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT opinion_ids_json FROM cases WHERE cluster_id = ?",
                (cluster_id,),
            ).fetchone()
            if row is not None and touch_access:
                conn.execute(
                    "UPDATE cases SET last_accessed = ? WHERE cluster_id = ?",
                    (_utc_now(), cluster_id),
                )
        if row is None:
            return []
        data = _json_loads(str(row["opinion_ids_json"]))
        if not isinstance(data, list):
            return []
        return [str(value).strip() for value in data if str(value).strip()]

    def list_case_entries(self) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                """
                SELECT cluster_id, title, citation_text, cluster_json, opinion_ids_json, added_at, last_accessed
                FROM cases
                ORDER BY title COLLATE NOCASE, citation_text COLLATE NOCASE, cluster_id
                """
            ).fetchall()
        entries: list[dict[str, Any]] = []
        for row in rows:
            opinion_ids = _json_loads(str(row["opinion_ids_json"]))
            cluster = _json_loads(str(row["cluster_json"]))
            title = _cluster_title(cluster) if isinstance(cluster, dict) else str(row["title"])
            entries.append(
                {
                    "cluster_id": str(row["cluster_id"]),
                    "title": title,
                    "citation_text": str(row["citation_text"]),
                    "opinion_ids": opinion_ids if isinstance(opinion_ids, list) else [],
                    "added_at": str(row["added_at"]),
                    "last_accessed": str(row["last_accessed"]),
                }
            )
        return entries

    def saved_clusters(self, *, touch_access: bool = True) -> list[dict[str, Any]]:
        clusters: list[dict[str, Any]] = []
        for entry in self.list_case_entries():
            cluster = self.read_cluster(str(entry.get("cluster_id", "")), touch_access=touch_access)
            if cluster is not None:
                clusters.append(cluster)
        return clusters

    # -----------------------------------------------------------------------
    # Conservative cross-cluster durable-case reconciliation
    #
    # A CourtListener cluster can exist under one identity (for example an
    # uncited search cluster) while the durable library already holds a
    # validated, officially paginated copy of the same opinion under another
    # cluster ID (for example an imported ``external-`` case). Reconciliation
    # is a conservative read-time alias decision: it never fuzzy-matches
    # titles, never touches the network, never reparents stored opinions, and
    # rejects rather than guesses whenever identity is ambiguous.
    # -----------------------------------------------------------------------

    def find_official_durable_match(
        self,
        cluster: dict[str, Any],
    ) -> DurableCaseMatch | None:
        """Return the durable, officially paginated library case matching an
        incoming CourtListener cluster, or ``None`` when identity is ambiguous.

        Matching rules, in priority order:

        1. An official California citation on the incoming cluster resolves
           that exact normalized citation through the stored aliases.
        2. Otherwise an exact normalized canonical case title plus a matching
           filing year must survive against exactly one eligible durable
           candidate (official California citation plus qualifying reporter
           page markers).

        Titles that differ, years that conflict or are missing on either
        record, stored copies without qualifying reporter markers, and
        multiple surviving candidates all reject the match rather than guess.
        Matching is a read-time alias decision: it never merges or reparents
        stored records, never fuzzy-matches titles, never touches the network,
        never persists anything, and leaves every ``last_accessed`` timestamp,
        the schema version, and every one-time migration marker unchanged.
        """
        if not isinstance(cluster, dict):
            return None
        incoming_parts = official_citation_parts_from_cluster(cluster)
        if incoming_parts is not None:
            return self._reconcile_by_official_citation(
                official_citation_from_parts(incoming_parts)
            )
        return self._reconcile_by_title_and_year(cluster)

    def _read_stored_case_rows(self) -> list[tuple[str, dict[str, Any], list[str]]]:
        """Read every stored cluster and its attached opinion IDs with direct
        ``SELECT`` statements only, so reconciliation never updates case or
        opinion ``last_accessed`` timestamps."""
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT cluster_id, cluster_json, opinion_ids_json FROM cases"
            ).fetchall()
        parsed: list[tuple[str, dict[str, Any], list[str]]] = []
        for row in rows:
            try:
                stored = _json_loads(str(row["cluster_json"]))
            except json.JSONDecodeError:
                continue
            if not isinstance(stored, dict):
                continue
            opinion_data = _json_loads(str(row["opinion_ids_json"]))
            opinion_ids = (
                [str(value).strip() for value in opinion_data if str(value).strip()]
                if isinstance(opinion_data, list)
                else []
            )
            parsed.append((str(row["cluster_id"]), stored, opinion_ids))
        return parsed

    def _durable_match_evidence(
        self,
        cluster_id: str,
        opinion_ids: list[str],
    ) -> tuple[list[DisplayText], str]:
        """Load the candidate's own opinion displays without writing.

        Only opinions whose stored ``cluster_id`` equals ``cluster_id`` are
        loaded, so a stale ``opinion_ids_json`` reference can never borrow
        another cluster's text. Reads use direct ``SELECT`` statements and the
        read-only ``read_opinion_display`` helper; no access timestamp is
        touched.
        """
        if not opinion_ids:
            return [], ""
        placeholders = ",".join("?" for _ in opinion_ids)
        with self.connection() as conn:
            rows = conn.execute(
                f"""
                SELECT opinion_id, opinion_json FROM opinions
                WHERE cluster_id = ? AND opinion_id IN ({placeholders})
                """,
                (cluster_id, *opinion_ids),
            ).fetchall()
        opinion_json_by_id = {
            str(row["opinion_id"]): str(row["opinion_json"]) for row in rows
        }
        displays: list[DisplayText] = []
        source_url = ""
        for opinion_id in opinion_ids:
            if opinion_id not in opinion_json_by_id:
                continue
            display = self.read_opinion_display(opinion_id)
            if display is None or not display.text:
                continue
            displays.append(display)
            if not source_url:
                try:
                    opinion = _json_loads(opinion_json_by_id[opinion_id])
                except json.JSONDecodeError:
                    opinion = None
                if isinstance(opinion, dict):
                    source_url = str(opinion.get("source_url") or "").strip()
        return displays, source_url

    def _eligible_durable_match(
        self,
        cluster: dict[str, Any],
        opinion_ids: list[str],
    ) -> DurableCaseMatch | None:
        """Return the durable match for one stored cluster only when its stored
        opinions carry qualifying official reporter pagination."""
        from .quality import official_pagination_quality

        cluster_id = cluster_id_from_cluster(cluster)
        if not cluster_id or not official_citation_from_cluster(cluster):
            return None
        displays, opinion_source_url = self._durable_match_evidence(
            cluster_id, opinion_ids
        )
        quality = official_pagination_quality(cluster, displays)
        if not quality.eligible:
            return None
        text, footnote_spans = join_opinion_displays(displays)
        return DurableCaseMatch(
            cluster_id=cluster_id,
            title=_cluster_title(cluster),
            official_citation=quality.official_citation,
            cluster=cluster,
            text=text,
            marker_count=quality.marker_count,
            # Prefer the selected opinion's provenance URL (the imported
            # Scholar source) and fall back to the cluster's own stored URL so
            # imported Scholar provenance survives when an imported opinion is
            # attached to a CourtListener cluster without its own source_url.
            source_url=opinion_source_url or str(cluster.get("source_url") or "").strip(),
            footnote_spans=footnote_spans,
        )

    def _reconcile_by_official_citation(self, citation: str) -> DurableCaseMatch | None:
        """Resolve one official California citation through stored aliases."""
        normalized = normalize_citation(citation).casefold()
        if not normalized or official_citation_parts_from_text(normalized) is None:
            return None
        incoming_parts = official_citation_parts_from_text(normalized)
        if incoming_parts is None:
            return None
        with self.connection() as conn:
            rows = conn.execute(
                """
                SELECT cases.cluster_id, cases.cluster_json, cases.opinion_ids_json
                FROM citation_aliases
                JOIN cases ON cases.cluster_id = citation_aliases.cluster_id
                WHERE citation_aliases.normalized_citation = ?
                ORDER BY cases.cluster_id
                """,
                (normalized,),
            ).fetchall()
        candidates: list[DurableCaseMatch] = []
        for row in rows:
            try:
                stored = _json_loads(str(row["cluster_json"]))
            except json.JSONDecodeError:
                continue
            if not isinstance(stored, dict):
                continue
            if official_citation_parts_from_cluster(stored) != incoming_parts:
                continue
            opinion_data = _json_loads(str(row["opinion_ids_json"]))
            opinion_ids = (
                [str(value).strip() for value in opinion_data if str(value).strip()]
                if isinstance(opinion_data, list)
                else []
            )
            match = self._eligible_durable_match(stored, opinion_ids)
            if match is not None:
                candidates.append(match)
        return candidates[0] if len(candidates) == 1 else None

    def _reconcile_by_title_and_year(self, cluster: dict[str, Any]) -> DurableCaseMatch | None:
        """Match an uncited cluster on exact canonical title plus decision year."""
        incoming_title = _reconciliation_title_key(cluster_short_title_value(cluster))
        incoming_year = cluster_year(cluster)
        if not incoming_title or not incoming_year:
            return None
        candidates: list[DurableCaseMatch] = []
        for _cluster_id, stored, opinion_ids in self._read_stored_case_rows():
            if not official_citation_from_cluster(stored):
                continue
            if _reconciliation_title_key(_cluster_title(stored)) != incoming_title:
                continue
            if cluster_year(stored) != incoming_year:
                continue
            match = self._eligible_durable_match(stored, opinion_ids)
            if match is not None:
                candidates.append(match)
        return candidates[0] if len(candidates) == 1 else None

    def save_research_set(
        self,
        name: str,
        cache: JsonCache,
        *,
        replace: bool = False,
    ) -> ResearchSet:
        clean_name = re.sub(r"\s+", " ", name.strip())
        normalized_name = _research_set_normalized_name(clean_name)
        if not normalized_name:
            raise ValueError("Research set name is required.")
        uncited_titles = self._uncited_cache_case_titles(cache)
        if uncited_titles:
            case_word = "case" if len(uncited_titles) == 1 else "cases"
            titles = "; ".join(uncited_titles)
            raise ValueError(
                "Research Set cannot be saved because the following cached "
                f"{case_word} lack an official reporter citation: {titles}"
            )
        with self.connection() as conn:
            existing = conn.execute(
                "SELECT 1 FROM research_sets WHERE normalized_name = ?",
                (normalized_name,),
            ).fetchone()
        if existing is not None and not replace:
            raise ValueError(f"Research set already exists: {clean_name}")
        items = self._research_set_items_from_cache(cache)
        if not items:
            raise ValueError("Research Cache is empty.")
        now = _utc_now()
        with self.connection() as conn:
            existing = conn.execute(
                "SELECT set_id, created_at FROM research_sets WHERE normalized_name = ?",
                (normalized_name,),
            ).fetchone()
            if existing is not None and not replace:
                raise ValueError(f"Research set already exists: {clean_name}")
            if existing is None:
                cursor = conn.execute(
                    """
                    INSERT INTO research_sets(name, normalized_name, created_at, updated_at, last_accessed)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (clean_name, normalized_name, now, now, now),
                )
                set_id = int(cursor.lastrowid)
            else:
                set_id = int(existing["set_id"])
                conn.execute("DELETE FROM research_set_items WHERE set_id = ?", (set_id,))
                conn.execute(
                    """
                    UPDATE research_sets
                    SET name = ?, normalized_name = ?, updated_at = ?, last_accessed = ?
                    WHERE set_id = ?
                    """,
                    (clean_name, normalized_name, now, now, set_id),
                )
            conn.executemany(
                """
                INSERT INTO research_set_items(
                    set_id, item_type, authority_id, title, citation, payload_json,
                    position, agent_selected, added_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        set_id,
                        item.item_type,
                        item.authority_id,
                        item.title,
                        item.citation,
                        _json_dumps(item.payload),
                        item.position,
                        1 if item.agent_selected else 0,
                        now,
                    )
                    for item in items
                ],
            )
        result = self.read_research_set(set_id)
        if result is None:
            raise RuntimeError("Saved research set could not be read.")
        cache.set_active_research_set(result.set_id, result.name, dirty=False)
        return result

    @staticmethod
    def _uncited_cache_case_titles(cache: JsonCache) -> list[str]:
        titles: list[str] = []
        for entry in cache.list_case_entries():
            cluster_id = str(entry.get("cluster_id") or "").strip()
            cluster = cache.read_cached_cluster(cluster_id) if cluster_id else None
            if isinstance(cluster, dict) and official_citation_from_cluster(cluster):
                continue
            title = str(entry.get("title") or "").strip()
            if not title and isinstance(cluster, dict):
                title = _cluster_title(cluster)
            titles.append(title or (f"Cluster {cluster_id}" if cluster_id else "Untitled case"))
        return list(dict.fromkeys(titles))

    def _research_set_items_from_cache(self, cache: JsonCache) -> list[ResearchSetItem]:
        items: list[ResearchSetItem] = []
        position = 0
        for entry in cache.list_case_entries():
            cluster_id = str(entry.get("cluster_id", "")).strip()
            if not cluster_id:
                continue
            cluster = cache.read_cached_cluster(cluster_id)
            if not isinstance(cluster, dict):
                continue
            cluster_payload = dict(cluster)
            cluster_payload.pop(RESEARCH_SET_SLIP_PAYLOAD_KEY, None)
            self.upsert_cluster(cluster_payload)
            opinion_ids = [
                str(value).strip()
                for value in entry.get("opinion_ids", [])
                if str(value).strip()
            ] if isinstance(entry.get("opinion_ids"), list) else []
            saved_opinion_ids: list[str] = []
            for opinion_id in opinion_ids:
                opinion = cache.read_resource("opinions", opinion_id)
                if isinstance(opinion, dict):
                    saved_id = self.upsert_opinion(opinion, cluster=cluster_payload)
                    if saved_id:
                        saved_opinion_ids.append(saved_id)
            if saved_opinion_ids:
                self.update_case_opinion_ids(cluster_id, saved_opinion_ids)
            items.append(
                ResearchSetItem(
                    item_type="case",
                    authority_id=cluster_id,
                    title=str(entry.get("title") or _cluster_title(cluster_payload)),
                    citation=str(entry.get("citation_text") or _cluster_citation_line(cluster_payload)),
                    payload=cluster_payload,
                    position=position,
                    agent_selected=bool(entry.get("agent_selected")),
                )
            )
            position += 1
        for entry in cache.list_statute_entries():
            statute_id = str(entry.get("statute_id", "")).strip()
            if not statute_id:
                continue
            statute = cache.read_cached_statute(statute_id)
            if not isinstance(statute, dict):
                continue
            items.append(
                ResearchSetItem(
                    item_type="statute",
                    authority_id=statute_id,
                    title=str(entry.get("title") or statute.get("title") or ""),
                    citation=str(entry.get("citation") or statute.get("citation") or ""),
                    payload=statute,
                    position=position,
                    agent_selected=bool(entry.get("agent_selected")),
                )
            )
            position += 1
        for entry in cache.list_rule_entries():
            rule_id = str(entry.get("rule_id", "")).strip()
            if not rule_id:
                continue
            rule = cache.read_cached_rule(rule_id)
            if not isinstance(rule, dict):
                continue
            items.append(
                ResearchSetItem(
                    item_type="rule",
                    authority_id=rule_id,
                    title=str(entry.get("title") or rule.get("title") or ""),
                    citation=str(entry.get("citation") or rule.get("citation") or ""),
                    payload=rule,
                    position=position,
                    agent_selected=bool(entry.get("agent_selected")),
                )
            )
            position += 1
        for entry in cache.list_agent_answer_entries():
            answer_id = str(entry.get("answer_id", "")).strip()
            if not answer_id:
                continue
            answer = cache.read_agent_answer(answer_id)
            if not isinstance(answer, dict):
                continue
            items.append(
                ResearchSetItem(
                    item_type="agent_answer",
                    authority_id=answer_id,
                    title=str(entry.get("title") or answer.get("title") or "Saved agent answer"),
                    citation=str(entry.get("mode") or answer.get("mode") or ""),
                    payload=answer,
                    position=position,
                    agent_selected=bool(entry.get("agent_selected")),
                )
            )
            position += 1
        for entry in cache.list_prior_brief_entries():
            brief_id = str(entry.get("brief_id", "")).strip()
            if not brief_id:
                continue
            brief = cache.read_prior_brief(brief_id)
            if not isinstance(brief, dict):
                continue
            items.append(
                ResearchSetItem(
                    item_type="prior_brief",
                    authority_id=brief_id,
                    title=str(entry.get("title") or brief.get("title") or "Prior brief"),
                    citation=str(entry.get("document_date") or brief.get("document_date") or ""),
                    payload=brief,
                    position=position,
                    agent_selected=bool(entry.get("agent_selected")),
                )
            )
            position += 1
        return items

    def matching_research_set_for_cache(self, cache: JsonCache) -> ResearchSet | None:
        cache_signature = self._cache_research_set_signature(cache)
        if not cache_signature:
            return None
        for research_set in self.list_research_sets():
            candidate = self.read_research_set(research_set.set_id)
            if candidate is None:
                continue
            if self._research_set_signature(candidate.items) == cache_signature:
                cache.set_active_research_set(candidate.set_id, candidate.name, dirty=False)
                return candidate
        return None

    @staticmethod
    def _research_set_signature(items: list[ResearchSetItem]) -> tuple[tuple[str, str], ...]:
        return tuple(
            sorted(
                (item.item_type, item.authority_id)
                for item in items
                if item.item_type and item.authority_id
            )
        )

    @staticmethod
    def _cache_research_set_signature(cache: JsonCache) -> tuple[tuple[str, str], ...]:
        identifiers: list[tuple[str, str]] = []
        identifiers.extend(
            ("case", str(entry.get("cluster_id") or "").strip())
            for entry in cache.list_case_entries()
        )
        identifiers.extend(
            ("statute", str(entry.get("statute_id") or "").strip())
            for entry in cache.list_statute_entries()
        )
        identifiers.extend(
            ("rule", str(entry.get("rule_id") or "").strip())
            for entry in cache.list_rule_entries()
        )
        identifiers.extend(
            ("agent_answer", str(entry.get("answer_id") or "").strip())
            for entry in cache.list_agent_answer_entries()
        )
        identifiers.extend(
            ("prior_brief", str(entry.get("brief_id") or "").strip())
            for entry in cache.list_prior_brief_entries()
        )
        return tuple(sorted((item_type, authority_id) for item_type, authority_id in identifiers if authority_id))

    def list_research_sets(self) -> list[ResearchSet]:
        with self.connection() as conn:
            rows = conn.execute(
                """
                SELECT set_id, name, created_at, updated_at, last_accessed
                FROM research_sets
                ORDER BY updated_at DESC, name COLLATE NOCASE
                """
            ).fetchall()
        sets: list[ResearchSet] = []
        for row in rows:
            research_set = self._research_set_from_row(row, include_items=False)
            if research_set is not None:
                sets.append(research_set)
        return sets

    def read_research_set(self, name_or_id: str | int) -> ResearchSet | None:
        with self.connection() as conn:
            if isinstance(name_or_id, int) or str(name_or_id).strip().isdigit():
                row = conn.execute(
                    """
                    SELECT set_id, name, created_at, updated_at, last_accessed
                    FROM research_sets
                    WHERE set_id = ?
                    """,
                    (int(name_or_id),),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT set_id, name, created_at, updated_at, last_accessed
                    FROM research_sets
                    WHERE normalized_name = ?
                    """,
                    (_research_set_normalized_name(str(name_or_id)),),
                ).fetchone()
        if row is None:
            return None
        return self._research_set_from_row(row, include_items=True)

    def _research_set_from_row(
        self,
        row: sqlite3.Row,
        *,
        include_items: bool,
    ) -> ResearchSet | None:
        set_id = int(row["set_id"])
        items = self._research_set_items(set_id) if include_items else []
        counts = self._research_set_counts(set_id)
        return ResearchSet(
            set_id=set_id,
            name=str(row["name"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            last_accessed=str(row["last_accessed"]),
            item_count=sum(counts.values()),
            case_count=counts.get("case", 0),
            statute_count=counts.get("statute", 0),
            rule_count=counts.get("rule", 0),
            agent_answer_count=counts.get("agent_answer", 0),
            prior_brief_count=counts.get("prior_brief", 0),
            items=items,
        )

    def _research_set_counts(self, set_id: int) -> dict[str, int]:
        with self.connection() as conn:
            rows = conn.execute(
                """
                SELECT item_type, COUNT(*) AS count
                FROM research_set_items
                WHERE set_id = ?
                GROUP BY item_type
                """,
                (set_id,),
            ).fetchall()
        return {str(row["item_type"]): int(row["count"]) for row in rows}

    def _research_set_items(self, set_id: int) -> list[ResearchSetItem]:
        with self.connection() as conn:
            rows = conn.execute(
                """
                SELECT item_type, authority_id, title, citation, payload_json,
                       position, agent_selected
                FROM research_set_items
                WHERE set_id = ?
                ORDER BY position, item_type, title COLLATE NOCASE
                """,
                (set_id,),
            ).fetchall()
        items: list[ResearchSetItem] = []
        for row in rows:
            try:
                payload = _json_loads(str(row["payload_json"]))
            except json.JSONDecodeError:
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            items.append(
                ResearchSetItem(
                    item_type=str(row["item_type"]),
                    authority_id=str(row["authority_id"]),
                    title=str(row["title"]),
                    citation=str(row["citation"]),
                    payload=payload,
                    position=int(row["position"]),
                    agent_selected=bool(row["agent_selected"]),
                )
            )
        return items

    def rename_research_set(self, set_id: int, name: str) -> str:
        clean_name = re.sub(r"\s+", " ", name.strip())
        if not clean_name:
            raise ValueError("Research set name is required.")
        with self.connection() as conn:
            try:
                cursor = conn.execute(
                    "UPDATE research_sets SET name = ?, normalized_name = ?, updated_at = ? "
                    "WHERE set_id = ?",
                    (clean_name, _research_set_normalized_name(clean_name), _utc_now(), set_id),
                )
            except sqlite3.IntegrityError as exc:
                if exc.sqlite_errorname != "SQLITE_CONSTRAINT_UNIQUE":
                    raise
                raise ValueError(f"Research set already exists: {clean_name}") from exc
            if not cursor.rowcount:
                raise ValueError("Research Set was not found.")
        return clean_name

    def delete_research_set(self, name_or_id: str | int) -> bool:
        research_set = self.read_research_set(name_or_id)
        if research_set is None:
            return False
        with self.connection() as conn:
            conn.execute("DELETE FROM research_sets WHERE set_id = ?", (research_set.set_id,))
        return True

    def load_research_set_into_cache(self, name_or_id: str | int, cache: JsonCache) -> ResearchSet:
        research_set = self.read_research_set(name_or_id)
        if research_set is None:
            raise ValueError(f"Research set not found: {name_or_id}")
        with cache.suppress_dirty_tracking():
            cache.clear(
                preserve_reader_positions=True,
                preserve_reader_highlights=True,
            )
            for item in research_set.items:
                if item.item_type == "case":
                    cluster_payload = dict(item.payload)
                    slip_payload = cluster_payload.pop(RESEARCH_SET_SLIP_PAYLOAD_KEY, None)
                    cluster_id = cache.upsert_cluster(cluster_payload)
                    if isinstance(slip_payload, dict):
                        case_number = (
                            str(slip_payload.get("case_number") or "").strip()
                            or _case_number_from_cluster_payload(cluster_payload)
                        )
                        if case_number:
                            cache.write_slip_opinion_payload(case_number, slip_payload)
                    if item.agent_selected:
                        cache.set_agent_selected(cluster_id or item.authority_id, True)
                elif item.item_type == "statute":
                    statute_id = cache.upsert_statute(item.payload)
                    if item.agent_selected:
                        cache.set_statute_agent_selected(statute_id or item.authority_id, True)
                elif item.item_type == "rule":
                    rule_id = cache.upsert_rule(item.payload)
                    if item.agent_selected:
                        cache.set_rule_agent_selected(rule_id or item.authority_id, True)
                elif item.item_type == "agent_answer":
                    text = str(item.payload.get("text") or "").strip()
                    if not text:
                        continue
                    analysis = AnalysisProvenance.from_payload(item.payload.get("argument_analysis"))
                    answer_id = cache.save_agent_answer(
                        text,
                        mode=str(item.payload.get("mode") or item.citation),
                        title=item.title,
                        subtitle=str(item.payload.get("subtitle") or ""),
                        question=str(item.payload.get("question") or ""),
                        analysis=analysis,
                        prep=None if analysis else PrepProvenance.from_payload(item.payload.get("brief_prep")),
                        authority_qa=AuthorityQA.from_payload(item.payload.get("authority_qa")),
                    )
                    if item.agent_selected:
                        cache.set_agent_answer_selected(answer_id or item.authority_id, True)
                elif item.item_type == "prior_brief":
                    brief_id = cache.upsert_prior_brief(item.payload)
                    if item.agent_selected:
                        cache.set_prior_brief_agent_selected(
                            brief_id or item.authority_id,
                            True,
                        )
        with self.connection() as conn:
            conn.execute(
                "UPDATE research_sets SET last_accessed = ? WHERE set_id = ?",
                (_utc_now(), research_set.set_id),
            )
        updated = self.read_research_set(research_set.set_id)
        if updated is None:
            raise RuntimeError("Loaded research set could not be read.")
        cache.set_active_research_set(updated.set_id, updated.name, dirty=False)
        return updated

    def official_pagination_audit(self) -> list[LibraryPruneCandidate]:
        from .quality import official_pagination_quality

        candidates: list[LibraryPruneCandidate] = []
        for entry in self.list_case_entries():
            cluster_id = str(entry.get("cluster_id") or "").strip()
            cluster = self.read_cluster(cluster_id) if cluster_id else None
            if cluster is None:
                continue
            opinion_ids = self.read_case_opinion_ids(cluster_id)
            opinions = [
                opinion
                for opinion_id in opinion_ids
                if (opinion := self.read_opinion(opinion_id)) is not None
            ]
            displays = [opinion_display_text(opinion) for opinion in opinions]
            quality = official_pagination_quality(cluster, displays)
            marker_count = sum(len(display.page_markers) for display in displays)
            candidates.append(
                LibraryPruneCandidate(
                    cluster_id=cluster_id,
                    title=str(entry.get("title") or _cluster_title(cluster)),
                    citation_text=str(entry.get("citation_text") or ""),
                    opinion_count=len(opinions),
                    marker_count=marker_count,
                    eligible=quality.eligible,
                    official_citation=quality.official_citation,
                    reason=quality.reason,
                )
            )
        return candidates

    def prune_ineligible_official_pagination(
        self,
        *,
        create_backup: bool = True,
    ) -> LibraryPruneResult:
        candidates = self.official_pagination_audit()
        pruned = [candidate for candidate in candidates if not candidate.eligible]
        backup_path = self.backup() if create_backup and pruned else None
        self._delete_cases_and_lookup_references([candidate.cluster_id for candidate in pruned])
        return LibraryPruneResult(
            backup_path=backup_path,
            pruned=pruned,
            kept_count=len(candidates) - len(pruned),
        )

    def missing_official_citation_audit(self) -> MissingCitationAudit:
        with self.connection() as conn:
            return self._missing_citation_cleanup_state(conn).audit

    def prune_missing_official_citations(
        self,
        *,
        create_backup: bool = True,
    ) -> MissingCitationPruneResult:
        with self.connection() as conn:
            initial_state = self._missing_citation_cleanup_state(conn)
        initial_audit = initial_state.audit
        has_changes = bool(
            initial_audit.cases
            or initial_state.attached_opinion_ids
            or initial_state.orphan_opinion_ids
            or initial_audit.orphan_marker_count
            or initial_audit.lookup_result_count
            or initial_audit.reparented_opinion_count
            or initial_audit.repaired_case_reference_count
            or initial_audit.invalid_research_sets
        )
        backup_path = self.backup() if create_backup and has_changes else None
        with self.connection() as conn:
            state = self._missing_citation_cleanup_state(conn)
            audit = state.audit
            rewritten_lookup_result_count = self._rewrite_lookup_results_for_retained_clusters(
                conn,
                state.retained_case_ids,
            )
            if audit.invalid_research_sets:
                conn.executemany(
                    "DELETE FROM research_sets WHERE set_id = ?",
                    [(research_set.set_id,) for research_set in audit.invalid_research_sets],
                )
            for opinion_id, cluster_id in state.repaired_opinion_parents.items():
                conn.execute(
                    "UPDATE opinions SET cluster_id = ?, last_accessed = ? WHERE opinion_id = ?",
                    (cluster_id, _utc_now(), opinion_id),
                )
            removed_opinion_ids = state.attached_opinion_ids | state.orphan_opinion_ids
            if removed_opinion_ids:
                placeholders = ",".join("?" for _ in removed_opinion_ids)
                values = tuple(sorted(removed_opinion_ids))
                conn.execute(
                    f"DELETE FROM page_markers WHERE opinion_id IN ({placeholders})",
                    values,
                )
                conn.execute(
                    f"DELETE FROM opinions WHERE opinion_id IN ({placeholders})",
                    values,
                )
            if state.uncited_case_ids:
                placeholders = ",".join("?" for _ in state.uncited_case_ids)
                values = tuple(sorted(state.uncited_case_ids))
                conn.execute(
                    f"DELETE FROM citation_aliases WHERE cluster_id IN ({placeholders})",
                    values,
                )
                conn.execute(
                    f"DELETE FROM cases WHERE cluster_id IN ({placeholders})",
                    values,
                )
            conn.execute(
                """
                DELETE FROM page_markers
                WHERE NOT EXISTS (
                    SELECT 1 FROM opinions
                    WHERE opinions.opinion_id = page_markers.opinion_id
                )
                """
            )
            repaired_case_reference_count = self._remove_missing_opinion_references(conn)
        return MissingCitationPruneResult(
            backup_path=backup_path,
            pruned=audit.cases,
            kept_count=audit.retained_case_count,
            removed_attached_opinion_count=audit.attached_opinion_count,
            removed_orphan_opinion_count=audit.orphan_opinion_count,
            removed_orphan_marker_count=audit.orphan_marker_count,
            rewritten_lookup_result_count=rewritten_lookup_result_count,
            reparented_opinion_count=len(state.repaired_opinion_parents),
            repaired_case_reference_count=repaired_case_reference_count,
            removed_research_sets=audit.invalid_research_sets,
        )

    def _missing_citation_cleanup_state(
        self,
        conn: sqlite3.Connection,
    ) -> _MissingCitationCleanupState:
        case_rows = conn.execute(
            """
            SELECT cluster_id, title, citation_text, cluster_json, opinion_ids_json
            FROM cases
            ORDER BY title COLLATE NOCASE, cluster_id
            """
        ).fetchall()
        retained_case_ids: set[str] = set()
        uncited_case_ids: set[str] = set()
        case_opinion_ids: dict[str, set[str]] = {}
        case_data: dict[str, tuple[sqlite3.Row, dict[str, Any] | None]] = {}
        for row in case_rows:
            cluster_id = str(row["cluster_id"])
            try:
                cluster = _json_loads(str(row["cluster_json"]))
            except json.JSONDecodeError:
                cluster = None
            if not isinstance(cluster, dict):
                cluster = None
            try:
                raw_opinion_ids = _json_loads(str(row["opinion_ids_json"]))
            except json.JSONDecodeError:
                raw_opinion_ids = []
            case_opinion_ids[cluster_id] = {
                str(value).strip()
                for value in raw_opinion_ids
                if isinstance(raw_opinion_ids, list) and str(value).strip()
            }
            case_data[cluster_id] = (row, cluster)
            if cluster is not None and official_citation_from_cluster(cluster):
                retained_case_ids.add(cluster_id)
            else:
                uncited_case_ids.add(cluster_id)

        official_references: dict[str, set[str]] = {}
        for cluster_id in retained_case_ids:
            for opinion_id in case_opinion_ids.get(cluster_id, set()):
                official_references.setdefault(opinion_id, set()).add(cluster_id)
        uncited_references: dict[str, set[str]] = {}
        for cluster_id in uncited_case_ids:
            for opinion_id in case_opinion_ids.get(cluster_id, set()):
                uncited_references.setdefault(opinion_id, set()).add(cluster_id)

        opinion_rows = conn.execute(
            "SELECT opinion_id, cluster_id FROM opinions"
        ).fetchall()
        all_opinion_ids = {str(row["opinion_id"]) for row in opinion_rows}
        retained_opinion_ids: set[str] = set()
        repaired_opinion_parents: dict[str, str] = {}
        opinions_by_uncited_case: dict[str, set[str]] = {
            cluster_id: set(case_opinion_ids.get(cluster_id, set()))
            for cluster_id in uncited_case_ids
        }
        for row in opinion_rows:
            opinion_id = str(row["opinion_id"])
            parent_id = str(row["cluster_id"])
            cited_references = official_references.get(opinion_id, set())
            if parent_id in retained_case_ids:
                retained_opinion_ids.add(opinion_id)
            elif cited_references:
                retained_opinion_ids.add(opinion_id)
                repaired_opinion_parents[opinion_id] = sorted(cited_references)[0]
            if parent_id in uncited_case_ids:
                opinions_by_uncited_case.setdefault(parent_id, set()).add(opinion_id)

        uncited_associated_ids = set(uncited_references)
        for opinion_ids in opinions_by_uncited_case.values():
            uncited_associated_ids.update(opinion_ids)
        attached_opinion_ids = (uncited_associated_ids & all_opinion_ids) - retained_opinion_ids
        orphan_opinion_ids = all_opinion_ids - retained_opinion_ids - attached_opinion_ids

        retained_opinion_parents = {
            str(row["opinion_id"]): repaired_opinion_parents.get(
                str(row["opinion_id"]),
                str(row["cluster_id"]),
            )
            for row in opinion_rows
            if str(row["opinion_id"]) in retained_opinion_ids
        }
        repaired_case_reference_count = 0
        for cluster_id in retained_case_ids:
            row, _cluster = case_data[cluster_id]
            try:
                raw_references = _json_loads(str(row["opinion_ids_json"]))
            except json.JSONDecodeError:
                raw_references = []
            if not isinstance(raw_references, list):
                raw_references = []
            valid_references = [
                str(opinion_id).strip()
                for opinion_id in raw_references
                if retained_opinion_parents.get(str(opinion_id).strip()) == cluster_id
            ]
            if valid_references != raw_references:
                repaired_case_reference_count += 1

        marker_counts = {
            str(row["opinion_id"]): int(row["marker_count"])
            for row in conn.execute(
                """
                SELECT opinion_id, COUNT(*) AS marker_count
                FROM page_markers
                GROUP BY opinion_id
                """
            ).fetchall()
        }
        candidates: list[LibraryPruneCandidate] = []
        for cluster_id in uncited_case_ids:
            row, cluster = case_data[cluster_id]
            associated = opinions_by_uncited_case.get(cluster_id, set()) - retained_opinion_ids
            title = (
                _cluster_title(cluster)
                if cluster is not None
                else str(row["title"] or f"Cluster {cluster_id}")
            )
            candidates.append(
                LibraryPruneCandidate(
                    cluster_id=cluster_id,
                    title=title,
                    citation_text=str(row["citation_text"] or ""),
                    opinion_count=len(associated & all_opinion_ids),
                    marker_count=sum(marker_counts.get(opinion_id, 0) for opinion_id in associated),
                    eligible=False,
                    official_citation="",
                    reason="Missing official reporter citation.",
                )
            )
        candidates.sort(key=lambda candidate: (candidate.title.casefold(), candidate.cluster_id))

        orphan_marker_count = int(
            conn.execute(
                """
                SELECT COUNT(*) AS marker_count
                FROM page_markers
                LEFT JOIN opinions ON opinions.opinion_id = page_markers.opinion_id
                WHERE opinions.opinion_id IS NULL
                """
            ).fetchone()["marker_count"]
        )
        invalid_research_sets = self._invalid_research_sets(conn)
        lookup_result_count = len(
            self._lookup_result_rewrites(conn, retained_case_ids)
        )
        audit = MissingCitationAudit(
            cases=candidates,
            retained_case_count=len(retained_case_ids),
            attached_opinion_count=len(attached_opinion_ids),
            orphan_opinion_count=len(orphan_opinion_ids),
            orphan_marker_count=orphan_marker_count,
            lookup_result_count=lookup_result_count,
            reparented_opinion_count=len(repaired_opinion_parents),
            repaired_case_reference_count=repaired_case_reference_count,
            invalid_research_sets=invalid_research_sets,
        )
        return _MissingCitationCleanupState(
            audit=audit,
            uncited_case_ids=uncited_case_ids,
            retained_case_ids=retained_case_ids,
            attached_opinion_ids=attached_opinion_ids,
            orphan_opinion_ids=orphan_opinion_ids,
            retained_opinion_ids=retained_opinion_ids,
            repaired_opinion_parents=repaired_opinion_parents,
        )

    @staticmethod
    def _invalid_research_sets(conn: sqlite3.Connection) -> list[InvalidResearchSet]:
        set_rows = conn.execute(
            """
            SELECT set_id, name
            FROM research_sets
            ORDER BY name COLLATE NOCASE, set_id
            """
        ).fetchall()
        invalid: list[InvalidResearchSet] = []
        for set_row in set_rows:
            set_id = int(set_row["set_id"])
            item_rows = conn.execute(
                """
                SELECT title, payload_json
                FROM research_set_items
                WHERE set_id = ? AND item_type = 'case'
                ORDER BY position
                """,
                (set_id,),
            ).fetchall()
            uncited_titles: list[str] = []
            for item_row in item_rows:
                try:
                    payload = _json_loads(str(item_row["payload_json"]))
                except json.JSONDecodeError:
                    payload = None
                if (
                    isinstance(payload, dict)
                    and official_citation_from_cluster(payload)
                    and RESEARCH_SET_SLIP_PAYLOAD_KEY not in payload
                ):
                    continue
                uncited_titles.append(str(item_row["title"] or "Untitled case"))
            if uncited_titles:
                invalid.append(
                    InvalidResearchSet(
                        set_id=set_id,
                        name=str(set_row["name"]),
                        uncited_case_titles=tuple(dict.fromkeys(uncited_titles)),
                    )
                )
        return invalid

    @staticmethod
    def _remove_missing_opinion_references(conn: sqlite3.Connection) -> int:
        opinion_parents = {
            str(row["opinion_id"]): str(row["cluster_id"])
            for row in conn.execute(
                "SELECT opinion_id, cluster_id FROM opinions"
            ).fetchall()
        }
        rows = conn.execute("SELECT cluster_id, opinion_ids_json FROM cases").fetchall()
        repaired_case_count = 0
        for row in rows:
            cluster_id = str(row["cluster_id"])
            try:
                opinion_ids = _json_loads(str(row["opinion_ids_json"]))
            except json.JSONDecodeError:
                opinion_ids = []
            if not isinstance(opinion_ids, list):
                opinion_ids = []
            retained = [
                str(opinion_id).strip()
                for opinion_id in opinion_ids
                if opinion_parents.get(str(opinion_id).strip()) == cluster_id
            ]
            if retained != opinion_ids:
                conn.execute(
                    "UPDATE cases SET opinion_ids_json = ? WHERE cluster_id = ?",
                    (_json_dumps(retained), cluster_id),
                )
                repaired_case_count += 1
        return repaired_case_count

    @staticmethod
    def _rewrite_lookup_results_for_retained_clusters(
        conn: sqlite3.Connection,
        retained_case_ids: set[str],
    ) -> int:
        rewrites = CaseLibrary._lookup_result_rewrites(conn, retained_case_ids)
        for normalized, result_json in rewrites:
            if result_json is None:
                conn.execute(
                    "DELETE FROM lookup_results WHERE normalized_citation = ?",
                    (normalized,),
                )
            else:
                conn.execute(
                    """
                    UPDATE lookup_results
                    SET result_json = ?, last_accessed = ?
                    WHERE normalized_citation = ?
                    """,
                    (result_json, _utc_now(), normalized),
                )
        return len(rewrites)

    @staticmethod
    def _lookup_result_rewrites(
        conn: sqlite3.Connection,
        retained_case_ids: set[str],
    ) -> list[tuple[str, str | None]]:
        rows = conn.execute(
            "SELECT normalized_citation, result_json FROM lookup_results"
        ).fetchall()
        rewrites: list[tuple[str, str | None]] = []
        for row in rows:
            normalized = str(row["normalized_citation"])
            try:
                data = _json_loads(str(row["result_json"]))
            except json.JSONDecodeError:
                rewrites.append((normalized, None))
                continue
            if not isinstance(data, list):
                rewrites.append((normalized, None))
                continue
            changed = False
            had_clusters = False
            kept_any_cluster = False
            rewritten: list[Any] = []
            for item in data:
                if not isinstance(item, dict):
                    rewritten.append(item)
                    continue
                clusters = item.get("clusters")
                if not isinstance(clusters, list):
                    rewritten.append(item)
                    continue
                had_clusters = True
                kept_clusters = [
                    canonicalize_cluster_citations(cluster)
                    for cluster in clusters
                    if (
                        isinstance(cluster, dict)
                        and cluster_id_from_cluster(cluster) in retained_case_ids
                        and official_citation_from_cluster(cluster)
                    )
                ]
                changed = changed or kept_clusters != clusters
                kept_any_cluster = kept_any_cluster or bool(kept_clusters)
                rewritten.append({**item, "clusters": kept_clusters})
            if had_clusters and not kept_any_cluster:
                rewrites.append((normalized, None))
            elif changed:
                rewrites.append((normalized, _json_dumps(rewritten)))
        return rewrites

    def backup(self) -> Path:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        backup_path = self.path.with_name(f"{self.path.stem}.backup-{timestamp}{self.path.suffix}")
        suffix = 1
        while backup_path.exists():
            backup_path = self.path.with_name(
                f"{self.path.stem}.backup-{timestamp}-{suffix}{self.path.suffix}"
            )
            suffix += 1
        source = self.connect()
        target = sqlite3.connect(backup_path)
        try:
            source.backup(target)
        finally:
            target.close()
            source.close()
        return backup_path

    def _migrate_remove_tavily_opinions(self) -> None:
        """One-time removal of opinions imported via native Tavily discovery.

        The legacy native Tavily resolver is gone. Any stored opinion marked
        ``retrieval_provider: "tavily"`` is deleted, along with its page
        markers. External-only cases that lose their only opinion are removed
        entirely (aliases, lookup references, and Research Set items).
        CourtListener-backed cases are preserved with their remaining
        opinions. A timestamped SQLite backup is created before any deletion;
        if that backup fails, no migration changes are made.
        """
        with self.connection() as conn:
            if conn.execute(
                "SELECT 1 FROM meta WHERE key = ?", (TAVILY_OPINIONS_MIGRATED_KEY,)
            ).fetchone() is not None:
                return

        with self.connection() as conn:
            rows = conn.execute(
                "SELECT opinion_id, cluster_id, opinion_json FROM opinions"
            ).fetchall()
        tavily_opinion_ids: set[str] = set()
        tavily_clusters: set[str] = set()
        for row in rows:
            try:
                opinion = _json_loads(str(row["opinion_json"]))
            except json.JSONDecodeError:
                opinion = None
            if isinstance(opinion, dict) and str(opinion.get("retrieval_provider") or "") == "tavily":
                tavily_opinion_ids.add(str(row["opinion_id"]))
                tavily_clusters.add(str(row["cluster_id"]))

        if not tavily_opinion_ids:
            with self.connection() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                    (TAVILY_OPINIONS_MIGRATED_KEY, _utc_now()),
                )
            return

        # Create the backup before mutating anything. An exception here leaves
        # the Library untouched and the meta key unset (migration retries later).
        self.backup()

        with self.connection() as conn:
            opinion_placeholders = ",".join("?" for _ in tavily_opinion_ids)
            opinion_values = tuple(sorted(tavily_opinion_ids))
            conn.execute(
                f"DELETE FROM page_markers WHERE opinion_id IN ({opinion_placeholders})",
                opinion_values,
            )
            conn.execute(
                f"DELETE FROM opinions WHERE opinion_id IN ({opinion_placeholders})",
                opinion_values,
            )

            deleted_cluster_ids: set[str] = set()
            for cluster_id in sorted(tavily_clusters):
                case_row = conn.execute(
                    "SELECT cluster_json, opinion_ids_json FROM cases WHERE cluster_id = ?",
                    (cluster_id,),
                ).fetchone()
                if case_row is None:
                    continue
                try:
                    cluster = _json_loads(str(case_row["cluster_json"]))
                    opinion_ids = _json_loads(str(case_row["opinion_ids_json"]))
                except json.JSONDecodeError:
                    continue
                if not isinstance(cluster, dict) or not isinstance(opinion_ids, list):
                    continue
                remaining = [
                    str(opinion_id).strip()
                    for opinion_id in opinion_ids
                    if str(opinion_id).strip() not in tavily_opinion_ids
                ]
                name = str(cluster.get("source_type") or "")
                is_external_only = name == "user_imported_external_case" or cluster_id.startswith("external-")
                if not remaining and is_external_only:
                    deleted_cluster_ids.add(cluster_id)
                else:
                    conn.execute(
                        "UPDATE cases SET opinion_ids_json = ?, last_accessed = ? WHERE cluster_id = ?",
                        (_json_dumps(remaining), _utc_now(), cluster_id),
                    )

            if deleted_cluster_ids:
                self._rewrite_lookup_results_for_deleted_clusters(conn, deleted_cluster_ids)
                case_placeholders = ",".join("?" for _ in deleted_cluster_ids)
                case_values = tuple(sorted(deleted_cluster_ids))
                conn.execute(
                    f"DELETE FROM citation_aliases WHERE cluster_id IN ({case_placeholders})",
                    case_values,
                )
                conn.execute(
                    f"DELETE FROM research_set_items WHERE item_type = 'case' AND authority_id IN ({case_placeholders})",
                    case_values,
                )
                conn.execute(
                    f"DELETE FROM cases WHERE cluster_id IN ({case_placeholders})",
                    case_values,
                )

            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                (TAVILY_OPINIONS_MIGRATED_KEY, _utc_now()),
            )

    def _delete_cases_and_lookup_references(self, cluster_ids: list[str]) -> None:
        prune_ids = {str(cluster_id).strip() for cluster_id in cluster_ids if str(cluster_id).strip()}
        if not prune_ids:
            return
        with self.connection() as conn:
            self._rewrite_lookup_results_for_deleted_clusters(conn, prune_ids)
            opinion_ids = self._opinion_ids_for_deleted_clusters(conn, prune_ids)
            if opinion_ids:
                opinion_placeholders = ",".join("?" for _ in opinion_ids)
                conn.execute(
                    f"DELETE FROM page_markers WHERE opinion_id IN ({opinion_placeholders})",
                    tuple(opinion_ids),
                )
                conn.execute(
                    f"DELETE FROM opinions WHERE opinion_id IN ({opinion_placeholders})",
                    tuple(opinion_ids),
                )
            case_placeholders = ",".join("?" for _ in prune_ids)
            conn.execute(
                f"DELETE FROM citation_aliases WHERE cluster_id IN ({case_placeholders})",
                tuple(prune_ids),
            )
            conn.execute(
                f"DELETE FROM cases WHERE cluster_id IN ({case_placeholders})",
                tuple(prune_ids),
            )

    def _opinion_ids_for_deleted_clusters(
        self,
        conn: sqlite3.Connection,
        prune_ids: set[str],
    ) -> set[str]:
        case_placeholders = ",".join("?" for _ in prune_ids)
        rows = conn.execute(
            f"SELECT opinion_ids_json FROM cases WHERE cluster_id IN ({case_placeholders})",
            tuple(prune_ids),
        ).fetchall()
        candidate_opinion_ids: set[str] = set()
        for row in rows:
            values = _json_loads(str(row["opinion_ids_json"]))
            if isinstance(values, list):
                candidate_opinion_ids.update(str(value).strip() for value in values if str(value).strip())
        opinion_rows = conn.execute(
            f"SELECT opinion_id FROM opinions WHERE cluster_id IN ({case_placeholders})",
            tuple(prune_ids),
        ).fetchall()
        candidate_opinion_ids.update(str(row["opinion_id"]) for row in opinion_rows)
        remaining_rows = conn.execute(
            f"SELECT opinion_ids_json FROM cases WHERE cluster_id NOT IN ({case_placeholders})",
            tuple(prune_ids),
        ).fetchall()
        shared_opinion_ids: set[str] = set()
        for row in remaining_rows:
            values = _json_loads(str(row["opinion_ids_json"]))
            if isinstance(values, list):
                shared_opinion_ids.update(str(value).strip() for value in values if str(value).strip())
        return candidate_opinion_ids - shared_opinion_ids

    def _rewrite_lookup_results_for_deleted_clusters(
        self,
        conn: sqlite3.Connection,
        prune_ids: set[str],
    ) -> None:
        rows = conn.execute(
            "SELECT normalized_citation, result_json FROM lookup_results"
        ).fetchall()
        for row in rows:
            data = _json_loads(str(row["result_json"]))
            if not isinstance(data, list):
                continue
            changed = False
            kept_any_cluster = False
            rewritten: list[Any] = []
            for item in data:
                if not isinstance(item, dict):
                    rewritten.append(item)
                    continue
                clusters = item.get("clusters")
                if not isinstance(clusters, list):
                    rewritten.append(item)
                    continue
                kept_clusters = [
                    cluster
                    for cluster in clusters
                    if not (
                        isinstance(cluster, dict)
                        and cluster_id_from_cluster(cluster) in prune_ids
                    )
                ]
                if len(kept_clusters) != len(clusters):
                    changed = True
                if kept_clusters:
                    kept_any_cluster = True
                rewritten.append({**item, "clusters": kept_clusters})
            if not changed:
                continue
            normalized = str(row["normalized_citation"])
            if kept_any_cluster:
                conn.execute(
                    "UPDATE lookup_results SET result_json = ?, last_accessed = ? WHERE normalized_citation = ?",
                    (_json_dumps(rewritten), _utc_now(), normalized),
                )
            else:
                conn.execute(
                    "DELETE FROM lookup_results WHERE normalized_citation = ?",
                    (normalized,),
                )

    @staticmethod
    def clusters_from_lookup(result: list[dict[str, Any]]) -> list[dict[str, Any]]:
        clusters: list[dict[str, Any]] = []
        for citation_result in result:
            values = citation_result.get("clusters")
            if isinstance(values, list):
                clusters.extend(cluster for cluster in values if isinstance(cluster, dict))
        return clusters
