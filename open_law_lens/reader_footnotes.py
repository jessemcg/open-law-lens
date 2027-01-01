"""Reader-only footnote navigation and reporter evidence. No library writes."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
import re

from .library import DisplayText, ReaderElement
from .quality import FIRST_MARKER_TOLERANCE_PAGES, MAX_REASONABLE_CASE_PAGES

Span = tuple[int, int]
Pages = tuple[tuple[int, int], ...]  # (character offset, reporter page)
_LABEL = r'(?:[0-9]{1,5}|[*†‡§¶]+|[A-Za-z])'
_TOKEN = re.compile(rf'\[({_LABEL})\]|({_LABEL})(?!\w)')
_DEFINITION = re.compile(rf'(?m)^[ \t]*(\[({_LABEL})\])(?=[ \t]|$)')
_TRAILING_SECTION = re.compile(
    r'(?m)^(?:[A-Z][A-Z .—-]{3,}|(?i:(?:concurring|dissenting|appendix|copyright|how cited|'
    r'save trees|related articles|cited by|about google|disposition|conclusion|end of (?:opinion|notes))\b.*'
    r'|.*\b(?:dissenting|concurring)\s*\.?|https?://.*|[-_=]{3,}))$'
)
_HEADING = re.compile(r'(?im)^(?:foot)?notes:?[ \t]*$')


@dataclass(frozen=True)
class FootnoteLink:
    start_offset: int
    end_offset: int
    destination: Span


_DOCUMENT_MARK = re.compile(r'(?m)(^[ \t]*)?\[(\^[\w.-]{1,64}|[1-9][0-9]{0,3}|[*†‡§¶]+|[A-Za-z])\]')
_NOTE_PROSE = re.compile(r':?[ \t]+\S')
_MARKDOWN_PROSE = re.compile(r':[ \t]*(?:\n[ \t]+)?\S')


def document_footnotes(text: str, occupied: tuple[Span, ...] = (), *,
                       writer_notes: bool = False) -> tuple[FootnoteLink, ...]:
    """Pair rendered Pandoc/Writer notes and Markdown definitions, never infer pages."""
    references: dict[str, list[Span]] = {}
    definitions: dict[str, list[Span]] = {}
    for match in _DOCUMENT_MARK.finditer(text):
        label = match[2]
        start, end = match.start(2) - 1, match.end()
        explicit = label.startswith('^')
        if not writer_notes and (label.isalpha() or (label.isdecimal() and len(label) > 3)):
            continue
        if match[1] is not None:
            if (_MARKDOWN_PROSE if explicit else _NOTE_PROSE).match(text, end):
                definitions.setdefault(label, []).append((start, end))
                continue
            if not explicit:
                continue
        if not explicit:
            if text[start - 1] in '[(' or (not writer_notes and text[start - 1].isspace()):
                continue
            if text[start - 1].isspace() and re.search(
                    r'(?i)\b(?:see|id\.|ibid\.|fn\.|pp?\.|no\.)\s*$', text[max(0, start - 24):start]):
                continue
        if text[end:end + 1] != '(' and (not start or text[start - 1] != '\\'):
            references.setdefault(label, []).append((start, end))

    links = []
    for label, bodies in definitions.items():
        refs = references.get(label, [])
        if len(refs) != 1 or len(bodies) != 1 or refs[0][0] >= bodies[0][0]:
            continue
        marker, body = refs[0], bodies[0]
        if any(a < end and start < b for start, end in (marker, body) for a, b in occupied):
            continue
        links.extend((FootnoteLink(*marker, body), FootnoteLink(*body, marker)))
    return tuple(links)


@dataclass(frozen=True)
class _Note:
    body: Span
    marker: Span | None = None
    label: str = ''
    pages: Pages = ()


@dataclass(frozen=True)
class OpinionIndex:
    bounds: Span
    links: tuple[FootnoteLink, ...]
    notes: tuple[_Note, ...]
    marks: tuple[Span, ...]
    body_pages: Pages

    def occupied(self) -> tuple[Span, ...]:
        base = self.bounds[0]
        return tuple((link.start_offset - base, link.end_offset - base) for link in self.links)


def _active(pages: Pages, position: int) -> int | None:
    return next((page for start, page in reversed(pages) if start <= position), None)


def selection_pinpoint(indexes: tuple[OpinionIndex, ...], text: str, start: int, end: int) -> str | None:
    """None is a hard stop: never retry with the preceding endnote's marker."""
    if not 0 <= start < end <= len(text):
        return None
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    index = next((i for i in indexes if i.bounds[0] <= start < end <= i.bounds[1]), None)
    if not index:
        return None
    pages, suffix = index.body_pages, ''
    owners = [n for n in index.notes if start < n.body[1] and end > n.body[0]]
    if owners or (start, end) in index.marks:
        if not owners:
            owners = [n for n in index.notes if n.marker == (start, end)]
            if len(owners) == 1:
                start, end = owners[0].body[0], owners[0].body[0] + 1
        if len(owners) != 1:
            return None
        note = owners[0]
        if not (note.body[0] <= start < end <= note.body[1] and note.label.isdecimal()):
            return None
        pages, suffix = note.pages, f', fn. {note.label}'
    first, last = _active(pages, start), _active(pages, end - 1)
    if first is None or last is None:
        return None
    return (str(first) if first == last else f'{first}–{last}') + suffix


