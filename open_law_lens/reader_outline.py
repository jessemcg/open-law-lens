"""Reader destinations in displayed Unicode coordinates. No GTK or citation inference."""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass
import re

from . import rules, statutes

Range = tuple[int, int]
_REPORTER = re.compile(r'\[\*\d{1,5}\]|\[Slip opn\. p\. \d+\]')
_TERMINAL = re.compile(
    r'^advisory (?:committee )?comments?\b|^(?:history|legislative history|historical notes?|'
    r'amendments?|credits|editor.s notes?)\b(?:\s*[:.—-]|\s*$)|^\(?(?:amended|added|enacted|'
    r'repealed|renumbered) by Stats\.|^Rule [\d.]+ (?:amended|adopted|renumbered)', re.I)
_ANNOTATION = re.compile(r'^\(?(?:subd(?:ivision)?\.?\s*\(|paragraph \(|amended |adopted |formerly )', re.I)


@dataclass(frozen=True, slots=True)
class OutlineEntry:
    label: str
    offset: int
    depth: int = 0
    kind: str = 'heading'


@dataclass(frozen=True, slots=True)
class OutlineSource:
    text: str
    kind: str
    titles: tuple[str, ...] = ()
    headings: tuple[tuple[int, int, int], ...] = ()  # start, end, original level
    pages: tuple[tuple[int, int, str, str], ...] = ()  # start, end, label, printed marker
    opinions: tuple[Range, ...] = ()
    tables: tuple[Range, ...] = ()


def _valid(a: int, b: int, size: int) -> bool:
    return type(a) is int and type(b) is int and 0 <= a < b <= size


def _compact(text: str) -> str:
    return ' '.join(text.split())


def _opening(text: str) -> str:
    end = 0
    for index, match in enumerate(re.finditer(r'\S+', text)):
        if index == 10:
            return text[:end].strip() + '…'
        end = match.end()
    return text[:end].strip()


@dataclass(frozen=True, slots=True)
class _Marker:
    offset: int
    printed: str
    parts: tuple[str, ...]
    caption: str
    line_start: int


def _enactment(text: str, kind: str) -> tuple[list[OutlineEntry], int, list[Range]]:
    pattern = (rules if kind == 'rule' else statutes).SUBDIVISION_MARKER_RE
    markers = []
    skipped = []
    end = len(text)
    offset = 0
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if _TERMINAL.match(stripped):
            end = offset
            break
        if _ANNOTATION.match(stripped):
            skipped.append((offset, offset + len(line)))
        elif match := pattern.match(line.rstrip('\r\n') + ' '):
            printed = match['markers']
            parts = re.findall(r'\((\w+)\)', printed)
            caption = line[match.end('markers'):].strip()
            if re.match(r'(?:amended|adopted|repealed|renumbered) (?:effective|by)\b', caption, re.I):
                skipped.append((offset, offset + len(line)))
            else:
                markers.append(_Marker(offset + match.start('markers'), printed, tuple(parts), caption, offset))
        offset += len(line)

    # A lower-case Roman inside (1)(A) must not silently change the parent of (2).
    # Look past numeric and upper-case children for evidence of an alphabetic run.
    following = {}
    sibling = ''
    for i in reversed(range(len(markers))):
        following[i] = sibling
        first = markers[i].parts[0]
        if len(first) == 1 and first.islower():
            sibling = first
    rows = []
    parent = ''
    nested = False
    uncertain = False
    for i, marker in enumerate(markers):
        first = marker.parts[0]
        following_marker = markers[i + 1] if i + 1 < len(markers) else None
        depth = 0
        prefix = ''
        if len(first) == 1 and first.islower():
            if first in 'ivxlcdm':
                previous = parent == chr(ord(first) - 1)
                next_letter = following[i] == chr(ord(first) + 1)
                compound = len(marker.parts) > 1 and marker.parts[1].isdigit()
                after = following_marker.parts[0] if following_marker else ''
                # After a child, (i) followed by (ii) or (2) is not proof of a
                # new alphabetic parent, even when the current parent is (h).
                alphabetic = (previous or next_letter) and (
                    not nested or (next_letter and after == following[i])
                    or (previous and after == '1') or (previous and first != 'i' and not after))
                if not (compound or alphabetic):
                    if not nested or after == '1':
                        uncertain = True
                    continue
            depth = int(first == parent and len(marker.parts) > 1)
            parent, nested, uncertain = first, len(marker.parts) > 1, False
        elif first.isdigit():
            if uncertain:
                continue
            if parent:
                prefix, depth = f'({parent})', 1
            nested = True
        else:
            if first.isupper() or re.fullmatch('[ivxlcdm]+', first):
                nested = True
            else:
                uncertain = True
            continue
        stop = following_marker.line_start if following_marker else end
        caption = marker.caption
        if not caption:
            caption = next((line.strip() for line in text[marker.offset + len(marker.printed):stop].splitlines()
                            if line.strip() and not _ANNOTATION.match(line.strip())), '')
        # A rule's separately printed caption precedes body text on the next
        # line. Keep that caption intact rather than abbreviating it as prose.
        newline = text.find('\n', marker.offset, stop)
        separate_caption = (kind == 'rule' and first.islower() and len(marker.parts) == 1
                            and marker.caption and caption[-1] not in '.;:!?'
                            and ((newline >= 0 and text[newline:stop].strip())
                                 or (following_marker and following_marker.parts[0].isdigit())))
        label = prefix + ''.join(marker.printed.split())
        excerpt = caption if separate_caption else _opening(caption)
        rows.append(OutlineEntry(f'{label} {excerpt}'.rstrip(), marker.offset, depth, 'subdivision'))
    return rows, end, skipped


