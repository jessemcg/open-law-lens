"""Find request, edit and viewport tests with a real buffer and no desktop input."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from open_law_lens import app
from open_law_lens.reader_find import ReaderFind, literal_match_ranges


class Reader(ReaderFind):
    _reader_find_verified_quote = False
    _update_reader_find_count = app.OpenLawLensWindow._update_reader_find_count
    _move_reader_find_match = app.OpenLawLensWindow._move_reader_find_match
    _close_reader_find = app.OpenLawLensWindow._close_reader_find

    def __init__(self):
        self.reader_buffer = app.Gtk.TextBuffer()
        self._reader_find_tag = self.reader_buffer.create_tag('ordinary')
        self._reader_find_current_tag = self.reader_buffer.create_tag('current')
        self._reader_find_count_label = Mock()
        self._reader_find_bar = Mock()
        self._reader_find_bar.get_visible.return_value = True
        self._reader_find_entry = Mock()
        self.reader_view = Mock()
        self.top = 0
        self.reader_view.get_visible_rect.side_effect = lambda: SimpleNamespace(x=0, y=self.top, width=20, height=20)
        self.reader_view.get_iter_at_location.side_effect = lambda x, y: (
            True, self.reader_buffer.get_iter_at_offset(y))
        self._reader_text = 'Loading...'
        self._invalidate_find_buffer()

    def edit(self, value):
        self._reader_find_entry.get_text.return_value = value
        self._queue_find()

    def complete(self, text):
        self._reader_text = text
        self.reader_buffer.set_text(text)
        self._reader_text_ready()


class Find(unittest.TestCase):
    def setUp(self):
        self.w = Reader()
        self.addCleanup(self.w._cancel_find_work)

    def pump(self):
        context = app.GLib.MainContext.default()
        for _ in range(200):
            if not self.w._find_idle and not self.w._paint_idle:
                return
            context.iteration(False)
        self.fail('Find did not settle')

    def test_pending_edit_replacement_escape_and_reopen(self):
        w = self.w
        with patch('open_law_lens.reader_find.literal_match_ranges', wraps=literal_match_ranges) as scan:
            w.edit('Loading')
            w.edit("court's")
            self.pump()
            scan.assert_not_called()
            w.complete('😀 Court’s ruling')
            self.pump()
            self.assertEqual(w._reader_find_matches, [(2, 9)])
            w._invalidate_find_buffer()
            w.complete('The court’s opinion')
            self.pump()
            self.assertEqual(w._reader_find_matches, [(4, 11)])
            w.edit('opinion')
            w._close_reader_find(clear_entry=False)
            self.pump()
            self.assertEqual(scan.call_count, 2)
            self.assertFalse(w._reader_find_matches)
            app.OpenLawLensWindow._open_reader_find(w)
            self.pump()
            self.assertEqual(w._reader_find_matches, [(12, 19)])

    def test_scroll_and_next_only_change_differences(self):
        w = self.w
        w.complete('e' * 15184)
        with patch('open_law_lens.reader_find.literal_match_ranges', wraps=literal_match_ranges) as scan:
            w.edit('ee')
            w.edit('e')
            self.pump()
            self.assertEqual(len(w._find_visible), 40)
            with patch.object(w, '_tag_find', wraps=w._tag_find) as apply:
                w._move_reader_find_match(1)
                self.pump()
                self.assertEqual(apply.call_count, 2)
            w._reader_find_count_label.set_text.assert_called_with('2/15184')
            w.top = 100
            w._queue_find_paint()
            self.pump()
            self.assertEqual(w._find_visible, {(i, i + 1) for i in range(80, 140)})
            position = w.reader_buffer.get_iter_at_offset(1)
            self.assertTrue(position.has_tag(w._reader_find_current_tag))
            self.assertFalse(position.has_tag(w._reader_find_tag))
            scan.assert_called_once()

    def test_navigation_invalidates_scheduled_match_and_paint(self):
        w = self.w
        w.complete('a' * 9000)
        w.edit('a')
        app.OpenLawLensWindow._new_reader_request(w)
        self.pump()
        self.assertIsNone(w._find_buffer)
        self.assertFalse(w._reader_find_matches or w._find_visible)
        w.reader_view.scroll_to_iter.assert_not_called()
