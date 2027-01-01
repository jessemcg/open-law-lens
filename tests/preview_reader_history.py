"""Isolated native reader history. --auto tests the flow; otherwise try Alt+Left/Right."""
from pathlib import Path
import socket
import sys
from unittest.mock import patch

from preview_reader_masthead import Preview, ROOT, blocked, set_preview_appearance, ui, Gio
from preview_reader_navigation import ANSWER, PriorBrief

CLUSTER = dict(id=42, case_name='In re Example', case_name_short='In re Example',
               precedential_status='Published', date_filed='2026-01-02', source_provider='courtlistener',
               citations=[dict(volume='1', reporter='Cal.5th', page='1')])
BODY = ''.join(f'Paragraph {i}. The court considered all of the evidence in the record before it.\n\n'
               for i in range(150))
STATUTE = dict(statute_id='GOV:815.6', law_code='GOV', section='815.6', code_label='Government Code',
               citation='Gov. Code, § 815.6', source_html='Not needed for display',
               text='(a) See Cal. Rules of Court, rule 8.204.\n(b) Further conditions.\n' + BODY)
RULE = dict(rule_id='CRC:8.204', rule_number='8.204', citation='Cal. Rules of Court, rule 8.204',
            text='(a) Contents\n(1) Required materials.\n(b) Other provisions.\n' + BODY)


