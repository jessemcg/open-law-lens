import unittest
from dataclasses import FrozenInstanceError

from open_law_lens.opinion_formatting import DisplayStyleSpan, resolve_reader_headings
from open_law_lens.reader_outline import OutlineSource, build_reader_outline


def outline(text, kind='case', **kwargs):
    return build_reader_outline(OutlineSource(text, kind, **kwargs))


class ReaderOutlineTests(unittest.TestCase):
    def test_cases_use_display_ranges_only_and_reset_per_opinion(self):
        lines = ['I. [*13] Reasons', 'A. Proof', '1. Notice', 'A. Proof', 'II. Result', 'A. Proof']
        text = '\n'.join(lines)
        starts = [sum(len(s) + 1 for s in lines[:i]) for i in range(len(lines))]
        spans = [DisplayStyleSpan('heading', a, a + len(label)) for a, label in zip(starts, lines)]
        heads = tuple((h.start, h.end, h.level) for h in resolve_reader_headings(text, spans))
        rows = outline(text, headings=heads + heads, opinions=((0, starts[-1] - 1), (starts[-1], len(text))))
        self.assertEqual([(r.label, r.depth) for r in rows], [
            ('Opinion 1', 0), ('A. Proof', 2), ('1. Notice', 3), ('A. Proof', 2),
            ('II. Result', 1), ('Opinion 2', 0)])
        rows = outline(text, headings=heads)
        self.assertEqual(rows[0].label, 'I. Reasons')
        self.assertEqual([r.offset for r in rows], starts)
        with self.assertRaises(FrozenInstanceError):
            rows[0].offset = 2
        self.assertEqual(outline(text), ())  # Never infer new headings from flattened text.

    def test_odt_levels_and_unicode_after_translation(self):
        from open_law_lens.library import DisplayText, normalize_display_quote_stacks
        from open_law_lens.opinion_formatting import DisplayStyleSpan
        text = '''😀 "'café'"\nRésumé\nRésumé'''
        a, b = text.index('Résumé'), text.rindex('Résumé')
        display = normalize_display_quote_stacks(DisplayText(text, '', [], [
            DisplayStyleSpan('heading', a, a + 6), DisplayStyleSpan('brief-subheading', b, b + 6)]))
        for kind in ('brief', 'socf'):
            rows = outline(display.text, kind, headings=tuple((s.start_offset, s.end_offset, level)
                           for s, level in zip(display.style_spans, (1, 4))))
            self.assertEqual([(r.offset, r.depth) for r in rows], [(a - 2, 0), (b - 2, 3)])
            self.assertEqual([r.label for r in rows], ['Résumé', 'Résumé'])

    def test_markdown_uses_supported_headings_outside_tables(self):
        text = 'Title\nCell\nHeading\nBold\nQuote\nItem\nNested'
        for kind in ('answer', 'report'):
            rows = outline(text, kind, titles=('Title',), headings=((0, 5, 1), (6, 10, 1),
                           (11, 18, 3), (35, 41, 4), (19, 23, 9)), tables=((6, 10),))
            self.assertEqual([(r.label, r.depth) for r in rows], [('Heading', 0), ('Nested', 1)])

    def test_split_and_compound_with_exact_parenthesis_and_captions(self):
        text = ('300.  (a) Main caption\n  (1)\n    Split words here\n(2) Second refers to (d).\n'
                '(b)(1)(A) Compound caption\n(B) Skip\n(i) Nested\n(2) one two three four five six seven eight nine ten eleven\n'
                '(Subd (b) amended effective May 1.)\n(c) Last\nHistory\n(d) Not body')
        rows = outline(text, 'statute')
        self.assertEqual([(r.label, r.depth) for r in rows], [
            ('(a) Main caption', 0), ('(a)(1) Split words here', 1), ('(a)(2) Second refers to (d).', 1),
            ('(b)(1)(A) Compound caption', 0), ('(b)(2) one two three four five six seven eight nine ten…', 1),
            ('(c) Last', 0)])
        self.assertEqual([text[r.offset] for r in rows], ['('] * len(rows))
        self.assertEqual(rows[1].offset, text.index('(1)'))
        self.assertEqual([text[r.offset:r.emphasis_end] for r in rows],
                         ['(a)', '(1)', '(2)', '(b)(1)(A)', '(2)', '(c)'])

    def test_rule_prefix_numbered_only_and_marker_alone(self):
        text = 'Rule 8.1115.  (1)\nRule 8.1115.  (2) Next\nAdvisory Committee Comment to rule 8.1115\n(3) Ignored'
        rows = outline(text, 'rule')
        self.assertEqual([(r.label, r.depth, r.offset) for r in rows], [
            ('(1)', 0, text.index('(1)')), ('(2) Next', 0, text.index('(2)'))])

    def test_long_rule_caption_and_standalone_amendment_annotations(self):
        caption = 'Mandatory notice requirements for an expedited appeal involving more than one party'
        text = (f'(a) {caption}\nA party must give notice.\n'
                '(a) amended effective January 1.\n(b) Other\n(Amended by Stats. 2026.)\n(c) Ignored')
        rows = outline(text, 'rule')
        self.assertEqual([r.label for r in rows], [f'(a) {caption}', '(b) Other'])
        self.assertEqual([text[r.offset:r.emphasis_end] for r in rows], [f'(a) {caption}', '(b)'])

    def test_roman_ambiguity_does_not_reparent_numbered_children(self):
        text = '(h) First\n(1) Child\n(A) Inside\n(i) Roman\n(ii) Roman\n(2) Second\n(i) Alphabetic\n(j) Last'
        self.assertEqual([r.label for r in outline(text, 'rule')], [
            '(h) First', '(h)(1) Child', '(h)(2) Second', '(i) Alphabetic', '(j) Last'])
        self.assertEqual(outline('(i) Unknown\n(1) No certain parent', 'statute'), ())

    def test_pages_before_excerpts_chosen_separately_per_opinion(self):
        first = '[*10] Title\n[*11] More.'
        second = '[Slip opn. p. 2] Other\n[Slip opn. p. 3] More.'
        text = first + '\n\n' + second
        markers = ['[*10]', '[*11]', '[Slip opn. p. 2]', '[Slip opn. p. 3]']
        pages = tuple((text.index(m), text.index(m) + len(m), str(n), m)
                      for m, n in zip(markers, (10, 11, 2, 3)))
        a = text.index('Title')
        later = first.index('More')
        self.assertEqual([r.label for r in outline(first, pages=pages[:2],
                         headings=((later, later + 4, 1),))], ['More'])
        rows = outline(text, pages=pages, opinions=((0, len(first)), (len(first) + 2, len(text))),
                       headings=((a, a + 5, 1),))
        self.assertEqual([r.label for r in rows], ['Opinion 1', 'Page 11', 'Opinion 2', 'Slip p. 3'])
        self.assertEqual([r.label for r in outline(first, pages=pages[:2])], ['Page 10', 'Page 11'])
        self.assertEqual(outline(first, pages=(pages[0], (0, 5, '12', '[*12]'))), ())

    def test_fallback_excerpts_long_block_and_many_lines(self):
        text = 'Title\n' + 'Word sentence. ' * 280
        rows = outline(text, headings=((0, 5, 1),))
        self.assertEqual(len(rows), 5)
        for i, r in enumerate(rows):
            self.assertTrue(text[r.offset:].startswith(r.label.rstrip('…')))
            self.assertLess(abs(len(text) * i / 5 - r.offset), 140)
        text = '[*1]\n' + 'cell\n' * 10 + 'text\n' * 30
        rows = outline(text, 'answer', tables=((5, 55),))
        self.assertTrue(rows)
        self.assertTrue(all(r.label == 'text' and r.offset >= 55 for r in rows))
        self.assertEqual(outline('a\n' * 39), ())
        self.assertEqual(outline('z' * 2999), ())

    def test_empty_invalid_and_duplicate_offsets(self):
        for text in ('', '  ', 'No substantive divisions.'):
            self.assertEqual(outline(text, headings=((-1, 4, 1), (0, 99, 1), (2, 1, 2)),
                             opinions=((-1, 10),), pages=((0, 1, '0', 'x'),)), ())
        self.assertEqual(outline('Title', 'brief', headings=((0, 5, 1),) * 2), ())
