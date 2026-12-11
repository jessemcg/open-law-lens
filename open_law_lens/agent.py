from __future__ import annotations

import json
import os
import re
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .authority_qa import AuthorityQuoteAnchor, AuthoritySource, Range
from .cache import normalize_citation
from .citation_links import cited_case_links
from .rules import cited_rule_links, parse_rule_citation
from .statutes import cited_statute_links, parse_statute_citation


PI_SESSION_LOG_GLOB = "**/*.jsonl"

QUOTE_RE = re.compile(r'"([^"\n]{1,160})"|“([^”\n]{1,160})”')
INLINE_EMPHASIS_RE = re.compile(r"\*\*([^*\n]+)\*\*|\*([^*\n]+)\*")
QUOTE_WORD_RE = re.compile(r"\b\w+(?:[.’'-]\w+)*\b", re.UNICODE)
REPORTER_PAGE_MARKER_RE = re.compile(r"\[\*\d+\]")


@dataclass(frozen=True)
class QuoteTarget:
    phrase: str
    cluster_id: str
    opinion_id: str
    title: str
    citation: str
    text_path: str
    offset: int
    end_offset: int
    authority_type: str = "case"
    statute_id: str = ""
    rule_id: str = ""
    prior_brief_id: str = ""


@dataclass(frozen=True)
class CaseTextSource:
    cluster_id: str
    opinion_id: str
    title: str
    citation: str
    text_path: str
    text: str
    authority_type: str = "case"
    statute_id: str = ""
    rule_id: str = ""
    agent_answer_id: str = ""
    prior_brief_id: str = ""


@dataclass(frozen=True)
class AgentQuoteSpan:
    start_offset: int
    end_offset: int
    phrase: str
    target: QuoteTarget | None = None


@dataclass(frozen=True)
class _CitationHint:
    start_offset: int
    end_offset: int
    authority_key: tuple[str, str]