def exercise(w):
    app = w.get_application()
    history = w._history
    back, forward, _ = list(w.reader_navigation_row)
    view, buf = w.reader_view, w.reader_buffer
    adj = view.get_vadjustment()
    cache = w.client.cache
    assert not w.reader_header_box.get_visible()
    assert not back.is_sensitive() and not forward.is_sensitive()
    cache.upsert_cluster(CLUSTER)
    cache.save_agent_answer(ANSWER, mode='general', title='Synthetic saved answer')
    answer = cache.list_agent_answer_entries()[0]
    w._load_cached_cases()
    w.client.lookup_statute = lambda *a, **kw: STATUTE
    w.client.lookup_rule = lambda *a, **kw: RULE
    w._start_browser_recovery = w._case_worker = w._on_agent_launch = w._launch_external_url = blocked
    w.set_default_size(1160, 780)
    w.present()
    yield 300

    def shortcut(key):
        name = 'reader_' + ('back' if key == 'Left' else 'forward')
        assert app.get_accels_for_action('win.' + name) == ['<Alt>' + key]
        w.lookup_action(name).activate(None)

    def check(expected, selected=True):
        assert history.current.key == expected, (history.current.key, expected)
        assert not history.displaced
        assert w._reader_authority_view.authority.text == w._reader_text
        expected_text = w._reader_text
        if expected[0] == 'agent_answer':
            # The table view replaces one synthetic delimiter per grid, preserving offsets.
            expected_text, spans, _ = w._render_markdown_text(ANSWER.strip())
            tables = tuple(ui.table_layouts(spans))
            assert len(tables) == 2
            for table in tables:
                assert buf.get_iter_at_offset(table.start).get_child_anchor()
                expected_text = expected_text[:table.start] + '\ufffc' + expected_text[table.start + 1:]
        assert expected_text == buf.get_slice(*buf.get_bounds(), True)
        row = w.case_list.get_selected_row()
        if selected:
            assert row and (row._open_law_lens_authority_type, row._open_law_lens_authority_id) == expected
        else:
            assert row is None

    def top():
        rect = view.get_visible_rect()
        pos = view.get_iter_at_position(rect.x, rect.y)[1]
        return pos.get_offset(), view.get_iter_location(pos).y - rect.y

    def verify(anchor):
        actual = top()
        assert actual[0] == anchor[0] and abs(actual[1] - anchor[1]) <= 2, (actual, anchor)
        print('PASS anchor', anchor, actual, flush=True)

    text = '[*1] Opinion\nDiscussion\nThe court applied Government Code § 815.6.\n\n' + BODY
    display = ui.DisplayText(text, 'plain_text', [ui.PageMarker('1', '[*1]', 0, 4, 'plain_text')],
                             [ui.DisplayStyleSpan('heading', 13, 23)])
    payload = ui.build_case_reader_payload(CLUSTER, [display], generation=w._begin_case_load(CLUSTER),
                                            displayed_opinion_ids=('121',), cache_generation=-1)
    cache.set_reader_highlights('case', '42', [ui.ReaderHighlight(5, 12, 'Opinion')])
    w._start_reader_payload_render(payload)
    yield 520
    assert w._reader_statute_link_lookup and w._reader_outline.entries
    adj.set_value(1237)
    yield 120
    case_anchor = top()
    if '--auto' in sys.argv:
        # Keep the first visit reachable while a deferred request owns the buffer.
        w.show_open_authority_pending()
        late = w._case_load_generation
        w._apply_error('Synthetic failed first link')
        assert w.reader_header_box.is_visible() and back.is_sensitive()
        shortcut('Left')
        w.open_authority_text('Gov. Code, § 815.6', late)
        yield 420
        verify(case_anchor)
        assert len(history.visits) == 1 and not back.is_sensitive()
    w._open_statute_link(next(iter(w._reader_statute_link_lookup.values())))
    yield 480
    check(('statute', 'GOV:815.6'))
    assert 'source_html' not in history.current.display.data
    adj.set_value(895)
    yield 120
    statute_anchor = top()
    w._open_rule_link(next(iter(w._reader_rule_link_lookup.values())))
    yield 500
    check(('rule', 'CRC:8.204'))
    assert back.is_sensitive() and not forward.is_sensitive()
    # The reader remains light even when the surrounding window is dark.
    for button, expected in ((back, ui.READER_FG), (forward, ui.READER_MASTHEAD_SOURCE_FG)):
        color = ui.Gdk.RGBA()
        assert color.parse(expected)
        actual = button.get_child().get_color()
        assert actual.equal(color), (actual.to_string(), expected)
        assert button.get_opacity() == 1
    w.client.lookup_statute = w.client.lookup_rule = blocked
    cache.upsert_cluster = cache.upsert_statute = cache.upsert_rule = blocked
    cache.upsert_prior_brief = cache.update_case_opinions = blocked
    session = w._law_session
    shortcut('Left')
    yield 400
    check(('statute', 'GOV:815.6'))
    verify(statute_anchor)
    assert w._reader_rule_link_lookup and w._reader_outline.entries
    back.emit('clicked')
    yield 400
    check(('case', '42'))
    verify(case_anchor)
    assert w._reader_authority_view.authority == payload.authority
    assert w._reader_header_citation and w._reader_page_markers == payload.page_markers
    assert w._reader_pagination_mode == payload.pagination_mode and w.reader_source_label.get_visible()
    assert buf.get_iter_at_offset(6).has_tag(w._reader_saved_highlight_tag)
    assert w._reader_statute_link_lookup and w._reader_outline.entries
    assert not back.is_sensitive() and forward.is_sensitive()
    shortcut('Right')
    yield 380
    verify(statute_anchor)
    if '--auto' not in sys.argv:
        print('READY isolated history', flush=True)
        return
    # Reverse before the case has inserted its first chunk.
    back.emit('clicked')
    forward.emit('clicked')
    yield 400
    verify(statute_anchor)
    check(('statute', 'GOV:815.6'))
    assert len(history.visits) == 3
    w.case_list.select_row(w._research_cache_authority_row('agent_answer', answer['answer_id']))
    yield 360
    assert not forward.is_sensitive() and len(history.visits) == 3
    rendered = w._reader_text
    assert w._reader_outline.entries
    brief = PriorBrief('b' * 64, 'example', '', 'Synthetic brief', '', '', '', '', BODY, '', 0, 0, '')
    w._display_prior_brief(brief, persist_position=False)
    yield 300
    adj.set_value(1371)
    yield 120
    brief_anchor = top()
    back.emit('clicked')
    yield 350
    assert w._reader_text == rendered and w._reader_outline.entries
    forward.emit('clicked')
    yield 350
    check(('prior_brief', brief.brief_id), False)
    assert w._reader_position_key is None and not w._brief_search_groups
    verify(brief_anchor)
    resolved = ui.CurrentCaseSocf('Synthetic', ROOT, ROOT / 'socf.odt')
    report = ui.CurrentCaseDocument('report', 'Report', ROOT / 'report.md', Path('report.md'))
    w._current_case_name = resolved.case_name
    w._current_case_socf_path = resolved.path
    w._refresh_current_case_context = lambda: resolved
    with patch.object(ui, 'find_current_case_documents', return_value=(report,)):
        w._sync_current_case_document_rows(resolved.case_name, ROOT)
    doc = ui.FactPatternDocument('Facts\n' + BODY, (ui.FactPatternHeading(1, 'Facts', 0, 5),))
    with patch.object(ui, 'extract_fact_pattern_document', return_value=doc):
        w._open_current_case_socf()
        yield 370
    socf = w._reader_authority_view
    report.path.write_text('## Analysis\n' + BODY)
    w._open_current_case_document(report)
    yield 370
    report.path.unlink()
    w._display_snapshot(socf)
    yield 350
    back.emit('clicked')
    yield 350
    check(('current_case_document', 'Synthetic:report.md'), False)
    assert w._current_case_document_list.get_selected_row() and w._reader_outline.entries
    back.emit('clicked')
    yield 350
    assert w._reader_authority_view == socf and w._reader_outline.entries
    assert w._current_case_context_list.get_selected_row()
    forward.emit('clicked')
    forward.emit('clicked')
    yield 350
    assert w._reader_authority_view == socf and w._reader_position_key is None
    assert not w._current_case_context_list.get_selected_row()
    assert not w._current_case_document_list.get_selected_row()
    for _ in range(3):
        back.emit('clicked')
    yield 40
    w._reader_outline._manual_navigation()
    adj.set_value(302)
    yield 400
    assert abs(adj.get_value() - 302) < 2, adj.get_value()
    # Force wrapping to change without depending on the compositor's window policy.
    anchor = top()
    forward.emit('clicked')
    yield 300
    view.set_right_margin(315)
    back.emit('clicked')
    yield 410
    line = view.get_iter_location(buf.get_iter_at_offset(anchor[0]))
    assert abs(line.y - view.get_visible_rect().y - anchor[1]) <= 2
    assert w._law_session is session
    w._prune_reader(lambda key: key[0] == 'prior_brief')
    assert not w._reader_text and back.is_sensitive()
    back.emit('clicked')
    yield 350
    check(('agent_answer', answer['answer_id']))
    # A valid saved quotation is rebuilt, not copied. A changed local edition
    # invalidates it even though the exact old rule is still in reader history.
    raw = 'The court considered “all of the evidence in the record before it”.'
    rule = ui.build_enactment_authority('rule', RULE)
    plan = ui.prepare_answer(raw, ui.AGENT_MODE_AUTHORITY, [], ui._AgentAnswerTextFormatter().format_authority,
                             ui.OpenLawLensWindow._external_url_links, rule.authority)
    assert plan.authority_qa.anchors
    saved_id = cache.save_agent_answer(raw, mode='authority', authority_qa=plan.authority_qa)
    w._open_agent_answer({'answer_id': saved_id})
    yield 350
    assert w._reader_saved_authority_links
    w._open_rule_in_reader(RULE)
    yield 320
    back.emit('clicked')
    yield 370
    assert w._reader_saved_authority_links
    with patch.object(cache, 'read_cached_rule', return_value={**RULE, 'text': 'Amended.'}):
        w._open_saved_authority_quote(next(iter(w._reader_saved_authority_links.values())))
        yield 360
        assert not w._reader_saved_authority_links and history.current.key == ('agent_answer', saved_id)
        forward.emit('clicked')
        back.emit('clicked')
        yield 360
        assert not w._reader_saved_authority_links
    print('PASS saved quotation edition checks on replay and click', flush=True)
    w._on_clear_cache(None, None)
    assert not history.visits and not w.reader_header_box.get_visible()
    print('PASS branch, rapid reversal, Markdown, brief, SOCF, report, snapshot, cancellation and reflow', flush=True)
    app.quit()


def activate(app):
    icons = Path(ui.__file__).parent / 'icons'
    ui.Gtk.IconTheme.get_for_display(ui.Gdk.Display.get_default()).add_search_path(str(icons))
    window = Preview(app)
    window.set_title('Lens History — isolated synthetic preview')
    set_preview_appearance(window)
    steps = exercise(window)

    def advance():
        if delay := next(steps, None):
            ui.GLib.timeout_add(delay, advance)
        return False

    ui.GLib.idle_add(advance)


if __name__ == '__main__':
    app = ui.Adw.Application(application_id='com.mcglaw.OpenLawLens.HistoryPreview', flags=Gio.ApplicationFlags.NON_UNIQUE)
    ui.install_reader_accelerators(app)
    failed = False

    def failure(*args):
        global failed
        failed = True
        sys.__excepthook__(*args)
        app.quit()

    sys.excepthook = failure
    app.connect('activate', activate)
    with patch.object(socket.socket, 'connect', blocked), patch.object(socket, 'create_connection', blocked):
        app.run([])
    sys.exit(int(failed))
