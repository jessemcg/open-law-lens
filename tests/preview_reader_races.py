"""Synthetic native race assertions. Run via the isolated preview environment."""
import socket
import sys
import threading
from time import monotonic
from unittest.mock import patch

from preview_reader_history import CLUSTER, RULE, STATUTE, Preview, Gio, blocked, ui
from open_law_lens.reader_jobs import Annotation, Extraction
from open_law_lens.reader_find import literal_match_ranges


def exercise(w):
    w.set_default_size(1160, 780)
    w.present()
    yield 150
    w._start_browser_recovery = w._on_agent_launch = blocked
    w._reader_processes.enabled = False
    w.client.fetch_cluster_slip_opinion = lambda *a, **kw: None
    w.client.fetch_cluster_opinions = lambda cluster, **kw: [dict(id=cluster['id'], plain_text=cluster['body'])]
    entry = w._reader_find_entry
    gates = {}
    original = w._reader_processes.run

    def controlled(job, current):
        gate = gates.pop(type(job), None)
        if gate:
            entered, release = gate
            entered.set()
            assert release.wait(8)
        return original(job, current)

    w._reader_processes.run = controlled

    def hold(kind):
        gates[kind] = threading.Event(), threading.Event()
        return gates[kind]

    def until(predicate):
        deadline = monotonic() + 5
        while not predicate():
            assert monotonic() < deadline, predicate
            yield 4

    def load(number, body, continuation=False):
        cluster = dict(CLUSTER, id=number, body=body)
        begin = ui.reader_continuation(ui.OpenLawLensWindow._begin_case_load) if continuation else None
        generation = begin(w, cluster) if begin else w._begin_case_load(cluster)
        w._update_thread(target=w._case_worker, args=(cluster, generation, -1), daemon=True).start()

    def find(query):
        w._open_reader_find()
        entry.set_text(query)
        assert entry.get_editable() and w.get_focus().is_ancestor(entry)

    w._open_cached_statute(STATUTE)
    old = w._reader_text
    w.show_open_authority_pending()
    find('Loading')
    yield 30
    assert not w._reader_find_matches and old
    w._apply_error('Loading failed')
    find('failed')
    yield 25
    assert not w._reader_find_matches
    for target in (41, 43):
        entered, release = hold(Extraction)
        load(41, 'Stale first version.')
        yield from until(entered.is_set)
        find('Stale')
        load(42, 'Middle version.')
        assert not entry.get_text()
        load(target, 'Current version.')
        find('Current')
        release.set()
        yield from until(lambda: w._current_case_reader() and w._reader_find_matches)
        assert w._reader_text == 'Current version.' and w._reader_find_matches == [(0, 7)]
        assert w._history.current.key == ('case', str(target))
    print('PASS A-B-A and A-B-C', flush=True)
    entered, release = hold(Annotation)
    body = ('Evidence here, evidence there. ' * 7 + '\n\n') * 500
    load(44, body)
    find('wrong')
    entry.set_text('e')
    yield from until(lambda: entered.is_set() and w._reader_find_matches)
    assert w._reader_authority_view is None and not w._reader_busy_box.get_visible()
    assert w.app_update_blocked()
    assert entry.get_text() == 'e' and len(w._reader_find_matches) > 15000
    assert w.reader_buffer.get_char_count() == len(w._reader_text)
    yield 100
    assert 0 < len(w._find_visible) < len(w._reader_find_matches) // 2
    visible = w._find_visible.copy()
    adjustment = w.reader_view.get_vadjustment()
    adjustment.set_value(adjustment.get_upper() / 2)
    yield from until(lambda: w._find_visible and not visible.intersection(w._find_visible))
    assert w.reader_buffer.get_iter_at_offset(w._find_current[0]).has_tag(w._reader_find_current_tag)
    with patch('open_law_lens.reader_find.literal_match_ranges', wraps=literal_match_ranges) as matches:
        entry.set_text('he')
        entry.set_text('here')
        yield from until(lambda: len(w._reader_find_matches) == 7000)
        with patch.object(w, '_tag_find', wraps=w._tag_find) as tags:
            w._move_reader_find_match(1)
            assert tags.call_count == 2 and w._reader_find_index == 1
        matches.assert_called_once()
    with patch.object(w, '_schedule_reader_position_restore', side_effect=AssertionError('late restore')):
        release.set()
        yield from until(w._current_case_reader)
    assert entry.get_text() == 'here' and w._reader_find_index == 1
    assert w.get_focus().is_ancestor(entry)
    request = w._reader_request
    load(44, 'New edition here.', continuation=True)
    assert request is w._reader_request and not w._reader_find_matches
    yield from until(lambda: w._current_case_reader() and w._reader_find_matches)
    assert w._reader_find_matches == [(12, 16)]
    print('PASS delayed annotations, Find, differential tags and edition replacement', flush=True)
    entered, release = hold(Extraction)
    load(45, 'Escaped version.')
    find('Escaped')
    yield from until(entered.is_set)
    w._on_reader_find_entry_key_pressed(None, ui.Gdk.KEY_Escape, 0, 0)
    release.set()
    yield from until(w._current_case_reader)
    assert not w._reader_find_bar.get_visible() and not w._reader_find_matches
    w._open_reader_find()
    yield from until(lambda: w._reader_find_matches)
    assert entry.get_text() == 'Escaped'
    with patch.object(w, '_show_toast') as toast:
        def fail(job, current):
            if isinstance(job, Annotation):
                raise TimeoutError
            return original(job, current)
        with patch.object(w._reader_processes, 'run', side_effect=fail):
            load(46, 'Valid text. Gov. Code, § 815.6.')
            find('Valid')
            yield from until(lambda: w._current_case_reader() and w._reader_find_matches)
        toast.assert_called_with('Some reader formatting is unavailable.')
        assert not w._reader_statute_link_lookup and w._reader_authority_view
    for lookup, start, data in [('lookup_statute', w._start_statute_lookup, STATUTE),
                                ('lookup_rule', w._start_rule_lookup, RULE)]:
        event = threading.Event()
        with patch.object(w.client, lookup, side_effect=lambda *a, **kw: event.wait(2) and data) as fetch:
            start(data['citation'])
            find('court')
            yield 20
            assert not w._reader_find_matches
            event.set()
            yield from until(lambda: w._reader_find_matches)
            fetch.assert_called_once()
            assert w._reader_find_matches == literal_match_ranges(w._reader_text, 'court')
        with patch.object(w.client, lookup, side_effect=ValueError('Synthetic failure')):
            start(data['citation'])
            find('failure')
            yield from until(lambda: not w._reader_busy_box.get_visible())
            assert not w._reader_find_matches
    print('PASS Escape/reopen, annotation failure, delayed enactments and errors', flush=True)
    for invalidate in (lambda: w._on_clear_cache(None, None), w.reload_settings):
        entered, release = hold(Annotation)
        load(47, 'Abandoned opinion.')
        find('Abandoned')
        yield from until(lambda: entered.is_set() and w._reader_find_matches)
        invalidate()
        release.set()
        yield from until(lambda: not w._update_workers)
        assert not w._reader_find_matches and not w._reader_text and not w._case_render
        assert not w._reader_busy_box.get_visible() and not w._reader_authority_view
    with patch.object(ui, 'close_settings_before_parent', return_value=True):
        assert w._on_window_close_request(w) and not w._reader_processes.extraction.closed
    assert not w.app_update_blocked(), w.app_update_blocked()
    print('PASS clear, reload and close veto', flush=True)
    w.client.fetch_cluster_slip_opinion = lambda *a, **kw: None
    w.client.fetch_cluster_opinions = lambda *a, **kw: [dict(id=48, plain_text='Pending close.')]
    entered, release = hold(Annotation)
    load(48, 'Pending close.')
    find('Pending')
    yield from until(entered.is_set)
    w.close()
    release.set()
    assert w._reader_processes.extraction.closed and not w._case_render
    assert not (w._find_idle or w._paint_idle)


def activate(app):
    w = Preview(app)
    w.set_title('Lens Races — isolated synthetic preview')
    steps = exercise(w)

    def advance():
        if delay := next(steps, None):
            ui.GLib.timeout_add(delay, advance)
        return False
    ui.GLib.idle_add(advance)


if __name__ == '__main__':
    app = ui.Adw.Application(application_id='com.mcglaw.OpenLawLens.RacePreview', flags=Gio.ApplicationFlags.NON_UNIQUE)
    failed = False

    def failure(*exc):
        global failed
        failed = True
        sys.__excepthook__(*exc)
        app.quit()

    sys.excepthook = failure
    app.connect('activate', activate)
    with patch.object(socket.socket, 'connect', blocked), patch.object(socket, 'create_connection', blocked):
        app.run([])
    sys.exit(int(failed))
