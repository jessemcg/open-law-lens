"""The white reader's transient navigation control."""
from __future__ import annotations

from bisect import bisect_right
from typing import TYPE_CHECKING

from gi.repository import GLib, Gtk, Pango

from .opinion_formatting import DisplayStyleSpan
from .reader_outline import OutlineEntry, OutlineSource, build_reader_outline

if TYPE_CHECKING:
    from .app import OpenLawLensWindow


# Shared with the inline reporter page-marker tag in the white reader.
READER_NEUTRAL_HIGHLIGHT_BG = "#EEEEEE"

OUTLINE_CSS = """
menubutton.reader-outline > button {
  color: #4a4a4a; background: transparent; box-shadow: none; border: none;
  padding: 1px 2px; min-height: 0; font-size: 0.92em;
}
menubutton.reader-outline image { -gtk-icon-size: 0.9em; }
menubutton.reader-outline > button:hover, menubutton.reader-outline > button:checked,
popover.reader-outline list row:hover, popover.reader-outline list row:selected {
  background: """ + READER_NEUTRAL_HIGHLIGHT_BG + """;
}
popover.reader-outline > contents {
  background: white; border: 1px solid #c7cdd2; padding: 4px;
}
popover.reader-outline list, popover.reader-outline row {
  background: white; color: #20272f;
}
popover.reader-outline row { padding: 5px 8px; border-radius: 4px; }
popover.reader-outline row label { color: #20272f; }
popover.reader-outline row label.main { font-weight: 600; }
popover.reader-outline row:focus-visible, menubutton.reader-outline > button:focus-visible {
  outline: 2px solid #235b91; outline-offset: -2px;
}
"""


def navigate(owner: OpenLawLensWindow) -> int:
    owner._reader_navigation = getattr(owner, '_reader_navigation', 0) + 1
    return owner._reader_navigation


