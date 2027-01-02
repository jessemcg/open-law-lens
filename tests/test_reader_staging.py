"""Reader CPU equivalence, request-local reuse and the GTK completion barrier."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from open_law_lens import app, citation_links as links
from open_law_lens.cache import JsonCache
from open_law_lens.client import CourtListenerClient
from open_law_lens.library import CaseLibrary, DisplayText, opinion_display_text
from open_law_lens.reader_jobs import Annotation, Decorations, Extraction
from open_law_lens.reader_processes import ReaderProcesses

CLUSTER = dict(id=42, case_name='Synthetic v. Example', court_id='cal',
               citations=[dict(volume=1, reporter='Cal.5th', page=373)])
SLIP = 'In re L.G. (Mar. 6, 2026, A173218) ___ Cal.App.5th ___'


class Staging(unittest.TestCase):
    def test_selection_and_storage_fallback(self):
        with TemporaryDirectory() as root:
            library = CaseLibrary(Path(root) / 'library.sqlite')
            client = CourtListenerClient(JsonCache(Path(root) / 'cache'), library)
            library.ensure()
            library.upsert_cluster(CLUSTER)
            first = dict(id=1, type='010combined', html_with_citations=(
                '<p>Stored <page-number label="373">*373</page-number> text.</p>'))
            library.upsert_opinion(first, cluster=CLUSTER)
            imported = dict(type='010combined', source_type='user_imported_official_text')
            candidates = [dict(id=1, plain_text='Not selected', type='010combined'),
                          dict(plain_text='Other'), dict(imported, plain_text='The first opinion is affirmed.'),
                          dict(imported, plain_text='The later opinion is reversed.'), dict(imported, plain_text='')]
            extract = Mock(wraps=opinion_display_text)
            pairs = client.reader_opinion_displays(candidates, extract=extract)
            self.assertEqual(extract.call_count, len(candidates))
            self.assertEqual(pairs, [(candidates[3], opinion_display_text(candidates[3]))])
            self.assertEqual(client.reader_opinions(candidates), [candidates[3]])
            expected = opinion_display_text(first)
            self.assertEqual(client.opinion_display(candidates[0]), expected)
            with library.connection() as conn:
                conn.execute("UPDATE opinions SET opinion_json='invalid' WHERE opinion_id='1'")
            fallback = client.opinion_display(candidates[0], extract=extract)
            self.assertEqual(extract.call_count, len(candidates))
            self.assertEqual((fallback.text, fallback.page_markers), (expected.text, expected.page_markers))
            self.assertTrue(fallback.page_markers)

    def test_slip_match_sharing_and_grammar(self):
        for text, scans in [(SLIP, 1), (SLIP.replace('___', '__'), 0), ('Malformed ___ .', 1)]:
            with patch.object(links, 'SLIP_PUBLISHED_CITATION_RE', wraps=links.SLIP_PUBLISHED_CITATION_RE) as regex:
                result = Annotation(text, links.CitationContext(california=True), ()).run()
                self.assertEqual(regex.finditer.call_count, scans)
            self.assertEqual(result.links, tuple(links.cited_case_links(text)))
            self.assertEqual(result.italics, tuple(links.citation_italic_spans(text)))
        self.assertEqual(links.cited_case_links(SLIP)[0].lookup_text, 'A173218')

    def test_real_workers_preserve_core_and_per_opinion_offsets(self):
        pool = ReaderProcesses()
        self.addCleanup(pool.close)
        raw = dict(html_with_citations=(
            '<h2>DISCUSSION</h2><p>😃 <page-number label="373">*373</page-number> “Evidence.”</p>'
            '<p>All further statutory references are to the Welfare and Institutions Code unless otherwise indicated.</p>'
            '<p>See section 300. ' + SLIP + '.<footnotemark>3</footnotemark></p>'
            + ('<p>' + 'The court examined this evidence. ' * 6 + '</p>') * 85
            + '<div class="footnotes"><footnote label="3"><p>Note.</p></footnote></div>'))
        display = pool.run(Extraction.select(raw), lambda: True)
        self.assertEqual(display, opinion_display_text(raw))
        self.assertTrue(display.heading_evidence)
        second = opinion_display_text(dict(plain_text='Section 300. See Gov. Code, § 815.6.'))
        for provider, mode in [('courtlistener', 'official'), ('google_scholar', 'official'),
                               ('california_courts', 'slip')]:
            opts = dict(generation=7, cache_generation=-1, opinion_ids=('1', '2', '3'),
                        displayed_opinion_ids=('1', '3'), source_provider=provider, pagination_mode=mode)
            core = app.build_case_reader_core(CLUSTER, [display, second], **opts)
            self.assertFalse(core.cited_links or core.italic_spans)
            job = app.case_annotation(core)
            result = pool.run(job, lambda: True)
            final = app.assemble_case(core, result)
            self.assertEqual(final, app.build_case_reader_payload(CLUSTER, [display, second], **opts))
            self.assertIs(final.text, core.text)
            self.assertEqual(final.italic_spans, links.citation_italic_spans(final.text))
            expected = []
            for index in core.footnotes:
                a, b = index.bounds
                expected.extend(replace(link, start_offset=a + link.start_offset, end_offset=a + link.end_offset)
                                for link in links.collect_authority_links(core.text[a:b], context=job.context,
                                    occupied_ranges=index.occupied(), excluded_case_citations=job.exclusions))
                expected.extend(index.links)
            self.assertEqual(final.cited_links, expected)
            if provider == 'courtlistener':
                self.assertEqual(len(final.footnotes[0].links), 2)
            self.assertEqual(sum(isinstance(link, app.StatuteLink) for link in expected), 2)
            self.assertEqual(final.authority.identity.fingerprint, core.authority.identity.fingerprint)
            self.assertEqual(final.page_markers[0].start_offset, final.text.index('[*373]'))
            self.assertEqual(app.selection_pinpoint(final.footnotes, final.text, 20, 23),
                             app.selection_pinpoint(core.footnotes, core.text, 20, 23))

    def test_join_either_order_once_and_exclude_stale_render(self):
        core = app.build_case_reader_core(CLUSTER, [DisplayText('Text', '', [])])
        for first in ('style', 'analysis'):
            render = app._CaseRender(core, object())
            owner = SimpleNamespace(_case_render=render, _render_current=lambda p: p is core,
                                    _apply_reader_payload_italic_chunk=Mock())
            owner._join_case_render = lambda state: app.OpenLawLensWindow._join_case_render(owner, state)
            receive = lambda: app.OpenLawLensWindow._annotations_received(owner, render, Decorations((), ()))
            with patch.object(app.GLib, 'idle_add') as idle:
                if first == 'analysis':
                    receive()
                else:
                    render.styled = True
                    owner._join_case_render(render)
                idle.assert_not_called()
                render.styled = True
                receive()
                owner._join_case_render(render)
                receive()
                idle.assert_called_once_with(owner._apply_reader_payload_italic_chunk, render.final, 0)
                owner._case_render = app._CaseRender(core, object())
                render.final = None
                receive()
                self.assertIsNone(render.final)

    def test_case_worker_extracts_once_and_keeps_all_ids(self):
        with TemporaryDirectory() as root:
            client = CourtListenerClient(JsonCache(Path(root)), CaseLibrary(Path(root) / 'db'))
            client.library.ensure()
            client.fetch_cluster_opinions = Mock(return_value=[dict(id=1, plain_text='Separate'),
                dict(id=2, type='010combined', plain_text='Combined')])
            client.fetch_cluster_slip_opinion = Mock(return_value=None)
            window = SimpleNamespace(_case_load_generation=2, client=client, _stage_case=Mock(),
                                     _reader_processes=ReaderProcesses(enabled=False))
            with patch.object(client, 'opinion_display', wraps=client.opinion_display) as extract:
                app.OpenLawLensWindow._case_worker(window, CLUSTER, 2, -1)
            self.assertEqual(extract.call_count, 2)
            window._stage_case.assert_called_once()
            options = window._stage_case.call_args.kwargs
            self.assertEqual(options['opinion_ids'], ('1', '2'))
            self.assertEqual(options['displayed_opinion_ids'], ('2',))
            self.assertEqual(options['cache_generation'], -1)