def _inside(element: ReaderElement, region: ReaderElement) -> bool:
    return region.start <= element.start and element.end <= region.end


def _token(text: str, element: ReaderElement, anchors: list[ReaderElement]) -> ReaderElement:
    """Collapse a sup and its anchor to a single printed token, not two hits."""
    match = _TOKEN.match(text, element.start, element.end)
    if not match or (element.kind != 'note' and match.end() != element.end):
        return replace(element, label='', matched=False)
    label = match[1] or match[2]
    related = [a for a in anchors if element.start <= a.start < match.end()
               and (a.end <= match.end() or not text[match.end():a.end].strip(' .:)'))]
    ids = {a.fragment for a in [element, *related] if a.fragment}
    targets = {a.target for a in [element, *related] if a.target}
    valid = (element.matched and element.label_end in (None, match.end())
             and (not element.label or element.label == label)
             and len(ids) <= 1 and len(targets) <= 1 and all(a.matched for a in related))
    if element.kind == 'note':
        prose = re.sub(r'\[\*\d+\]', '', text[match.end():element.end])
        valid = valid and bool(prose.strip(' .:\n\t'))
    return replace(element, label=label, label_end=match.end(), fragment=next(iter(ids), ''),
                   target=next(iter(targets), ''), matched=valid)


def _scholar_references(text: str) -> list[ReaderElement]:
    """Only consider tokens attached to prose before the terminal definitions."""
    marks = []
    for m in re.finditer(r'\[([0-9]{1,3}|[*†‡§¶]+)\]', text):
        prefix = text[text.rfind('\n', 0, m.start()) + 1:m.start()].rstrip()
        if not prefix or not re.search(r'[\w.!?;,:”’)]$', prefix):
            continue
        if re.search(r'(?i)(?:\b(?:pp?|fn|vol|id|ibid|no)\.|\b(?:Cal|App)\.\w*|\d|\bsee|\bcitations?)$', prefix):
            continue
        marks.append(ReaderElement('mark', *m.span(), m[1], label_end=m.end()))
    return marks


def _terminal_notes(text: str, marks: list[ReaderElement], scholar: bool) -> list[ReaderElement]:
    headings = list(_HEADING.finditer(text))
    if not scholar and not headings:
        # Without a terminal heading a bare bracketed paragraph is not
        # sufficient to link, even when a preceding sup suggests a note.
        if marks and (candidate := _DEFINITION.search(text, marks[0].end)):
            return [ReaderElement('blocked', candidate.start(), len(text))]
        return []
    boundary = headings[0].end() if headings else 0
    definitions = list(_DEFINITION.finditer(text, boundary))
    if not definitions:
        return [ReaderElement('blocked', boundary, len(text))] if headings else []
    first = definitions[0].start()
    valid = (len(headings) <= 1 and (not headings or not text[boundary:first].strip())
             and not _TRAILING_SECTION.search(text, first))
    if scholar:
        marks.extend(_scholar_references(text[:first]))
        labels = [d[2] for d in definitions if d[2].isdecimal()]
        numbers = [int(label) for label in labels]
        valid &= bool(numbers or marks) and all(0 < p < 1000 for p in numbers)
        valid &= all(b == a + 1 for a, b in zip(numbers, numbers[1:]))
        valid &= [m.label for m in marks if m.label.isdecimal()] == labels
        valid &= all(not d[2].isalpha() and text[d.end():d.end() + 1] in (' ', '\t')
                     for d in definitions)
        # A later list, restart, or unclassified bracketed paragraph cannot be
        # silently swallowed as continuation prose. [*618] is a page, not a note.
        valid &= not re.search(r'(?m)^[ \t]*(?:\[(?!\*\d+\]|(?:\d+|[*†‡§¶]+)\][ \t])|\d+[.)] )', text[first:])
    if not valid:
        return [ReaderElement('blocked', boundary or first, len(text))]
    result = []
    for i, definition in enumerate(definitions):
        end = definitions[i + 1].start() if i + 1 < len(definitions) else len(text)
        if scholar:
            prose = text[definition.end():end].strip()
            if not prose or re.fullmatch(r'\d+ (?:Cal\.|U\.S\.)[\w. ]+\d+\.?', prose):
                return [ReaderElement('blocked', boundary or first, len(text))]
        result.append(ReaderElement('note', definition.start(1), end, definition[2],
                                    label_end=definition.end(1)))
    return result


