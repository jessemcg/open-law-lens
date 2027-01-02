from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

from .cache import normalize_citation
from .case_titles import normalize_case_title
from .citation_model import official_citation_from_cluster
from .rules import RuleLink, cited_rule_links
from .statutes import StatuteLink, cited_statute_links
from .citation_context import CitationContext, enactment_links


def collect_authority_links(
    text: str,
    *,
    context: CitationContext,
    excluded_case_citations: Iterable[str] = (),
    kinds: Iterable[str] = ('case', 'statute', 'rule'),
    occupied_ranges: Iterable[tuple[int, int]] = (),
    _slips: tuple[re.Match[str], ...] | None = None,
) -> tuple[CitedCaseLink | StatuteLink | RuleLink, ...]:
    """Collect pure, sorted, nonoverlapping targets in the rendered string."""
    candidates = []
    kinds = frozenset(kinds)
    if 'case' in kinds:
        candidates.extend(cited_case_links(text, excluded_citations=excluded_case_citations, _slips=_slips))
    if 'statute' in kinds or 'rule' in kinds:
        candidates.extend(link for link in enactment_links(text, context)
                          if ('statute' if isinstance(link, StatuteLink) else 'rule') in kinds)
    result = []
    occupied = sorted(occupied_ranges)
    for link in sorted(candidates, key=lambda v: (v.start_offset, -v.end_offset)):
        a, b = link.start_offset, link.end_offset
        if result and a < result[-1].end_offset:
            continue
        if any(a < end and b > start for start, end in occupied):
            continue
        result.append(link)
    return tuple(result)


REPORTER_CITATION_PATTERN = (
    r"\d{1,4}\s+"
    r"(?:"
    r"Cal\.?\s*(?:App\.?\s*)?(?:\d+d|[2-5]th)?"
    r"|U\.?\s*S\.?"
    r")"
    r"\s+\d+"
)
PROCEEDING_CASE_NAME_PATTERN = (
    r"In\s+re\s+[A-Z][^();\n]{1,100}?"
    r"|Ex\s+parte\s+[A-Z][^();\n]{1,100}?"
    r"|Adoption\s+of\s+[A-Z][^();\n]{1,100}?"
    r"|Application\s+of\s+[A-Z][^();\n]{1,100}?"
    r"|Estate\s+of\s+[A-Z][^();\n]{1,100}?"
    r"|Guardianship\s+of\s+(?:the\s+Person\s+of\s+)?[A-Z][^();\n]{1,100}?"
    r"|Conservatorship\s+of\s+(?:the\s+Person\s+of\s+)?[A-Z][^();\n]{1,100}?"
    r"|Marriage\s+of\s+[A-Z][^();\n]{1,100}?"
    r"|Matter\s+of\s+[A-Z][^();\n]{1,100}?"
    r"|Petition\s+of\s+[A-Z][^();\n]{1,100}?"
)
CAPITALIZED_CASE_NAME_TOKEN_PATTERN = r"[A-Z][A-Za-z0-9&.'-]*"
LOWERCASE_CASE_NAME_PARTICLE_PATTERN = (
    r"of|the|and|for|to|in|on|by|a|an|ex|rel\.|de|del|la|&|No\."
)
ADVERSARIAL_PARTY_NAME_PATTERN = (
    rf"{CAPITALIZED_CASE_NAME_TOKEN_PATTERN}"
    rf"(?:\s+(?:{CAPITALIZED_CASE_NAME_TOKEN_PATTERN}|"
    rf"{LOWERCASE_CASE_NAME_PARTICLE_PATTERN})){{0,14}}"
)
ADVERSARIAL_CASE_NAME_PATTERN = (
    rf"{ADVERSARIAL_PARTY_NAME_PATTERN}\s+v\.\s+"
    rf"{ADVERSARIAL_PARTY_NAME_PATTERN}(?:\s+\([A-Za-z][^)]+\))?"
)
CASE_NAME_PATTERN = (
    rf"{PROCEEDING_CASE_NAME_PATTERN}"
    rf"|{ADVERSARIAL_CASE_NAME_PATTERN}"
)
SHORT_FORM_CASE_NAME_PATTERN = (
    r"[A-Z][A-Za-z&.'-]*"
    r"(?:\s+(?:[A-Z][A-Za-z&.'-]*|of|the|and|&)){0,7}"
)

FULL_OFFICIAL_CITATION_RE = re.compile(
    r"\b(?P<full>"
    rf"(?P<name>{CASE_NAME_PATTERN})"
    r"\s+\(\d{4}\)\s+"
    rf"(?P<citation>{REPORTER_CITATION_PATTERN})"
    r")\b",
)
SLIP_PUBLISHED_CITATION_RE = re.compile(
    r"\b(?P<full>"
    rf"(?P<name>{CASE_NAME_PATTERN})"
    r"\s+\("
    r"(?P<date>"
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\.?\s+"
    r"\d{1,2},\s+\d{4}"
    r")"
    r"\s*,\s*"
    r"(?P<case_number>[A-Z]\d{6})"
    r"\)\s+"
    r"_{3,}\s+Cal\.App\.5th\s+_{3,}"
    r")\b",
    re.IGNORECASE,
)
SUPRA_CASE_NAME_RE = re.compile(
    rf"\b(?P<name>{CASE_NAME_PATTERN}|{SHORT_FORM_CASE_NAME_PATTERN})\s*,\s*supra\b"
)
SHORTHAND_CITATION_TERM_RE = re.compile(
    r"\b(?:Id|Ibid)\.?(?![A-Za-z])|\bsupra\b",
    re.IGNORECASE,
)

