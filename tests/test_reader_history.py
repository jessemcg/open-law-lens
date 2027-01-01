import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from open_law_lens.reader_history import Position, ReaderHistory


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.h = ReaderHistory()

    def open(self, name, display=None):
        self.h.begin()
        self.assertTrue(self.h.commit(('case', name), display or name, self.h.token))

    def step(self, direction):
        v = self.h.traverse(direction)
        self.assertTrue(self.h.commit(v.key, v.display, self.h.token))
        return v

    def test_repeated_visits_independent_positions_and_refresh(self):
        h = self.h
        self.assertIsNone(h.traverse(-1))
        self.open('A')
        self.assertIsNone(h.traverse(-1))
        h.capture(Position(42, -13))
        self.open('A', 'official')
        self.open('B')
        self.open('A')
        h.capture(Position(9, 3))
        self.assertEqual(len(h.visits), 3)
        self.step(-1)
        first = self.step(-1)
        self.assertEqual(first.position, Position(42, -13))
        self.assertEqual(first.display, 'official')
        self.step(1)
        self.assertEqual(self.step(1).position, Position(9, 3))
        self.assertIsNone(h.traverse(1))

    def test_displaced_first_link_failure_refresh_and_branch(self):
        h = self.h
        self.open('A')
        h.capture(Position(900, -3))
        h.begin()
        h.capture(Position())
        self.assertEqual(self.step(-1).position.offset, 900)
        self.open('B')
        self.step(-1)
        h.begin()
        self.assertEqual(h.target(1).display, 'B')
        self.assertEqual(self.step(-1).display, 'A')
        self.open('A', 'upgrade')
        self.assertEqual(h.target(1).display, 'B')
        self.open('C')
        self.assertIsNone(h.target(1))
        self.assertEqual([v.display for v in h.visits], ['upgrade', 'C'])

    def test_rapid_reversal_supersedes_success_and_capture(self):
        h = self.h
        for name in 'ABC':
            self.open(name)
        h.capture(Position(88, -6))
        old = h.traverse(-1)
        token = h.token
        self.assertEqual(h.traverse(-1).display, 'A')
        h.capture(Position())
        self.assertEqual(h.current.position.offset, 88)
        self.assertIs(self.step(1), old)
        self.assertFalse(h.commit(old.key, 'late', token))
        self.assertEqual(h.current.display, 'B')
        self.assertEqual(len(h.visits), 3)

    def test_evict_prune_active_and_pending_and_reset(self):
        h = self.h
        for i in range(52):
            self.open(str(i))
        self.assertEqual((len(h.visits), h.visits[0].display), (50, '2'))
        self.step(-1)
        h.prune(lambda k: k[1] in {'49', '50'})
        self.assertEqual((h.target(-1).display, h.target(1).display), ('48', '51'))
        lost = h.traverse(1)
        token = h.token
        h.prune(lambda k: k == lost.key)
        self.assertFalse(h.commit(lost.key, lost.display, token))
        self.assertEqual(self.step(-1).display, '48')
        h.reset()
        self.assertFalse(h.visits)
        self.assertIsNone(h.current)
        self.assertIsNone(h.target(-1))
        self.assertIsNone(h.target(1))