def _headings(source: OutlineSource, lo: int, hi: int, blocked: list[Range]) -> list[OutlineEntry]:
    case = source.kind == 'case'
    markdown = source.kind in ('answer', 'report')
    headings = {}
    for a, b, level in source.headings:
        if not (_valid(a, b, hi) and a >= lo and type(level) is int and level > 0):
            continue
        if markdown and level > 4 or any(a < y and b > x for x, y in blocked):
            continue
        label = source.text[a:b]
        label = _compact(_REPORTER.sub('', label) if case else label)
        if label:
            headings.setdefault(a, (label, level))
    if not headings:
        return []
    first = min(headings)
    prefix = source.text[lo:first]
    if not (_REPORTER.sub('', prefix) if case else prefix).strip() and (len(headings) == 1 or (
        markdown and headings[first][0].casefold() in {_compact(t).casefold() for t in source.titles}
    )):
        del headings[first]
    base = min((level for _, level in headings.values()), default=1) if markdown else 1
    rows = []
    roman = letter = False
    for start, (label, level) in sorted(headings.items()):
        depth = level - base
        if case:
            depth = 0
            token = re.match(r'^([A-Z]+|\d+)(?:[.)](?:\s|$)|$)', label)
            mark = token[1] if token else ''
            if re.fullmatch(r'I{1,3}|IV|V|VI{1,3}|IX|X[IVX]*', mark):
                roman, letter = True, False
            elif len(mark) == 1 and mark.isupper():
                depth, letter = int(roman), True
            elif mark.isdigit():
                depth = int(roman) + int(letter)
            else:
                roman = letter = False
        rows.append(OutlineEntry(label, start, depth))
    return rows


def _fallback(source: OutlineSource, lo: int, hi: int, blocked: list[Range]) -> list[OutlineEntry]:
    pages = {}
    for a, b, number, printed in source.pages:
        if not (_valid(a, b, hi) and lo <= a and source.text[a:b] == printed
                and isinstance(number, str) and re.fullmatch(r'[1-9]\d{0,4}', number)):
            continue
        if printed == f'[*{number}]':
            pages[a] = (int(number), 'Page')
        elif printed == f'[Slip opn. p. {number}]':
            pages[a] = (int(number), 'Slip p.')
    ordered = sorted(pages.items())
    if len(ordered) >= 2 and all(p == q and x < y for (_, (x, p)), (_, (y, q)) in zip(ordered, ordered[1:])):
        return [OutlineEntry(f'{prefix} {n}', a, kind='page') for a, (n, prefix) in ordered]

    body = source.text[lo:hi]
    if len(body) < 3000 and sum(bool(line.strip()) for line in body.splitlines()) < 40:
        return []
    starts = []
    paragraphs = []
    new_paragraph = True
    pos = lo
    for line in body.splitlines(keepends=True):
        start = pos + len(line) - len(line.lstrip())
        pos += len(line)
        if (not line.strip() or any(x <= start < y for x, y in blocked)
                or _REPORTER.fullmatch(line.strip()) or re.fullmatch(r'(?:\(\w+\)\s*)+', line.strip())):
            new_paragraph = True
            continue
        if new_paragraph:
            paragraphs.append((start, pos))
        new_paragraph = False
        starts.append((start, pos))
    result = {}
    for fraction in range(5):
        target = lo + len(body) * fraction // 5
        index = bisect_left(starts, (target,))
        nearby = starts[max(0, index - 1):index + 1]
        if not nearby:
            break
        a, b = min(nearby, key=lambda pair: abs(pair[0] - target))
        split = bisect_left(paragraphs, (target,))
        para = min(paragraphs[max(0, split - 1):split + 1], key=lambda pair: abs(pair[0] - target))
        if abs(para[0] - target) <= len(body) // 14:
            a, b = para
        elif index and starts[index - 1][0] < target < starts[index - 1][1] and abs(a - target) > len(body) // 14:
            start, b = starts[index - 1]
            window = source.text[max(start, target - 120):min(b, target + 120)]
            for pattern in (r'(?<=[.!?])\s+(?=\S)', r'\s+(?=\S)'):
                offsets = [max(start, target - 120) + m.end() for m in re.finditer(pattern, window)]
                if offsets:
                    a = min(offsets, key=lambda x: abs(x - target))
                    break
            else:
                continue
        label = _opening(source.text[a:b])
        if label:
            result[a] = OutlineEntry(label, a, kind='excerpt')
    return list(result.values()) if len(result) >= 2 else []


def build_reader_outline(source: OutlineSource) -> tuple[OutlineEntry, ...]:
    size = len(source.text)
    blocked = [(a, b) for a, b in source.tables if _valid(a, b, size)]
    if source.kind in ('statute', 'rule'):
        rows, size, skipped = _enactment(source.text, source.kind)
        if rows:
            return tuple(rows)
        blocked.extend(skipped)
    sections = []
    for a, b in sorted((a, b) for a, b in source.opinions if _valid(a, b, size)):
        if (not sections or a >= sections[-1][1]) and source.text[a:b].strip():
            sections.append((a, b))
    multiple = len(sections) > 1
    entries = {}
    for index, (lo, hi) in enumerate(sections or [(0, size)], 1):
        if multiple:
            entries[lo] = OutlineEntry(f'Opinion {index}', lo, kind='opinion')
        rows = _headings(source, lo, hi, blocked) or _fallback(source, lo, hi, blocked)
        for row in rows:
            entries.setdefault(row.offset, OutlineEntry(row.label, row.offset, row.depth + int(multiple), row.kind))
    return tuple(entries[key] for key in sorted(entries))
