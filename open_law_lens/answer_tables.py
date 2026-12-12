"""Recognize answer tables without GTK; keep raw-to-display boundaries for links."""
import re
from dataclasses import dataclass


def _cells(line, separator):
    pipes = [m.start() for m in re.finditer(separator, line)]
    if not pipes:
        return []
    bounds = [-1, *pipes, len(line)]
    if not line[:pipes[0]].strip():
        bounds.pop(0)
    if not line[pipes[-1] + 1:].strip():
        bounds.pop()
    cells = []
    for left, right in zip(bounds, bounds[1:]):
        value = line[left + 1:right]
        start = left + 1 + len(value) - len(value.lstrip())
        cells.append((start, start + len(value.strip())))
    return cells


def _row(line, cells, kind, inline):
    # The leading delimiter reserves one character for a GTK child anchor. No
    # source text moves when the grid replaces it; following offsets stay valid.
    out, spans, mapping = ['│ '], [], [0] * (len(line) + 1)
    pos, cursor = 2, 0
    for col, (a, b) in enumerate(cells):
        if col:
            out.append(' │ ')
            pos += 3
        mapping[cursor:a] = [pos] * (a - cursor)
        value, styles, offsets = inline(line[a:b], pos)
        spans.extend(styles)
        spans.append((pos, pos + len(value), 'table-cell'))
        mapping[a:b + 1] = [pos + x for x in offsets]
        out.append(value)
        pos += len(value)
        cursor = b + 1
    if line.rstrip().endswith(('|', '│')):
        out.append(' │')
        pos += 2
    mapping[cursor:] = [pos] * (len(mapping) - cursor)
    spans.append((0, pos, kind))
    return ''.join(out), spans, mapping


def table_lines(lines, inline):
    i = 0
    pipe = r'(?<!\\)\|'
    while i < len(lines):
        line = lines[i].removesuffix('\n')
        if re.fullmatch(r'\s*┌─+(?:┬─+)+┐\s*', line):
            count = line.count('┬') + 1
            n = i + 1
            while n < len(lines) and (lines[n].strip().startswith('│') and
                    lines[n].strip().endswith('│') and len(_cells(lines[n], '│')) == count or
                    re.fullmatch(r'├─+(?:┼─+)+┤', lines[n].strip())):
                n += 1
            if n > i + 1 and n < len(lines) and re.fullmatch(r'└─+(?:┴─+)+┘', lines[n].strip()):
                new_row = True
                for j in range(i, n + 1):
                    content = lines[j].removesuffix('\n')
                    if content.strip().startswith('│'):
                        yield j, _row(content, _cells(content, '│'), 'table-row' if new_row else 'table-cont', inline)
                        new_row = False
                    else:
                        kind = 'table-start' if j == i else 'table-border'
                        yield j, (content, [(0, len(content), kind)], range(len(content) + 1))
                        new_row = True
                i = n + 1
                continue
        if i + 1 >= len(lines) or '|' not in line or '-' not in lines[i + 1]:
            i += 1
            continue
        cells = _cells(line, pipe)
        divider = lines[i + 1].removesuffix('\n')
        rules = _cells(divider, pipe)
        if len(cells) < 2 or len(rules) != len(cells) or not all(
                re.fullmatch(r':?-{3,}:?', divider[a:b]) for a, b in rules):
            i += 1
            continue
        yield i, _row(line, cells, 'table-header', inline)
        yield i + 1, (divider, [(0, len(divider), 'table-border')], range(len(divider) + 1))
        i += 2
        while i < len(lines):
            content = lines[i].removesuffix('\n')
            body = _cells(content, pipe)
            if len(body) != len(cells):
                break
            yield i, _row(content, body, 'table-row', inline)
            i += 1


@dataclass
class TableLayout:
    start: int
    end: int
    # Each logical cell may have multiple source fragments in a copied Pi box.
    rows: list[list[list[tuple[int, int]]]]


def table_layouts(spans):
    layout = None
    cells = []
    for a, b, kind in spans:
        if kind == 'table-cell':
            cells.append((a, b))
        elif kind.startswith('table-'):
            if kind in ('table-start', 'table-header'):
                if layout and layout.rows:
                    yield layout
                layout = TableLayout(a, b, [])
            if layout:
                layout.end = b
                if kind in ('table-row', 'table-header'):
                    layout.rows.append([[cell] for cell in cells])
                elif kind == 'table-cont':
                    for fragments, cell in zip(layout.rows[-1], cells):
                        fragments.append(cell)
            cells = []
    if layout and layout.rows:
        yield layout