def _structure(display: DisplayText, scholar: bool) -> tuple[list[ReaderElement], list[ReaderElement]]:
    text, elements = display.text, display.reader_elements
    anchors = [e for e in elements if e.kind in {'anchor', 'mark', 'sup'}]
    notes = [e for e in elements if e.kind in {'note', 'blocked'}]
    if display.footnote_spans and not any(e.kind in {'note', 'wrapper'} for e in elements):
        notes.extend(ReaderElement('blocked', s.start_offset, s.end_offset) for s in display.footnote_spans)
    # Some sources put both ends in linked superscripts rather than a
    # footnote div. The return anchor must begin a separate paragraph.
    supers = [_token(text, e, anchors) for e in elements if e.kind == 'sup' and e.fragment]
    for e in elements:
        if e.kind not in {'paragraph', 'container', 'anchor', 'sup'}:
            continue
        if (e.start and text[e.start - 1] != '\n') or any(_inside(e, n) for n in notes):
            continue
        if any(s.end < e.start and ((e.fragment and s.target == e.fragment) or e.target == s.fragment)
               for s in supers):
            end = e.end if e.kind in {'paragraph', 'container'} else text.find('\n\n', e.end)
            notes.append(replace(e, kind='note', end=len(text) if end < 0 else end))
    marks = []
    for e in anchors:
        if e.kind == 'anchor' or any(_inside(e, n) for n in notes):
            continue
        if e.kind == 'sup' and not (e.fragment or text[e.start] == '['):
            continue
        token = _token(text, e, anchors)
        if not any(m.start == token.start and m.end == token.end for m in marks):
            marks.append(token)
    if not notes and (scholar or display.source_field.startswith(('html', 'xml'))):
        notes = _terminal_notes(text, marks, scholar)
    marks = [m for m in marks if not any(_inside(m, n) for n in notes)]
    for wrapper in (e for e in elements if e.kind == 'wrapper'):
        if not wrapper.matched:
            notes.append(replace(wrapper, kind='blocked'))
            continue
        cursor = wrapper.start
        for n in sorted(notes, key=lambda e: e.start):
            if _inside(n, wrapper):
                if text[cursor:n.start].strip():
                    notes.append(ReaderElement('blocked', cursor, n.start))
                cursor = max(cursor, n.end)
        if text[cursor:wrapper.end].strip():
            notes.append(ReaderElement('blocked', cursor, wrapper.end))
    return marks, [_token(text, n, anchors) if n.kind == 'note' else n for n in notes]


def _partner(note: ReaderElement, notes: list[ReaderElement], marks: list[ReaderElement],
             ids: Counter[str]) -> ReaderElement | None:
    if not note.label or not note.matched or any(
            n is not note and n.start < note.end and note.start < n.end for n in notes):
        return None
    refs = [m for m in marks if m.label == note.label]
    for m in refs:
        if not m.matched or any(n.start < m.end and m.start < n.end for n in notes):
            continue
        if any(other is not m and other.start < m.end and m.start < other.end for other in marks):
            continue
        if any(ids[key] != 1 for key in (m.fragment, note.fragment) if key):
            continue
        if (m.target and m.target != note.fragment) or (note.target and note.target != m.fragment):
            continue
        if (note.fragment and any(other is not m and other.target == note.fragment for other in marks)
                or m.fragment and any(other is not note and other.target == m.fragment for other in notes)):
            continue
        if (m.target and note.target) or (len(refs) == 1 and sum(n.label == note.label for n in notes) == 1):
            return m
    return None