class ReaderGuardTests(unittest.TestCase):
    def setUp(self):
        from open_law_lens import app
        self.ui = app
        self.window = app.OpenLawLensWindow
        self.w = SimpleNamespace(_case_load_generation=5, _research_cache_generation=2,
                                 _apply_error=Mock(), client=Mock())

    def test_late_case_number_success_slip_and_deferred_open_are_inert(self):
        w = self.w
        for gen, cache in [(4, 2), (5, 1)]:
            self.assertFalse(self.window._finish_case_number_cluster_lookup(w, {}, 'A123456', cache, gen))
            self.assertFalse(self.window._finish_case_number_direct_slip_lookup(w, {}, None, '', 'A123456', cache, gen))
        self.assertFalse(self.window.open_authority_text(w, '1 Cal.5th 1', 4))
        self.assertFalse(w.client.mock_calls)

    def test_superseded_case_number_requests_do_not_publish_resources(self):
        from open_law_lens import slip_opinions
        client = self.ui.CourtListenerClient(cache=Mock(), library=Mock())
        with patch.object(client, '_request_json', return_value={'id': 42}):
            client.fetch_url('/api/rest/v4/clusters/42/', kind='clusters', refresh=True,
                             still_current=lambda: False)
        client.cache.write_resource.assert_not_called()
        with patch('open_law_lens.client.fetch_slip_opinion', return_value=Mock()):
            client.fetch_slip_opinion('A123456', still_current=lambda: False)
        client.cache.write_slip_opinion_payload.assert_not_called()
        path = Mock()
        with patch.object(slip_opinions, 'urlopen') as fetch:
            fetch.return_value.__enter__.return_value.read.return_value = b'synthetic'
            with self.assertRaises(slip_opinions.SlipOpinionError):
                slip_opinions._download_pdf('https://example.invalid/sample.pdf', path, timeout=1,
                                            still_current=lambda: False)
        path.write_bytes.assert_not_called()

    def test_late_case_number_error_and_lookup_supersession(self):
        w = self.w
        w.client.search_cases.side_effect = OSError('synthetic')
        with patch.object(self.ui.GLib, 'idle_add') as idle:
            self.window._case_number_lookup_worker(w, 'A123456', 5, 2)
        w._case_load_generation += 1
        callback, *args = idle.call_args.args
        callback(*args)
        w._apply_error.assert_not_called()
        w.client.search_cases.side_effect = None
        self.window._case_number_lookup_worker(w, 'A123456', 5, 2)
        w.client.fetch_url.assert_not_called()
        w.client.fetch_slip_opinion.assert_not_called()

    def test_unsuccessful_set_load_and_clear_preserve_history(self):
        w = self.w
        w._set_status = Mock()
        w._reset_reader = Mock()
        w.client.cache.detach_for_clear.side_effect = OSError('synthetic')
        w.client.library.load_research_set_into_cache.side_effect = ValueError('synthetic')
        self.window._on_clear_cache(w, None, None)
        self.window._on_load_research_set_clicked(w, None, 1)
        w._reset_reader.assert_not_called()
        self.assertEqual(w._research_cache_generation, 2)

    def test_successful_set_load_resets_before_selecting_first_item(self):
        w = self.w
        w._history = ReaderHistory()
        w._history.commit(('rule', 'old'), 'prior set', 0)
        w._reset_reader = self.window._reset_reader.__get__(w)
        w._clear_brief_search_session = w._clear_display = Mock()
        w._set_active_research_set = w._refresh_case_suggestion_index_async = w._set_status = Mock()
        w.client.library.load_research_set_into_cache.return_value = SimpleNamespace(name='new', item_count=1)

        def select_first(*args, **kwargs):
            self.assertTrue(kwargs['select_first'])
            self.assertFalse(w._history.visits)
            w._history.commit(('rule', 'new'), 'new set', w._history.token)

        w._set_sidebar_authorities = select_first
        self.window._on_load_research_set_clicked(w, None, 1)
        self.assertIsNone(w._history.target(-1))
        self.assertEqual(w._history.current.display, 'new set')

    def test_stale_restore_cannot_move_scroll_adjustment(self):
        w = self.w
        w._history = ReaderHistory()
        w._reader_navigation = 7
        w.reader_view = Mock()
        for gen, token, serial in [(4, 0, 7), (5, 0, 6), (5, 1, 7)]:
            self.assertFalse(self.window._restore_visit(w, gen, token, serial, Position(18, -5), 1))
        self.assertFalse(w.reader_view.mock_calls)

    def test_case_traversal_uses_retained_payload_and_no_worker(self):
        w = self.w
        w._history = ReaderHistory()
        w._reader_navigation = 1
        w._sync_reader_history = w._clear_brief_search_session = w._capture_current_reader_position = Mock()
        w._begin_case_load = Mock(return_value=6)
        w._start_reader_payload_render = Mock()
        w._replay_reader = self.window._replay_reader.__get__(w)
        w._law_session = session = object()
        payload = self.ui.build_case_reader_payload({'id': 4}, [self.ui.DisplayText('Opinion', '', [], [])])
        w._history.commit(('case', '4'), payload, 0)
        w._history.commit(('rule', '2'), 'other', 0)
        self.window._traverse_reader(w, None, None, -1)
        result = w._start_reader_payload_render.call_args.args[0]
        self.assertEqual((result.generation, result.cache_generation, result.history_token), (6, -1, 1))
        self.assertIs(result.cited_links, payload.cited_links)
        self.assertIs(w._law_session, session)
        self.assertFalse(w.client.mock_calls)
        self.assertFalse(w._pending_auto_scholar_query)
        self.assertEqual(w._history.cursor, 1)
