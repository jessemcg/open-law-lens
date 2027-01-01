import unittest

from open_law_lens.library import opinion_display_text
from open_law_lens.reader_footnotes import build_opinion_index, selection_pinpoint


def reader(source, provider='courtlistener', opening=614, base=0):
    key = 'html' if provider == 'courtlistener' else 'plain_text'
    display = opinion_display_text({key: source, 'source_provider': provider})
    index = build_opinion_index(display, base, opening, provider)
    return ' ' * base + display.text, index


def pinpoint(text, index, phrase):
    start = text.index(phrase)
    return selection_pinpoint((index,), text, start, start + len(phrase))


class ReaderFootnoteTests(unittest.TestCase):
    def pair(self, text, index, first, second):
        forward, back = index.links
        for link, reverse, source, target in ((forward, back, first, second), (back, forward, second, first)):
            self.assertEqual(text[link.start_offset:link.end_offset], source)
            self.assertEqual(link.destination, (reverse.start_offset, reverse.end_offset))
            self.assertEqual(text[slice(*link.destination)], target)
        self.assertLess(forward.start_offset, back.start_offset)

    def test_source_forms(self):
        examples = [
            ('<p>É *617 ( <i>test</i>).<footnotemark><b>3</b></footnotemark></p>'
             '<div class="footnotes"><footnote label="3"><p>First.</p><p>Last.</p></footnote></div>', '[3]', '[3]'),
            ('*617 Test.<a class="footnote" id="r" href="#n"><sup>3</sup></a>'
             '<div class="footnote" id="n"><p><a href="#r">3</a> Last.</p></div>', '3', '3'),
            ('*617 Test.<sup id="r"><a href="#n">3</a></sup>'
             '<p id="n"><a href="#r">[3]</a> Last.</p>', '3', '[3]'),
            ('*617 Test.<sup id="r"><a href="#n">3</a></sup>'
             '<div id="n"><p><a href="#r">3</a> First.</p><p>Last.</p></div>', '3', '3'),
            ('*617 Test.<sup>[3]</sup><h3>FOOTNOTES</h3><p>[3] First.</p><p>Last.</p>', '[3]', '[3]'),
        ]
        for source, first, second in examples:
            with self.subTest(source=source):
                text, index = reader(source, base=19)
                self.pair(text, index, first, second)
                self.assertEqual(pinpoint(text, index, 'Last.'), '617, fn. 3')

    def test_courtlistener_labeled_div_uses_printed_backlink(self):
        # CAP supplies both a label attribute and an actual, unbracketed
        # backlink on its own line. The div must not synthesize a second label.
        source = ('<opinion><p><span citation-index="1" class="star-pagination" label="106">*106</span>'
                  ' Holding. <a class="footnote" href="#fn3" id="fn3_ref">\n  3\n </a> Later.</p>'
                  '<p>*107 End.</p><div class="footnotes"><div class="footnote" id="fn3" label="3">\n'
                  '<a class="footnote" href="#fn3_ref">\n  3\n </a>\n<p id="b128-11">First.</p>'
                  '<p>Second.</p></div></div></opinion>')
        text, index = reader(source, opening=104)
        self.assertEqual(text, '[*106] Holding. 3 Later.\n\n[*107] End.\n\n3\n\nFirst.\n\nSecond.')
        self.pair(text, index, '3', '3')
        self.assertEqual(index.links[0].destination[0], text.index('3\n\nFirst.'))
        for phrase in ('3', 'First.', 'Second.'):
            self.assertEqual(pinpoint(text, index, phrase), '106, fn. 3')
        for broken in (source.replace('label="3"', 'label="4"'),
                       source.replace('href="#fn3_ref"', 'href="#wrong"'),
                       source.replace('3\n </a>\n<p', '4\n </a>\n<p')):
            text, index = reader(broken, opening=104)
            self.assertFalse(index.links)
            self.assertIsNone(pinpoint(text, index, 'Second.'))

    def test_page_evidence_and_boundaries(self):
        body = '*617 Start.<footnotemark>3</footnotemark> More.<footnotemark>4</footnotemark> '
        body += ' '.join(f'*{p} body' for p in range(618, 640))
        text, index = reader(body + '<footnote label="3">Before *618 After.</footnote>'
                             '<footnote label="4">Next.</footnote>')
        for phrase, expected in [('Before', '617, fn. 3'), ('After.', '618, fn. 3'),
                                 ('Next.', '617, fn. 4'), ('[3]', '617, fn. 3'),
                                 ('Start.[3]', '617'), ('Before [*618] After.', '617–618, fn. 3'),
                                 ('After.\n\n', '618, fn. 3'), ('After.\n\n[4]', None)]:
            self.assertEqual(pinpoint(text, index, phrase), expected, phrase)
        self.assertEqual(selection_pinpoint((index,), text, text.index('Before'), text.index('[*618]', text.index('Before'))), '617, fn. 3')
        self.assertIsNone(selection_pinpoint((index,), text, 0, len(text)))

    def test_no_guesses(self):
        mark = '<footnotemark>3</footnotemark>'
        note = '<footnote label="3">Body.</footnote>'
        for source in (mark * 2 + note, mark + note * 2, note, mark + '<footnote>Body.</footnote>',
                       mark + '<footnote label="3">Body.',
                       '<a class="footnote" href="#wrong">3</a><div id="n" class="footnote">3 Body.</div>'):
            text, index = reader('*617 A.' + source)
            self.assertFalse(index.links, source)
            self.assertIsNone(pinpoint(text, index, 'Body.'))
        text, index = reader('*617 A.' + mark + '<footnote label="3"></footnote>')
        self.assertFalse(index.links)
        self.assertIsNone(pinpoint(text, index, '[3]'))
        text, index = reader('*617 Test.<footnotemark>†</footnotemark><footnote label="†">Body.</footnote>')
        self.pair(text, index, '[†]', '[†]')
        self.assertIsNone(pinpoint(text, index, 'Body.'))

    def test_unknown_opening_local_and_conflicting_evidence(self):
        source = 'A.<footnotemark>3</footnotemark> *617 B. *618 C.<footnote label="3">First. *618 Last.</footnote>'
        text, index = reader(source)
        self.assertIsNone(pinpoint(text, index, 'First.'))
        self.assertEqual(pinpoint(text, index, 'Last.'), '618, fn. 3')
        text, index = reader(source, opening=616)
        self.assertIsNone(pinpoint(text, index, 'First.'))  # 616 -> 618 skips a page
        text, index = reader(source.replace(' *618 Last.', ' Last.'), opening=616)
        self.assertEqual(pinpoint(text, index, 'First.'), '616, fn. 3')
        for source in ('*617 *619', '*617 *617', '*617 *616', '*617 *9999',
                       '<a class="page-label" data-label="617">*618</a>'):
            text, index = reader(source + ' A.<footnotemark>3</footnotemark><footnote label="3">Body.</footnote>')
            self.assertEqual(len(index.links), 2)
            self.assertIsNone(pinpoint(text, index, 'Body.'))

    def test_symbol_and_ambiguous_scholar_boundaries(self):
        text, index = reader('*617 Order.[*]\n\n[*] Text.', 'google_scholar')
        self.pair(text, index, '[*]', '[*]')
        self.assertIsNone(pinpoint(text, index, 'Text.'))
        for source in ('*617 See [1]\n\n[1] 11 Cal.5th 614.',
                       '*617 Result.[3]\n\n[3] Text.\n\n[1999] More.',
                       '*617 Discussion.[3]\n\n[3] Text.\n\nCONCLUSION\n\nMore.',
                       '*617 Result.[3]\n\n[3] Text.\n\n1. Stray item.'):
            text, index = reader(source, 'google_scholar')
            self.assertFalse(index.links)
            self.assertIsNone(pinpoint(text, index, text.splitlines()[2]))

    def test_body_before_first_break_uses_preceding_page(self):
        text, index = reader('Opening words. *1341 Next page. *1342 Last.', opening=1339)
        self.assertEqual(pinpoint(text, index, 'Opening words.'), '1340')
        self.assertEqual(pinpoint(text, index, 'words. [*1341] Next'), '1340–1341')
        self.assertEqual(pinpoint(text, index, 'Next page.'), '1341')
        for source in ('Opening words.', 'Opening words. *1339 Next.',
                       'Opening words. *1341 Next. *1343 Gap.'):
            text, index = reader(source, opening=1339)
            self.assertIsNone(pinpoint(text, index, 'Opening words.'))

    def test_unknown_page_allows_navigation_but_not_copy(self):
        source = 'Body.<footnotemark>3</footnotemark> *617 Last.<footnote label="3">Note.</footnote>'
        for opening, base in ((0, 0), (616, 100), (614, 0)):
            text, index = reader(source, opening=opening, base=base)
            self.pair(text, index, '[3]', '[3]')
            self.assertIsNone(pinpoint(text, index, 'Note.'))
        text, index = reader('*617 Body.<footnotemark>3</footnotemark> *618 Last.'
                             '<footnote label="3">Note. *619 Outside.</footnote>')
        self.pair(text, index, '[3]', '[3]')
        self.assertIsNone(pinpoint(text, index, 'Note.'))

    def test_reciprocal_ids_disambiguate_repeated_labels_only_when_consistent(self):
        source = ('*617 A.<a class="footnote" id="a" href="#x">1</a> '
                  '*618 B.<a class="footnote" id="b" href="#y">1</a>'
                  '<div class="footnotes"><div class="footnote" id="y"><a href="#b">1</a> Two.</div>'
                  '<div class="footnote" id="x"><a href="#a">1</a> One.</div></div>')
        text, index = reader(source)
        self.assertEqual(len(index.links), 4)
        self.assertEqual(pinpoint(text, index, 'One.'), '617, fn. 1')
        self.assertEqual(pinpoint(text, index, 'Two.'), '618, fn. 1')
        for broken in (source.replace('id="a"', 'id="b"'),
                       source.replace('href="#a"', 'href="#b"').replace('href="#y"', 'href="#x"')):
            text, index = reader(broken)
            self.assertFalse(index.links)
            self.assertIsNone(pinpoint(text, index, 'One.'))

    def test_quote_stack_and_page_anchor_at_start_of_note(self):
        source = ('<p>😀 Proof "`"disappears"\'" ( <em>É</em>) '
                  '<a class="page-label" data-label="617">*617</a> A.<footnotemark>2</footnotemark></p>'
                  '<footnote label="2"><p><a class="page-label" data-label="617">*617</a> Details.</p></footnote>')
        text, index = reader(source)
        self.pair(text, index, '[2]', '[2]')
        self.assertEqual(pinpoint(text, index, 'Details.'), '617, fn. 2')
        self.assertEqual(index.body_pages, ((0, 616), (text.index('[*617]'), 617)))
        self.assertIn('(É)', text)
        self.assertIn('"`disappears\'"', text)

    def test_scholar_note_is_not_on_final_body_page(self):
        source = ('*617 First.[3] Second.[4] ' + ' '.join(f'*{p} prose.' for p in range(618, 640))
                  + '\n\n[3] Start.\n\n*618 More.\n\n[*] Separate.\n\n[4] Last.')
        text, index = reader(source, 'google_scholar')
        self.assertEqual(len(index.links), 4)
        self.assertEqual(pinpoint(text, index, 'Start.'), '617, fn. 3')
        self.assertEqual(pinpoint(text, index, 'More.'), '618, fn. 3')
        self.assertIsNone(pinpoint(text, index, 'Separate.'))
        self.assertEqual(pinpoint(text, index, 'Last.'), '617, fn. 4')
        self.assertEqual(pinpoint(text, index, '[*639] prose.'), '639')
        for bad in (source.replace('Second.[4]', 'Second.[3]'), source.replace('[4] Last.', '[2] Last.'),
                    source + '\n\nAPPENDIX\n\nMore text.', source + '\n\n[4] Restart.'):
            text, index = reader(bad, 'google_scholar')
            self.assertFalse(index.links)
            self.assertIsNone(pinpoint(text, index, 'Last.'))

    def test_scholar_only(self):
        source = '*617 Body.[3] *618 Later.\n\n[3] First.\n\n*618 Continuation.'
        text, index = reader(source, 'google_scholar')
        self.pair(text, index, '[3]', '[3]')
        self.assertEqual(pinpoint(text, index, 'Continuation.'), '618, fn. 3')
        self.assertFalse(reader(source, 'other')[1].links)
        for ambiguous in (source + '\n\n[3] Restart.', source + '\n\nDISSENT', source.replace('Body.[3]', 'Body.'),
                          source.replace('Body.[3]', 'p. [3]'), source + '\n\n[4] List item.'):
            text, index = reader(ambiguous, 'google_scholar')
            self.assertFalse(index.links, ambiguous)
            self.assertIsNone(pinpoint(text, index, 'First.'))
        text, index = reader(source + '\n\n[*] Separate.', 'google_scholar')
        self.assertIsNone(pinpoint(text, index, 'Separate.'))