def _anchors(display: DisplayText) -> list[tuple[int, int]]:
    # A zero page denotes contradictory evidence, not a missing marker.
    sources = [e for e in display.reader_elements if e.kind == 'page']
    result = []
    for e in sources:
        printed = display.text[e.start:e.end]
        if printed.startswith('[') and printed.endswith(']'):
            printed = printed[1:-1]
        number = printed.removeprefix('*').strip()
        valid = (e.matched and re.fullmatch(r'[0-9]{1,5}', number)
                 and (not e.label or number == e.label.removeprefix('*')))
        result.append((e.start, int(number) if valid else 0))
    for m in display.page_markers:
        overlaps = [e for e in sources if e.start < m.end_offset and m.start_offset < e.end]
        if overlaps:
            if (len(overlaps) != 1 or overlaps[0].start != m.start_offset or overlaps[0].end != m.end_offset
                    or display.text[m.start_offset:m.end_offset] != f'[*{m.page_label}]'):
                result.append((m.start_offset, 0))
            continue
        valid = (re.fullmatch(r'[0-9]{1,5}', m.page_label)
                 and display.text[m.start_offset:m.end_offset] == m.marker_text == f'[*{m.page_label}]')
        result.append((m.start_offset, int(m.page_label) if valid else 0))
    return sorted(result)


def _consecutive(pages: Pages) -> bool:
    return all(b == a + 1 for (_, a), (_, b) in zip(pages, pages[1:]))


def _body_pages(anchors: list[tuple[int, int]], notes: list[ReaderElement], opening: int,
                base: int, source_labels: set[int]) -> Pages:
    if not opening:
        return ()
    # Only independently identified source labels below the official opening
    # are demonstrably parallel pagination. Raw stars remain contradictory.
    body = [(pos, page) for pos, page in anchors
            if not (pos in source_labels and 0 < page < opening)
            and not any(n.start <= pos < n.end for n in notes)]
    if any(not opening <= page <= opening + MAX_REASONABLE_CASE_PAGES for _, page in body):
        return ()
    pages = tuple((base + pos, page) for pos, page in body)
    if (not pages or pages[0][1] > opening + FIRST_MARKER_TOLERANCE_PAGES
            or not _consecutive(pages)):
        return ()
    if not base and pages[0][1] == opening + 1:
        return ((0, opening), *pages)
    return pages


def _local_pages(anchors: list[tuple[int, int]], body: Pages, note: ReaderElement,
                 ref: ReaderElement, base: int) -> Pages:
    seed = _active(body, base + ref.start)
    local = tuple((base + pos, page) for pos, page in anchors if note.start <= pos < note.end)
    if not body or not _consecutive(local) or any(not body[0][1] <= p <= body[-1][1] for _, p in local):
        return ()
    if seed is None:
        return local
    if local and local[0][1] not in {seed, seed + 1}:
        return ()
    return ((base + note.start, seed), *local)


def build_opinion_index(display: DisplayText, base: int, opening: int, provider: str) -> OpinionIndex:
    bounds = base, base + len(display.text)
    if any(not 0 <= e.start < e.end <= len(display.text) for e in display.reader_elements):
        return OpinionIndex(bounds, (), (_Note(bounds),), (), ())
    scholar = display.source_field == 'plain_text' and (display.reader_provider or provider) == 'google_scholar'
    marks, regions = _structure(display, scholar)
    ids = Counter(e.fragment for e in [*marks, *regions] if e.fragment)
    anchors = _anchors(display)
    source_labels = {e.start for e in display.reader_elements if e.kind == 'page'}
    body = _body_pages(anchors, regions, opening, base, source_labels)
    links, notes = [], []
    for n in regions:
        bounds = base + n.start, base + n.end
        ref = _partner(n, regions, marks, ids)
        if not ref or n.label_end is None:
            notes.append(_Note(bounds))
            continue
        marker = base + ref.start, base + ref.end
        label = base + n.start, base + n.label_end
        links.extend((FootnoteLink(*marker, label), FootnoteLink(*label, marker)))
        notes.append(_Note(bounds, marker, n.label, _local_pages(anchors, body, n, ref, base)))
    # The first printed break can skip the reporter's opening pages. Infer
    # only the preceding body page, never a page for a detached footnote.
    if body and body[0][0] > base and body[0][1] > opening:
        body = ((base, body[0][1] - 1), *body)
    return OpinionIndex((base, base + len(display.text)), tuple(links), tuple(notes),
                        tuple((base + m.start, base + m.end) for m in marks), body)