class ReaderOutline:
    def __init__(self, owner: OpenLawLensWindow, reader_scroller: Gtk.ScrolledWindow):
        self.owner = owner
        self.source: OutlineSource | None = None
        self.identity = object()
        self.generation = -1
        self.entries: tuple[OutlineEntry, ...] = ()
        self.listing: Gtk.ListBox | None = None
        self.suspended = False
        self.button = Gtk.MenuButton(halign=Gtk.Align.START, visible=False)
        content = Gtk.Box(spacing=3)
        content.append(Gtk.Label(label='Outline'))
        content.append(Gtk.Image.new_from_icon_name('pan-down-symbolic'))
        self.button.set_child(content)
        self.button.update_property([Gtk.AccessibleProperty.LABEL], ['Outline'])
        self.button.add_css_class('reader-outline')
        self.button.add_css_class('flat')
        self.popover = Gtk.Popover(has_arrow=False, halign=Gtk.Align.START)
        self.popover.add_css_class('reader-outline')
        # Request the list's natural height; GTK constrains the popover to the
        # available screen space, and the scroller takes over only on overflow.
        self.scroller = Gtk.ScrolledWindow(propagate_natural_height=True)
        self.scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.popover.set_child(self.scroller)
        self.button.set_popover(self.popover)
        self.popover.connect('show', self._opened)
        owner.reader_header_leading_spacer.append(self.button)
        # Observe real input, not value-changed: text validation also changes the adjustment.
        for events, signal in (
            (Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.BOTH_AXES), 'scroll'),
            (Gtk.GestureClick(button=0), 'pressed'),
            (Gtk.EventControllerKey(), 'key-pressed'),
        ):
            events.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            events.connect(signal, self._manual_navigation)
            reader_scroller.add_controller(events)

    def _manual_navigation(self, *_args) -> bool:
        navigate(self.owner)
        return False

    def clear(self) -> None:
        self.identity = object()
        navigate(self.owner)
        self.source = None
        self.entries = ()
        self.suspended = False
        self.popover.popdown()
        self.button.set_visible(False)
        self.scroller.set_child(None)
        self.listing = None

    def busy(self, busy: bool) -> None:
        if busy:
            self.suspended = True
            navigate(self.owner)
            self.popover.popdown()
            self.button.set_sensitive(False)
        elif self.suspended:
            self.suspended = False
            self.button.set_sensitive(True)
            self.rebind()

    def rebind(self) -> None:
        if self.source is not None and not self.suspended:
            if self.source.text is self.owner._reader_text:
                self.publish(self.source)
            else:
                self.clear()

    def publish(self, source: OutlineSource) -> None:
        self.clear()
        self.source = source
        self.button.set_sensitive(True)
        self.generation = self.owner._case_load_generation
        token = self.identity
        self.owner._start_background_worker(
            lambda: build_reader_outline(source),
            on_success=lambda rows: self._populate(token, rows),
            on_error=lambda _error: False,  # Optional navigation must not replace the reader.
        )

    def _current(self, token: object) -> bool:
        return (token is self.identity and not self.suspended
                and self.generation == self.owner._case_load_generation)

    def _populate(self, token: object, entries: tuple[OutlineEntry, ...]) -> bool:
        if not self._current(token) or not entries:
            return False
        source = self.source
        if source is None or source.text is not self.owner._reader_text:
            return False
        listing = Gtk.ListBox(activate_on_single_click=True)
        listing.connect('row-activated', self._activate, token)

        start = 0

        def batch() -> bool:
            nonlocal start
            if (not self._current(token) or self.source is not source
                    or source.text is not self.owner._reader_text):
                return False
            for entry in entries[start:start + 32]:
                end = entry.emphasis_end
                if (source.kind in ('statute', 'rule') and entry.kind == 'subdivision'
                        and end is not None and 0 <= entry.offset < end <= len(source.text)
                        and self.owner.reader_buffer.get_char_count() == len(source.text)):
                    self.owner._apply_reader_style_span(
                        DisplayStyleSpan('subdivision', entry.offset, end), len(source.text))
                label = Gtk.Label(label=entry.label, xalign=0, wrap=True, lines=2,
                                  wrap_mode=Pango.WrapMode.WORD_CHAR, ellipsize=Pango.EllipsizeMode.END)
                label.set_margin_start(min(entry.depth, 4) * 14)
                if not entry.depth:
                    label.add_css_class('main')
                row = Gtk.ListBoxRow(child=label, tooltip_text=entry.label)
                row.update_property([Gtk.AccessibleProperty.LABEL], [entry.label])
                listing.append(row)
            start += 32
            if start < len(entries):
                return True
            self.entries = entries
            self.listing = listing
            self.scroller.set_child(listing)
            self.button.set_visible(True)
            return False

        GLib.idle_add(batch)
        return False

    def _opened(self, popover: Gtk.Popover) -> None:
        if not self.listing or not self.entries:
            return
        navigate(self.owner)  # Hold the reading line still while browsing the list.
        header = self.owner.reader_header_box
        _, bounds = self.button.compute_bounds(header)
        _, whole = header.compute_bounds(header)
        popover.set_offset(0, round(whole.get_y() + whole.get_height() - bounds.get_y() - bounds.get_height()))
        self.scroller.set_size_request(min(320, max(1, header.get_width() - 16)), -1)
        # Cap the initial surface request before Wayland negotiates the actual
        # popup allocation. Never request a many-thousand-pixel native surface.
        surface = header.get_native().get_surface()
        monitor = header.get_display().get_monitor_at_surface(surface)
        if monitor is not None:
            height = monitor.get_geometry().height
            if self.owner.is_maximized() or self.owner.is_fullscreen():
                ok, masthead = header.compute_bounds(self.owner)
                if ok:
                    height -= round(masthead.get_y() + masthead.get_height())
            self.scroller.set_max_content_height(max(1, height - 12))
        view = self.owner.reader_view
        rect = view.get_visible_rect()
        _, line = view.get_iter_at_location(rect.x + view.get_left_margin(), rect.y + 8)
        index = bisect_right(self.entries, line.get_offset(), key=lambda e: e.offset) - 1
        row = self.listing.get_row_at_index(max(0, index))
        self.listing.select_row(row)
        token = self.identity

        def focus() -> bool:
            if self._current(token) and popover.get_visible():
                row.grab_focus()
                _, bounds = row.compute_bounds(self.listing)
                self.scroller.get_vadjustment().clamp_page(bounds.get_y(), bounds.get_y() + bounds.get_height())
            return False

        GLib.idle_add(focus)

    def _activate(self, listing: Gtk.ListBox, row: Gtk.ListBoxRow, token: object) -> None:
        if not self._current(token) or listing is not self.listing:
            return
        offset = self.entries[row.get_index()].offset
        self.popover.popdown()
        self.owner.reader_view.grab_focus()
        GLib.idle_add(self._align, token, navigate(self.owner), offset, 0)

    def _align(self, token: object, serial: int, offset: int, attempt: int) -> bool:
        if not self._current(token) or serial != self.owner._reader_navigation:
            return False
        view = self.owner.reader_view
        target = view.get_iter_location(self.owner.reader_buffer.get_iter_at_offset(offset))
        visible = view.get_visible_rect()
        adj = view.get_vadjustment()
        current = adj.get_value()
        desired = current + target.y - visible.y - 8
        clamped = max(adj.get_lower(), min(desired, adj.get_upper() - adj.get_page_size()))
        if abs(current - clamped) > 2:
            adj.set_value(clamped)
            if attempt < 4:
                GLib.timeout_add(50, self._align, token, serial, offset, attempt + 1)
        return False