def _pi_text_from_content(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for item in content:
        if not isinstance(item, dict):
            continue
        if item.get("type") not in {"text", "output_text"}:
            continue
        text = item.get("text")
        if isinstance(text, str) and text.strip():
            parts.append(text)
    return "\n".join(parts).strip()


@dataclass(frozen=True)
class PiSessionSnapshot:
    request_id: str = "implicit:0"
    response_id: str = ""
    status: str = "pending"
    answer: str = ""
    answer_id: str = ""
    answer_request_id: str = ""
    successful_answer_count: int = 0
    partial_record: bool = False

    @property
    def current_completed(self) -> bool:
        return bool(
            self.status == "stop" and self.answer_id
            and self.answer_id == self.response_id
            and self.answer_request_id == self.request_id
            and not self.partial_record
        )


class PiSessionSnapshotCache:
    """Single-worker cache: no opens on unchanged polls; one streaming pass on change.

    A trailing non-newline record is never accepted, even if valid JSON. It is
    retried on the next file change. Replacements/truncations rebuild all state.
    Each window generation owns its own instance, so stale workers cannot poison
    the replacement session's cache.
    """

    def __init__(self) -> None:
        self._key: tuple[object, ...] | None = None
        self._snapshot = PiSessionSnapshot()

    def is_current(self, path: Path, snapshot: PiSessionSnapshot) -> bool:
        """Cheap fail-closed Save guard if the log changed since the worker read."""
        try:
            stat = path.stat()
            return (snapshot is self._snapshot and snapshot.current_completed
                    and self._key == (str(path), stat.st_dev, stat.st_ino,
                                      stat.st_size, stat.st_mtime_ns))
        except OSError:
            return False

    def read(self, path: Path) -> PiSessionSnapshot:
        try:
            stat = path.stat()
            key = (str(path), stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
            if key == self._key:
                return self._snapshot
            request = "implicit:0"
            response = answer = answer_id = answer_request = ""
            status = "pending"
            count = 0
            partial = False
            with path.open("rb") as handle:
                opened = os.fstat(handle.fileno())
                for ordinal, line in enumerate(handle, 1):
                    if not line.endswith(b"\n"):
                        partial = True
                        break
                    try:
                        payload = json.loads(line)
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        # Malformed complete records must not leave an earlier
                        # answer eligible for the current request.
                        status = "unknown"
                        response = ""
                        continue
                    if not isinstance(payload, dict) or payload.get("type") != "message":
                        continue
                    message = payload.get("message")
                    if not isinstance(message, dict):
                        continue
                    identity = str(payload.get("id") or f"ordinal:{ordinal}")
                    if message.get("role") == "user":
                        request, response, status = identity, "", "pending"
                    elif message.get("role") == "assistant":
                        response = identity
                        reason = message.get("stopReason")
                        status = reason if isinstance(reason, str) else "unknown"
                        content = message.get("content")
                        tool_calls = isinstance(content, list) and any(
                            isinstance(item, dict) and item.get("type") in {"toolCall", "tool_call"}
                            for item in content
                        )
                        text = _pi_text_from_content(content)
                        if status == "stop" and text and not tool_calls:
                            answer, answer_id, answer_request = text, identity, request
                            count += 1
                        elif status == "stop":
                            status = "unknown"
            snapshot = PiSessionSnapshot(request, response, status, answer, answer_id,
                                         answer_request, count, partial)
            after = path.stat()
            opened_key = (str(path), opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns)
            after_key = (str(path), after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
            self._key = key if key == opened_key == after_key else None
            if self._key is None:
                snapshot = replace(snapshot, partial_record=True)
            self._snapshot = snapshot
            return snapshot
        except OSError:
            self._key = None
            self._snapshot = PiSessionSnapshot(status="error")
            return self._snapshot


def extract_latest_pi_final_answer_from_jsonl(path: Path) -> str:
    return PiSessionSnapshotCache().read(path).answer


def count_pi_final_answers_from_jsonl(path: Path) -> int:
    return PiSessionSnapshotCache().read(path).successful_answer_count


def pi_session_log_matches_cwd(path: Path, cwd: Path) -> bool:
    wanted = str(cwd)
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if not line.strip():
                    continue
                try:
                    payload = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(payload, dict) or payload.get("type") != "session":
                    continue
                return payload.get("cwd") == wanted
    except OSError:
        return False
    return False


def find_latest_pi_session_log_for_cwd(sessions_root: Path, cwd: Path) -> Path | None:
    if not sessions_root.is_dir():
        return None
    try:
        candidates = sorted(
            sessions_root.glob(PI_SESSION_LOG_GLOB),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return None
    for candidate in candidates:
        if candidate.is_file() and pi_session_log_matches_cwd(candidate, cwd):
            return candidate
    return None


def _normalize_quoted_phrase(phrase: str) -> str:
    """Remove inline emphasis that is display markup rather than quoted text."""
    while True:
        normalized = INLINE_EMPHASIS_RE.sub(
            lambda match: match.group(1) or match.group(2) or "",
            phrase,
        )
        if normalized == phrase:
            return normalized.strip()
        phrase = normalized


def extract_quoted_phrases(text: str) -> list[tuple[int, int, str]]:
    spans: list[tuple[int, int, str]] = []
    for match in QUOTE_RE.finditer(text):
        phrase = _normalize_quoted_phrase(
            match.group(1) or match.group(2) or ""
        )
        if not phrase:
            continue
        word_count = len(QUOTE_WORD_RE.findall(phrase))
        if 2 <= word_count <= 10:
            group_index = 1 if match.group(1) is not None else 2
            spans.append((match.start(group_index), match.end(group_index), phrase))
    return spans


def quote_match_spans(text: str, phrase: str) -> list[tuple[int, int]]:
    """Find a direct quote while tolerating display-only punctuation differences."""
    phrase = phrase.rstrip(" \t\r\n.,;:!?")
    canonical_phrase, _ = _canonical_quote_text(phrase)
    if not canonical_phrase:
        return []
    canonical_text, text_offsets = _canonical_quote_text(text)
    spans: list[tuple[int, int]] = []
    cursor = 0
    while True:
        index = canonical_text.find(canonical_phrase, cursor)
        if index < 0:
            break
        end_index = index + len(canonical_phrase)
        if _canonical_match_has_word_boundaries(canonical_text, index, end_index):
            spans.append((text_offsets[index][0], text_offsets[end_index - 1][1]))
        cursor = index + 1
    return spans


def resolve_quote_target(
    phrase: str,
    sources: list[CaseTextSource],
    *,
    preferred_authority_key: tuple[str, str] | None = None,
) -> QuoteTarget | None:
    if not phrase:
        return None
    matches: dict[tuple[str, str], list[tuple[CaseTextSource, int, int]]] = {}
    for source in sources:
        authority_key = _source_authority_key(source)
        if authority_key is None:
            continue
        source_spans = quote_match_spans(source.text, phrase)
        if source_spans:
            matches.setdefault(authority_key, []).extend(
                (source, start, end) for start, end in source_spans
            )
    selected_key: tuple[str, str] | None = None
    if preferred_authority_key in matches:
        selected_key = preferred_authority_key
    elif len(matches) == 1:
        selected_key = next(iter(matches))
    if selected_key is None:
        return None
    source, start, end = matches[selected_key][0]
    return QuoteTarget(
        phrase=phrase,
        cluster_id=source.cluster_id,
        opinion_id=source.opinion_id,
        title=source.title,
        citation=source.citation,
        text_path=source.text_path,
        offset=start,
        end_offset=end,
        authority_type=source.authority_type,
        statute_id=source.statute_id,
        rule_id=source.rule_id,
        prior_brief_id=source.prior_brief_id,
    )


def resolved_agent_quote_spans(
    text: str,
    sources: list[CaseTextSource],
) -> list[AgentQuoteSpan]:
    hints = _authority_citation_hints(text, sources)
    spans: list[AgentQuoteSpan] = []
    for start, end, phrase in extract_quoted_phrases(text):
        preferred_key = _preferred_quote_authority_key(text, start, end, hints)
        spans.append(
            AgentQuoteSpan(
                start_offset=start,
                end_offset=end,
                phrase=phrase,
                target=resolve_quote_target(
                    phrase,
                    sources,
                    preferred_authority_key=preferred_key,
                ),
            )
        )
    return spans


_AUTHORITY_QUOTE_RE = re.compile(r'“([^”]{1,1600})”|"([^"]{1,1600})"')
_QUOTE_TYPOGRAPHY = str.maketrans('‘’“”‐‑', "''\"\"--")


def _authority_quote_key(text: str, markers: dict[int, int], start: int, end: int
                         ) -> tuple[str, list[Range]]:
    chars: list[str] = []
    offsets: list[Range] = []
    index = start
    while index < end:
        if index in markers:
            index = markers[index]
            continue
        stop = index + 1
        while stop < end and unicodedata.combining(text[stop]):
            stop += 1
        piece = unicodedata.normalize('NFC', text[index:stop]).translate(_QUOTE_TYPOGRAPHY)
        if piece.isspace():
            if chars and chars[-1] != ' ':
                chars.append(' ')
                offsets.append((index, stop))
        else:
            chars.extend(piece)
            offsets.extend([(index, stop)] * len(piece))
        index = stop
    if chars and chars[-1] == ' ':
        chars.pop()
        offsets.pop()
    return ''.join(chars), offsets


def authority_quote_anchors(raw: str, rendered: str, offset_map: list[int],
                            source: AuthoritySource, *, legacy: bool = False) -> tuple[AuthorityQuoteAnchor, ...]:
    """Verify continuous quotations without crossing rendered opinion boundaries."""
    candidates = []
    for match in _AUTHORITY_QUOTE_RE.finditer(raw):
        start, end = match.span(1 if match.group(1) is not None else 2)
        phrase = rendered[offset_map[start]:offset_map[end]]
        if '\n\n' not in raw[start:end] and QUOTE_WORD_RE.search(phrase):
            key, _ = _authority_quote_key(phrase, {}, 0, len(phrase))
            if key:
                # Prefer the literal source, then allow sentence punctuation
                # supplied by the answer and an explicitly bracketed case edit.
                if legacy:
                    if len(QUOTE_WORD_RE.findall(phrase)) >= 2:
                        candidates.append(((start, end), [key]))
                    continue
                variants = [key]
                if re.match(r'^\[[A-Za-z]\][A-Za-z]', key):
                    variants.extend(initial + key[3:] for initial in (key[1], key[1].swapcase()))
                variants.extend(v[:-1] for v in tuple(variants) if v.endswith(('.', ',')))
                candidates.append(((start, end), variants))
    if not candidates:
        return ()
    hits: dict[str, list[Range]] = {key: [] for _, variants in candidates for key in variants}
    markers = dict(source.markers)
    for start, end in source.sections:
        opinion, offsets = _authority_quote_key(source.text, markers, start, end)
        for key, matches in hits.items():
            pos = opinion.find(key)
            while pos >= 0:
                stop = pos + len(key)
                if (_canonical_match_has_word_boundaries(opinion, pos, stop)
                        and (not pos or offsets[pos] != offsets[pos - 1])
                        and (stop == len(offsets) or offsets[stop] != offsets[stop - 1])):
                    matches.append((offsets[pos][0], offsets[stop - 1][1]))
                pos = opinion.find(key, pos + 1)
    return tuple(AuthorityQuoteAnchor(answer, tuple(matches))
                 for answer, variants in candidates
                 if (matches := next((hits[key] for key in variants if hits[key]), None)))


def _canonical_quote_text(text: str) -> tuple[str, list[tuple[int, int]]]:
    chars: list[str] = []
    offsets: list[tuple[int, int]] = []
    index = 0
    while index < len(text):
        marker = REPORTER_PAGE_MARKER_RE.match(text, index)
        if marker is not None:
            index = marker.end()
            continue
        raw_char = text[index]
        if raw_char in {'"', "\u201c", "\u201d"}:
            index += 1
            continue
        normalized = unicodedata.normalize("NFKC", raw_char)
        normalized = normalized.replace("\u2018", "'").replace("\u2019", "'")
        if normalized.isspace():
            if chars and chars[-1] != " ":
                chars.append(" ")
                offsets.append((index, index + 1))
            elif chars and offsets:
                offsets[-1] = (offsets[-1][0], index + 1)
            index += 1
            continue
        for char in normalized.casefold():
            chars.append(char)
            offsets.append((index, index + 1))
        index += 1
    while chars and chars[-1] == " ":
        chars.pop()
        offsets.pop()
    return "".join(chars), offsets


def _canonical_match_has_word_boundaries(text: str, start: int, end: int) -> bool:
    if start > 0 and text[start].isalnum() and text[start - 1].isalnum():
        return False
    if end < len(text) and text[end - 1].isalnum() and text[end].isalnum():
        return False
    return True


def _source_authority_key(source: CaseTextSource) -> tuple[str, str] | None:
    if source.authority_type == "case" and source.cluster_id:
        return ("case", source.cluster_id)
    if source.authority_type == "statute" and source.statute_id:
        return ("statute", source.statute_id)
    if source.authority_type == "rule" and source.rule_id:
        return ("rule", source.rule_id)
    if source.authority_type == "prior_brief" and source.prior_brief_id:
        return ("prior_brief", source.prior_brief_id)
    if source.authority_type == "socf" and source.text_path:
        return ("socf", source.text_path)
    return None


def _case_citation_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", normalize_citation(value).casefold())


def _authority_citation_hints(
    text: str,
    sources: list[CaseTextSource],
) -> list[_CitationHint]:
    case_keys: dict[str, set[tuple[str, str]]] = {}
    statute_keys: dict[str, set[tuple[str, str]]] = {}
    rule_keys: dict[str, set[tuple[str, str]]] = {}
    for source in sources:
        authority_key = _source_authority_key(source)
        if authority_key is None:
            continue
        if source.authority_type == "case":
            key = _case_citation_key(source.citation)
            if key:
                case_keys.setdefault(key, set()).add(authority_key)
        elif source.authority_type == "statute":
            statute_keys.setdefault(source.statute_id, set()).add(authority_key)
        elif source.authority_type == "rule":
            rule_keys.setdefault(source.rule_id, set()).add(authority_key)

    prior_brief_keys = {
        source.prior_brief_id: ("prior_brief", source.prior_brief_id)
        for source in sources
        if source.authority_type == "prior_brief" and source.prior_brief_id
    }

    hints: list[_CitationHint] = []
    for link in cited_case_links(text):
        keys = case_keys.get(_case_citation_key(link.lookup_text), set())
        if len(keys) == 1:
            hints.append(_CitationHint(link.start_offset, link.end_offset, next(iter(keys))))
    for link in cited_statute_links(text):
        citation = parse_statute_citation(link.lookup_text)
        keys = statute_keys.get(citation.statute_id, set()) if citation is not None else set()
        if len(keys) == 1:
            hints.append(_CitationHint(link.start_offset, link.end_offset, next(iter(keys))))
    for link in cited_rule_links(text):
        citation = parse_rule_citation(link.lookup_text)
        keys = rule_keys.get(citation.rule_id, set()) if citation is not None else set()
        if len(keys) == 1:
            hints.append(_CitationHint(link.start_offset, link.end_offset, next(iter(keys))))
    for match in re.finditer(
        r"\[[^\]\n]+\]\(open-law-lens://prior-brief/([a-fA-F0-9]{16,64})\)",
        text,
    ):
        key = prior_brief_keys.get(match.group(1))
        if key is not None:
            hints.append(_CitationHint(match.start(), match.end(), key))
    for source in sources:
        if source.authority_type not in {"prior_brief", "socf"}:
            continue
        key = _source_authority_key(source)
        if key is None or not source.title:
            continue
        for match in re.finditer(re.escape(source.title), text, flags=re.IGNORECASE):
            hints.append(_CitationHint(match.start(), match.end(), key))
    return sorted(hints, key=lambda hint: hint.start_offset)


def _preferred_quote_authority_key(
    text: str,
    quote_start: int,
    quote_end: int,
    hints: list[_CitationHint],
) -> tuple[str, str] | None:
    paragraph_start = text.rfind("\n\n", 0, quote_start) + 2
    paragraph_end = text.find("\n\n", quote_end)
    if paragraph_end < 0:
        paragraph_end = len(text)
    same_paragraph = [
        hint
        for hint in hints
        if hint.start_offset >= paragraph_start and hint.end_offset <= paragraph_end
    ]
    following = [hint for hint in same_paragraph if hint.start_offset >= quote_end]
    if following:
        return min(following, key=lambda hint: hint.start_offset).authority_key
    preceding = [hint for hint in same_paragraph if hint.end_offset <= quote_start]
    if preceding:
        return max(preceding, key=lambda hint: hint.end_offset).authority_key
    nearby_prior_briefs = [
        hint
        for hint in hints
        if hint.authority_key[0] == "prior_brief"
        and (
            0 <= quote_start - hint.end_offset <= 600
            or 0 <= hint.start_offset - quote_end <= 300
        )
    ]
    nearby_preceding = [
        hint for hint in nearby_prior_briefs if hint.end_offset <= quote_start
    ]
    if nearby_preceding:
        return max(nearby_preceding, key=lambda hint: hint.end_offset).authority_key
    if nearby_prior_briefs:
        return min(nearby_prior_briefs, key=lambda hint: hint.start_offset).authority_key
    return None
