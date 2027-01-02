"""Main-loop Find state. Ranges are complete; ordinary tags are viewport-local."""
from bisect import bisect_left, bisect_right
from time import monotonic

from gi.repository import GLib

from .reader_outline_view import navigate
from .text_search import literal_match_ranges


class ReaderFind:
    _find_revision = 0
    _find_idle = _paint_idle = 0
    _find_buffer = None
    _find_current = None

    def _cancel_find_work(self) -> None:
        self._find_revision += 1
        for source in (self._find_idle, self._paint_idle):
            if source:
                GLib.source_remove(source)
        self._find_idle = self._paint_idle = 0

    def _invalidate_find_buffer(self) -> None:
        self._find_buffer = None
        self._cancel_find_work()
        self._reader_find_matches = []
        self._reader_find_index = -1
        self._update_reader_find_count()
        self._clear_reader_find_tags()

    def _reader_text_ready(self) -> None:
        self._find_buffer = object()
        if self._reader_find_bar.get_visible() and not self._reader_find_verified_quote:
            self._queue_find()

    def _queue_find(self) -> None:
        self._cancel_find_work()
        if not self._reader_find_bar.get_visible() or self._reader_find_verified_quote:
            return
        self._reader_find_index = 0
        self._reader_find_matches = []
        self._update_reader_find_count()
        if self._find_buffer is None:
            return
        revision, buffer = self._find_revision, self._find_buffer

        def search():
            self._find_idle = 0
            if revision == self._find_revision and buffer is self._find_buffer:
                self._refresh_reader_find_matches(scroll_to_match=True)
            return False
        self._find_idle = GLib.idle_add(search, priority=GLib.PRIORITY_HIGH_IDLE)

    def _refresh_reader_find_matches(self, *, scroll_to_match: bool) -> None:
        if self._find_buffer is None:
            return
        query = self._reader_find_entry.get_text()
        self._reader_find_matches = literal_match_ranges(self._reader_text, query)
        if not self._reader_find_matches:
            self._reader_find_index = -1
        elif not 0 <= self._reader_find_index < len(self._reader_find_matches):
            self._reader_find_index = 0
        self._apply_reader_find_tags(scroll_to_match=scroll_to_match)
        self._update_reader_find_count()

    def _tag_find(self, span, tag, *, remove=False):
        operation = self.reader_buffer.remove_tag if remove else self.reader_buffer.apply_tag
        operation(tag, *(self.reader_buffer.get_iter_at_offset(p) for p in span))

    def _clear_reader_find_tags(self) -> None:
        self._find_current = None
        self._find_visible = set()
        for tag in (self._reader_find_tag, self._reader_find_current_tag):
            if tag is not None:
                self.reader_buffer.remove_tag(tag, *self.reader_buffer.get_bounds())

    def _apply_reader_find_tags(self, *, scroll_to_match: bool) -> None:
        if self._find_current:
            self._tag_find(self._find_current, self._reader_find_current_tag, remove=True)
            self._find_current = None
        if self._reader_find_matches:
            span = self._reader_find_matches[self._reader_find_index]
            self._find_current = span
            self._tag_find(span, self._reader_find_current_tag)
            start = self.reader_buffer.get_iter_at_offset(span[0])
            self.reader_buffer.place_cursor(start)
            if scroll_to_match:
                navigate(self)
                self.reader_view.scroll_to_iter(start, 0.15, True, 0.0, 0.2)
        self._queue_find_paint()

    def _queue_find_paint(self, *_args) -> None:
        if (self._paint_idle or not self._find_buffer or self._find_idle
                or self._reader_find_verified_quote or not self._reader_find_bar.get_visible()):
            return
        self._paint_idle = GLib.idle_add(self._paint_find, self._find_revision, self._find_buffer)

    def _paint_find(self, revision, buffer) -> bool:
        if revision != self._find_revision or buffer is not self._find_buffer:
            return False
        self._paint_idle = 0
        deadline = monotonic() + .004
        rect = self.reader_view.get_visible_rect()
        # Use display coordinates, not paragraph boundaries: a single wrapped
        # paragraph can span the entire document.
        top = self.reader_view.get_iter_at_location(rect.x, max(0, rect.y - rect.height))[1].get_offset()
        bottom = self.reader_view.get_iter_at_location(rect.x + rect.width, rect.y + rect.height * 2)[1]
        matches = self._reader_find_matches
        first = bisect_right(matches, top, key=lambda span: span[1])
        last = bisect_left(matches, bottom.get_offset(), key=lambda span: span[0])
        wanted = set(matches[first:last])
        visible = self._find_visible
        count = 0
        for changes, remove in ((visible - wanted, True), (wanted - visible, False)):
            for span in changes:
                self._tag_find(span, self._reader_find_tag, remove=remove)
                (visible.discard if remove else visible.add)(span)
                count += 1
                if count >= 250 or monotonic() >= deadline:
                    self._queue_find_paint()
                    return False
        return False
