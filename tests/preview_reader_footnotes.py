"""Offline synthetic reader. Click [3], drag across note text, copy, then click [3] back."""
import socket
import sys
from unittest.mock import patch

from preview_reader_masthead import Preview, blocked, ui, Gio
from open_law_lens.library import opinion_display_text


class FootnotePreview(Preview):
    def _on_reader_citation_pressed(self, gesture, n, x, y):
        super()._on_reader_citation_pressed(gesture, n, x, y)
        print('PRESS', x, y, self._reader_link_press, flush=True)

    def _on_reader_citation_click(self, gesture, n, x, y):
        print('RELEASE', x, y, self._reader_link_press, flush=True)
        super()._on_reader_citation_click(gesture, n, x, y)

    def _set_formatted_clipboard(self, citation, *_args):
        print('COPY', citation, flush=True)
        return True

    def _open_cited_case_link(self, link):
        print('AUTHORITY', link.lookup_text, flush=True)

    def _highlight_linked_reader_range(self, start, end, **kwargs):
        serial = getattr(self, '_reader_navigation', 0)
        super()._highlight_linked_reader_range(start, end, **kwargs)
        self._restore_reader_position(self._reader_position_key, self._case_load_generation, 0, serial)

        def check():
            buf, view = self.reader_buffer, self.reader_view
            position = buf.get_iter_at_offset(start)
            delta = view.get_iter_location(position).y - view.get_visible_rect().y
            assert 0 <= delta < view.get_visible_rect().height
            assert not buf.get_selection_bounds() and buf.get_char_count() == len(self._reader_text)
            assert position.has_tag(self._reader_highlight_tag)
            assert not buf.get_iter_at_offset(end).has_tag(self._reader_highlight_tag)
            print('JUMP', start, end, self._reader_text[start:end], delta, flush=True)
            return False
        ui.GLib.timeout_add(550, check)


def activate(app):
    window = FootnotePreview(app)
    window.set_title('Lens Footnote Preview')
    window.set_default_size(1150, 780)
    window.present()
    source = ('<p>*617 Body reference.<footnotemark>3</footnotemark> Opening paragraph.</p>'
              + '<p>More synthetic text.</p>' * 35 + '<p>*618 End of body.</p>'
              '<footnote label="3"><p>First note paragraph.</p><p>*618 Continuation text.</p>'
              '<p>See Other v. Case (2020) 2 Cal.5th 10.</p></footnote>')

    def show(number):
        cluster = {'id': number, 'case_name_short': 'In re Example', 'date_filed': '2021-01-01',
                   'citations': [{'volume': 11, 'reporter': 'Cal.5th', 'page': 614}]}
        generation = window._begin_case_load(cluster)
        payload = ui.build_case_reader_payload(cluster, [opinion_display_text({'html': source})],
                                               generation=generation, cache_generation=-1)
        window._start_reader_payload_render(payload)
        return payload

    def exercise():
        for number in (41, 42, 43):
            payload = show(number)
        assert window._current_case_reader() is None
        yield 650
        assert window._current_case_reader() is payload
        window._open_reader_find()
        window._reader_find_entry.set_text('Opening')
        yield 250
        assert len(window._reader_find_matches) == 1
        window._close_reader_find(clear_entry=True)
        buf = window.reader_buffer
        start = payload.text.index('Opening')
        buf.select_range(buf.get_iter_at_offset(start), buf.get_iter_at_offset(start + 7))
        window._on_toggle_reader_highlight_clicked(None)
        show(43)
        yield 550
        assert buf.get_iter_at_offset(start).has_tag(window._reader_saved_highlight_tag)
        assert buf.get_char_count() == len(payload.text)
        assert len(buf.get_text(*buf.get_bounds(), False)) == len(payload.text) - 3
        print('READY: replacement, Find, saved highlight and hidden stars passed', flush=True)
        window.reader_view.grab_focus()

    steps = exercise()

    def advance():
        if delay := next(steps, None):
            ui.GLib.timeout_add(delay, advance)
        return False
    ui.GLib.idle_add(advance)


if __name__ == '__main__':
    app = ui.Adw.Application(application_id='com.mcglaw.OpenLawLens.NotePreview', flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.connect('activate', activate)
    with patch.object(socket.socket, 'connect', blocked), patch.object(socket, 'create_connection', blocked):
        sys.exit(app.run([]))
