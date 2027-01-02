"""Native synthetic reader benchmark. Copy to pre-change tree for --baseline.

--runs counts warm samples per fixture, in addition to the first sample.
No network, user cache, session launch or content-bearing output.
"""
import argparse
import json
from pathlib import Path
import socket
import sys
from time import monotonic, sleep
from unittest.mock import patch

from preview_reader_history import CLUSTER, RULE, STATUTE, Preview, Gio, blocked, set_preview_appearance, ui

parser = argparse.ArgumentParser()
parser.add_argument('--runs', type=int, default=20)
parser.add_argument('--fixtures', default='long,short,medium,dense,placeholder,multi,statute,rule,delay,replay,switch')
parser.add_argument('--threads', action='store_true')
parser.add_argument('--baseline', action='store_true')
parser.add_argument('--manual', action='store_true')
parser.add_argument('--no-paint', action='store_true', help='Measure tag readiness only when frames are suspended')
args = parser.parse_args()
clock = monotonic


def exercise(w):
    w.set_default_size(1160, 780)
    w.present()
    w._start_browser_recovery = w._on_agent_launch = blocked
    w.client.fetch_cluster_slip_opinion = lambda *a, **kw: None
    if args.threads:
        w._reader_processes.enabled = False
    library = w.client.library
    library.upsert_cluster(CLUSTER)
    fixtures = {}
    sentence = 'The court considered the evidence and the record before it. '
    slip = 'In re L.G. (Mar. 6, 2026, A173218) ___ Cal.App.5th ___.'
    body = ((sentence * 5 + '\n\n') * 400)[:116618]
    # Match the planning fixture's rendered size and dense Find count without
    # depending on its unavailable source paragraphs. Select with --fixtures reference.
    lines = ['The court read the next claim.'] * 2360 + ['The court also read the text.'] * 1436
    reference = '\n\n'.join(' '.join(lines[i:i + 10]) for i in range(0, len(lines), 10))
    assert len(reference) == 116618 and reference.count('e') == 15184
    for name, parts in dict(long=[body], short=[body[:3000]], medium=[body[:30000]],
                            dense=[('See In re Example (2020) 2 Cal.5th 3. ' + sentence + '\n\n') * 1100],
                            placeholder=[body + slip], multi=[body[:58000], body[58000:]],
                            reference=[reference]).items():
        fixtures[name] = []
        for i, part in enumerate(parts):
            opinion = dict(id=100 + len(fixtures) * 2 + i, type='020lead' if not i else '040dissent',
                           html='<p>' + part.replace('\n\n', '</p><p>') + '</p>')
            library.upsert_opinion(opinion, cluster=CLUSTER)
            fixtures[name].append(opinion)
    yield 350
    sample = {}
    cache = None
    if 'replay' in args.fixtures.split(',') and 'long' not in args.fixtures.split(','):
        long_id = str(fixtures['long'][0]['id'])
        cache = ui.build_case_reader_payload(CLUSTER, [library.read_opinion_display(long_id)], cache_generation=-1)

    def mark(name):
        sample.setdefault(name, round((clock() - start) * 1000, 2))

    def wrap(obj, method, name, after=False):
        if not hasattr(obj, method):
            return
        original = getattr(obj, method)

        def measured(*a, **kw):
            if not after:
                mark(name)
            result = original(*a, **kw)
            if after:
                mark(name)
            sample[name + '_jobs'] = sample.get(name + '_jobs', 0) + 1
            return result
        setattr(obj, method, measured)

    if args.baseline:
        insert = w._insert_reader_payload_text_chunk

        def inserted(payload, offset):
            result = insert(payload, offset)
            if w._reader_text is payload.text:
                mark('ready')
            return result
        w._insert_reader_payload_text_chunk = inserted
        wrap(w, '_set_reader_text', 'ready', True)
    elif not args.threads:
        lanes = (w._reader_processes.extraction, w._reader_processes.annotations)
        # Instrument only this preview's private channels. Time send (including
        # serialization) and receive after readability, not child computation.
        for lane, label in zip(lanes, ('extract', 'annotate')):
            def launch(lane=lane, label=label, original=lane._launch):
                before = clock()
                original()
                channel = lane.channel
                send, receive = channel.send, channel.recv

                def timed_send(data):
                    tick = clock()
                    send(data)
                    sample[label + '_send'] = round(1000 * (clock() - tick), 3)

                def timed_receive():
                    channel.poll(None)
                    tick = clock()
                    value = receive()
                    if value == 'ready':
                        sample[label + '_startup'] = round(1000 * (clock() - before), 2)
                    else:
                        sample[label + '_recv'] = round(1000 * (clock() - tick), 3)
                    return value
                channel.send, channel.recv = timed_send, timed_receive
            lane._launch = launch
    wrap(library, 'read_opinion_display', 'extract', True)
    wrap(w, '_start_reader_payload_render', 'core')
    wrap(w, '_reader_text_ready', 'ready')
    wrap(w, '_annotations_received', 'annotations')
    wrap(w, '_finish_reader_payload_render', 'finish', True)
    shared = w._apply_shared_reader_link_chunk

    def applied(*a):
        mark('annotations')
        result = shared(*a)
        # The enactment fixtures have no italic spans and at most a single link.
        mark('finish')
        return result
    w._apply_shared_reader_link_chunk = applied
    last = start = clock()

    def beat():
        nonlocal last
        now = clock()
        sample['gap'] = max(sample.get('gap', 0), round(1000 * (now - last), 2))
        last = now
        return True

    def paint(*unused):
        if w.reader_buffer.get_char_count() and (w._reader_text or 'core' in sample):
            mark('paint')
        if w._reader_find_matches and w._reader_find_bar.get_visible():
            a, _ = w._reader_find_matches[w._reader_find_index]
            if w.reader_buffer.get_iter_at_offset(a).has_tag(w._reader_find_current_tag):
                mark('match')

    if not args.no_paint:
        w.get_frame_clock().connect('after-paint', paint)
    ui.GLib.timeout_add(5, beat)
    for name in args.fixtures.split(','):
        for run in range(args.runs + 1):
            def load(key):
                g = w._begin_case_load(CLUSTER)
                w.client.fetch_cluster_opinions = lambda *a, **kw: fixtures.get(key, fixtures['long'])
                w._update_thread(target=w._case_worker, args=(CLUSTER, g, -1), daemon=True).start()

            if name == 'switch':
                load('placeholder')
                while w._reader_text == '':
                    yield 2
                yield 20
            sample = dict(fixture=name, run=run, mode='baseline' if args.baseline else
                          'threads' if args.threads else 'workers', frames=not args.no_paint)
            start = last = clock()
            if name == 'replay':
                w._start_reader_payload_render(ui.replace(cache, generation=w._begin_case_load(CLUSTER)))
            elif name in ('statute', 'rule'):
                fn = w._open_cached_statute if name == 'statute' else w._open_cached_rule
                fn(dict(STATUTE if name == 'statute' else RULE, text=body[:58256]))
                mark('ready')
            elif name == 'delay':
                w.client.lookup_rule = lambda *a, **kw: (sleep(.06) or RULE)
                w._start_rule_lookup(RULE['citation'])
            else:
                load(name)
            yield 10
            mark('key')
            w._on_reader_find_key_pressed(None, ui.Gdk.KEY_f, 0, ui.Gdk.ModifierType.CONTROL_MASK)
            assert w.get_focus().is_ancestor(w._reader_find_entry) or w.get_focus() == w._reader_find_entry
            mark('focus')
            mark('edit')
            w._reader_find_entry.set_text('e')
            mark('edited')
            while True:
                if args.no_paint and w._reader_find_matches:
                    a, _ = w._reader_find_matches[w._reader_find_index]
                    if w.reader_buffer.get_iter_at_offset(a).has_tag(w._reader_find_current_tag):
                        mark('tag')
                matched = 'tag' if args.no_paint else 'match'
                if ('finish' in sample and (args.no_paint or 'paint' in sample)
                        and (matched in sample or args.baseline)):
                    break
                assert clock() - start < 15, sample
                yield 2
            if name == 'long':
                cache = w._last_case_payload
            sample['retained'] = w._reader_find_entry.get_text() == 'e'
            sample['matches'] = len(w._reader_find_matches)
            sample['characters'] = len(w._reader_text)
            if not args.baseline:
                assert sample['retained'] and w._reader_find_matches
                assert w.get_focus().is_ancestor(w._reader_find_entry) or w.get_focus() == w._reader_find_entry
                sample['latency'] = round(sample[matched] - max(sample['ready'], sample['edit']), 2)
                before = clock()
                w._move_reader_find_match(1)
                sample['next'] = round(1000 * (clock() - before), 2)
            if not args.baseline and not args.threads:
                pids = [lane.process.pid for lane in lanes if lane.process is not None]
                sample['children'] = len(pids)
                sample['pss_kib'] = sum(int(line.split()[1]) for pid in pids
                                        for line in Path(f'/proc/{pid}/smaps_rollup').read_text().splitlines()
                                        if line.startswith('Pss:'))
            print(json.dumps(sample), flush=True)
            yield 45
    if args.manual:
        w._close_reader_find(clear_entry=True)
        w.reader_view.grab_focus()
    else:
        w.close()


def activate(app):
    icons = Path(ui.__file__).parent / 'icons'
    ui.Gtk.IconTheme.get_for_display(ui.Gdk.Display.get_default()).add_search_path(str(icons))
    w = Preview(app)
    w.set_title('Lens Performance — synthetic')
    set_preview_appearance(w)
    steps = exercise(w)

    def advance():
        if delay := next(steps, None):
            ui.GLib.timeout_add(delay, advance)
        return False
    ui.GLib.idle_add(advance)


if __name__ == '__main__':
    app = ui.Adw.Application(application_id='com.mcglaw.OpenLawLens.SpeedPreview', flags=Gio.ApplicationFlags.NON_UNIQUE)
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
