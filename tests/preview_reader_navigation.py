"""Local-only GTK outline exercise. Use --auto for assertions or omit for interactive use."""
import socket
import sys
from unittest.mock import patch

from preview_reader_masthead import Preview, blocked, set_preview_appearance, ui, Gio
from open_law_lens.prior_briefs import PriorBrief, PriorBriefHeading

FILL = 'A synthetic paragraph for the reader. ' * 3 + '\n\n'
TABLES = ('Name | Value\n--- | ---\nOne | First\n\n'
          '┌──────┬───────┐\n│ Name │ Value │\n├──────┼───────┤\n│ Two  │ Next  │\n└──────┴───────┘\n\n')
ANSWER = ('# Navigation sample\n\n' + FILL * 2 + '## Already visible\n' + FILL * 18
          + TABLES + '## After both tables\n' + FILL * 10 + '### Wrapped ' + 'heading ' * 24 + '\n'
          + ''.join(FILL * 3 + f'## Section {i}\n' for i in range(16)) + '## End\n')


def exercise(window):
    outline = window._reader_outline
    view, buf = window.reader_view, window.reader_buffer
    adj = view.get_vadjustment()

    def show():
        window._set_reader_header('Navigation sample', subtitle='Isolated synthetic reader')
        window._set_reader_text(ANSWER, kind='answer', apply_markdown=True)

    def check(index):
        entry = outline.entries[index]
        pos = buf.get_iter_at_offset(entry.offset)
        delta = view.get_iter_location(pos).y - view.get_visible_rect().y
        limit = adj.get_upper() - adj.get_page_size()
        print(entry.label[:22], delta, adj.get_value(), limit, flush=True)
        if adj.get_value() + delta - 8 >= limit:
            assert abs(adj.get_value() - adj.get_upper() + adj.get_page_size()) <= 2
        else:
            assert abs(delta - 8) <= 2, (delta, entry)

    # Bound the viewport even on a tall maximized desktop; use the real reader,
    # not a fake adjustment or text view.
    overlay = window.reader_header_box.get_parent().get_parent()
    overlay.set_valign(ui.Gtk.Align.START)
    overlay.set_size_request(-1, 600)
    show()
    yield 450
    assert len(outline.entries) == 20, outline.entries
    assert buf.get_char_count() == len(window._reader_text)
    assert len(buf.get_text(*buf.get_bounds(), True)) == buf.get_char_count() - 2
    if '--auto' not in sys.argv:
        return
    view.grab_focus()
    buf.select_range(buf.get_iter_at_offset(2), buf.get_iter_at_offset(6))
    first_y = view.get_iter_location(buf.get_iter_at_offset(outline.entries[0].offset)).y
    assert 40 < first_y < view.get_visible_rect().height, first_y
    for index in (0, 1, 2, 15, -1):
        old = adj.get_value()
        outline.button.popup()
        yield 220
        assert abs(old - adj.get_value()) < 1
        assert [i.get_offset() for i in buf.get_selection_bounds()] == [2, 6], 'opening cleared selection'
        expected = max((i for i, e in enumerate(outline.entries)
                        if view.get_iter_location(buf.get_iter_at_offset(e.offset)).y <= old + 8), default=0)
        assert outline.listing.get_selected_row().get_index() == expected
        menu_adj = outline.scroller.get_vadjustment()
        assert outline.scroller.get_height() > 290
        assert menu_adj.get_page_size() == menu_adj.get_upper(), 'fitting outline should not scroll'
        assert outline.scroller.get_width() == 320, outline.scroller.get_width()
        row = outline.listing.get_row_at_index(index % len(outline.entries))
        assert 0 < row.get_child().get_layout().get_line_count() <= 2
        outline.listing.emit('row-activated', row)
        yield 350
        check(index)
        assert not outline.popover.get_visible() and view.has_focus()
        assert [i.get_offset() for i in buf.get_selection_bounds()] == [2, 6], 'jump cleared selection'
    outline.button.popup()
    yield 300
    assert outline.scroller.get_vadjustment().get_value() == 0
    outline.listing.emit('row-activated', outline.listing.get_row_at_index(1))
    for _ in range(3):
        show()
    window._set_reader_header('No destinations')
    window._set_reader_text('Short.', kind='answer')
    yield 300
    assert not outline.button.get_visible() and not outline.popover.get_visible()
    cluster = {'id': 42, 'case_name': 'In re Example', 'source_provider': 'courtlistener'}
    generation = window._begin_case_load(cluster)
    body = FILL * 15 + 'Discussion\n' + FILL * 15
    display = ui.DisplayText(body, 'plain_text', [], [ui.DisplayStyleSpan('heading', len(FILL) * 15, len(FILL) * 15 + 10)])
    payload = ui.build_case_reader_payload(cluster, [display], generation=generation)
    window._start_reader_payload_render(payload)
    yield 400
    assert outline.entries[0].label == 'Discussion'
    window._case_search_origin = cluster
    text = '''😀 "'α'"\n''' + FILL * 15 + 'Argument\n' + FILL * 15
    start = text.index('Argument')
    brief = PriorBrief('a' * 64, 'sample', '', 'Sample brief', '', '', '', '', text, '', 0, 0, '',
                       (PriorBriefHeading(4, start, start + 8),))
    window._brief_search_groups = [ui.PriorBriefPhraseGroup(brief, ((10, 15),))]
    window._brief_search_total_matches = 1
    window._brief_search_brief_index = window._brief_search_match_index = 0
    window._show_current_brief_search_hit()
    yield 400
    assert window._reader_position_key is None
    assert (outline.entries[0].label, outline.entries[0].depth, outline.entries[0].offset) == ('Argument', 3, start - 2)
    outline.button.popup()
    yield 180
    assert outline.scroller.get_height() == outline.listing.get_height()
    assert outline.scroller.get_height() < 100, 'one-row outline should shrink to fit'
    outline.listing.emit('row-activated', outline.listing.get_row_at_index(0))
    yield 300
    check(0)
    window._back_from_case_briefs(None)
    yield 400
    assert outline.entries[0].label == 'Discussion'
    window._set_reader_header('Long synthetic outline')
    window._set_reader_text('Intro\n' + ''.join(f'## Heading {i}\n' for i in range(400)),
                            kind='answer', apply_markdown=True)
    yield 450
    assert len(outline.entries) == 400
    outline.button.popup()
    yield 300
    menu_adj = outline.scroller.get_vadjustment()
    assert 290 < menu_adj.get_page_size() < menu_adj.get_upper(), 'oversized outline should scroll'
    menu_adj.set_value(menu_adj.get_upper() - menu_adj.get_page_size())
    assert menu_adj.get_value() > 0
    print('PASS reader navigation', flush=True)
    window.get_application().quit()


def activate(app):
    window = Preview(app)
    set_preview_appearance(window)
    window.set_title('Lens Outline — isolated navigation')
    window.set_default_size(1150, 780)
    window.present()
    steps = exercise(window)

    def advance():
        delay = next(steps, None)
        if delay:
            ui.GLib.timeout_add(delay, advance)
        return False

    ui.GLib.idle_add(advance)


if __name__ == '__main__':
    app = ui.Adw.Application(application_id='com.mcglaw.OpenLawLens.OutlinePreview', flags=Gio.ApplicationFlags.NON_UNIQUE)
    failed = False

    def failure(kind, value, traceback):
        global failed
        failed = True
        sys.__excepthook__(kind, value, traceback)
        app.quit()

    sys.excepthook = failure
    app.connect('activate', activate)
    with patch.object(socket.socket, 'connect', blocked), patch.object(socket, 'create_connection', blocked):
        app.run([])
    sys.exit(int(failed))