CITATION_SIGNAL_PREFIX_RE = re.compile(
    r"^(?:"
    r"Accord|"
    r"But\s+see|"
    r"Compare|"
    r"Citing|"
    r"Following|"
    r"Relying\s+(?:on|upon)|"
    r"See(?:\s+also)?|"
    r"The\s+(?:case|court|decision|holding|opinion)\s+in|"
    r"As\s+(?:the\s+)?[A-Z][A-Za-z\s]{1,80}?\s+"
    r"(?:explained|held|stated|observed|noted|recognized|reasoned)\s+in"
    r")\s+"
)


@dataclass(frozen=True)
class CitedCaseLink:
    start_offset: int
    end_offset: int
    lookup_text: str
    case_name: str = ""
    full_text: str = ""


@dataclass(frozen=True)
class CitationStyleSpan:
    start_offset: int
    end_offset: int


def slip_matches(text: str) -> tuple[re.Match[str], ...]:
    # Both reporter blanks are mandatory; avoid expensive name backtracking.
    return tuple(SLIP_PUBLISHED_CITATION_RE.finditer(text)) if '___' in text else ()


def cited_case_links(
    text: str,
    *,
    excluded_citations: Iterable[str] = (),
    _slips: tuple[re.Match[str], ...] | None = None,
) -> list[CitedCaseLink]:
    excluded = {
        _citation_key(value)
        for value in excluded_citations
        if _citation_key(value)
    }
    links: list[CitedCaseLink] = []
    seen_spans: set[tuple[int, int]] = set()
    for match in FULL_OFFICIAL_CITATION_RE.finditer(text):
        citation = normalize_citation(match.group("citation"))
        if not citation or _citation_key(citation) in excluded:
            continue
        span = _link_span_without_signal_prefix(match)
        if span in seen_spans:
            continue
        seen_spans.add(span)
        links.append(
            CitedCaseLink(
                start_offset=span[0],
                end_offset=span[1],
                lookup_text=citation,
                case_name=_case_name_without_signal_prefix(match),
                full_text=text[span[0]:span[1]],
            )
        )
    for match in slip_matches(text) if _slips is None else _slips:
        case_number = match.group("case_number").upper()
        if not case_number or _citation_key(case_number) in excluded:
            continue
        span = _link_span_without_signal_prefix(match)
        if span in seen_spans:
            continue
        seen_spans.add(span)
        links.append(
            CitedCaseLink(
                start_offset=span[0],
                end_offset=span[1],
                lookup_text=case_number,
                case_name=_case_name_without_signal_prefix(match),
                full_text=text[span[0]:span[1]],
            )
        )
    return links


def citation_italic_spans(text: str, *, _slips: tuple[re.Match[str], ...] | None = None) -> list[CitationStyleSpan]:
    spans: list[tuple[int, int]] = []
    for match in FULL_OFFICIAL_CITATION_RE.finditer(text):
        spans.append(_case_name_span_without_signal_prefix(match))
    for match in slip_matches(text) if _slips is None else _slips:
        spans.append(_case_name_span_without_signal_prefix(match))
    for match in SUPRA_CASE_NAME_RE.finditer(text):
        spans.append(_case_name_span_without_signal_prefix(match))
    for match in SHORTHAND_CITATION_TERM_RE.finditer(text):
        spans.append(match.span())
    return [
        CitationStyleSpan(start_offset=start, end_offset=end)
        for start, end in _dedupe_spans(spans)
    ]


def _link_span_without_signal_prefix(match: re.Match[str]) -> tuple[int, int]:
    start, end = match.span("full")
    name = match.group("name")
    prefix = CITATION_SIGNAL_PREFIX_RE.match(name)
    if prefix is not None:
        start += prefix.end()
    return start, end


def _case_name_span_without_signal_prefix(match: re.Match[str]) -> tuple[int, int]:
    start, end = match.span("name")
    name = match.group("name")
    prefix = CITATION_SIGNAL_PREFIX_RE.match(name)
    if prefix is not None:
        start += prefix.end()
    return start, end


def _case_name_without_signal_prefix(match: re.Match[str]) -> str:
    start, end = _case_name_span_without_signal_prefix(match)
    return normalize_case_title(match.string[start:end].strip())


def _dedupe_spans(spans: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    deduped: list[tuple[int, int]] = []
    seen: set[tuple[int, int]] = set()
    for start, end in sorted(spans):
        if start >= end or (start, end) in seen:
            continue
        seen.add((start, end))
        deduped.append((start, end))
    return deduped


def _citation_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", normalize_citation(value).casefold())


def cluster_citation_texts(cluster: dict[str, object] | None) -> list[str]:
    if cluster is None:
        return []
    official = official_citation_from_cluster(cluster)
    return [official] if official else []


__all__ = [
    "CitationContext",
    "collect_authority_links",
    "CitedCaseLink",
    "CitationStyleSpan",
    "RuleLink",
    "StatuteLink",
    "cited_case_links",
    "cited_rule_links",
    "cited_statute_links",
    "citation_italic_spans",
    "cluster_citation_texts",
]
