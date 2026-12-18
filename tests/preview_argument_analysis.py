"""Private-bus native Argument Analysis acceptance. Real GTK, wrapper and Save; fake Pi.

Use a disposable HOME/XDG and a private bus with a separate XDG_RUNTIME_DIR.
Run with dbus-run-session -- python tests/preview_argument_analysis.py
[--unambiguous] [--hold-choice] [--hold]. Use --cold-button to test a fresh
window with no preceding Agent or CLI request.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import traceback
from unittest.mock import patch

from test_argument_analysis import odt, pdf, TITLE

ANSWER = '# Synthetic Notice Issue\n*Check the waiver*\n\nRead Welf. & Inst. Code, § 300.'


def fake_pi():
    workspace = Path.cwd()
    args = sys.argv[2:]
    assert args[args.index('--tools') + 1] == 'read,bash,grep,find,ls'
    evidence = json.loads((workspace / 'argument-analysis-manifest.json').read_text())
    profile = os.environ['OPEN_LAW_LENS_AGENT_PROFILE_KEY']
    if profile == 'analyze_rb':
        assert 'Argument Analysis variant: rb' in args[-1]
        assert evidence['case_number'] == 'B123456'
        assert [s['role'] for s in evidence['filings']] == ['rb', 'aob']
        assert evidence['filings'][1]['source'] == 'AOB/B123456_AOB_Two.pdf'
        assert [f['side'] for f in evidence['filings']] in (['own', 'opposing'], ['opposing', 'own'])
        assert all(f'"side": "{f["side"]}"' in args[-1] for f in evidence['filings'])
        assert 'aob/manifest.json' in args[-1] and 'rb/manifest.json' in args[-1]
        assert 'socf' not in evidence and not (workspace / 'fact_pattern').exists()
    else:
        assert profile == 'analyze_motion'
        assert 'Argument Analysis variant: motion' in args[-1]
        assert evidence['case_number'] == 'D234567'
        assert [s['role'] for s in evidence['filings']] == ['motion']
        assert evidence['filings'][0]['side'] == 'opposing'
    log = Path(os.environ['PI_CODING_AGENT_SESSION_DIR']) / 'synthetic.jsonl'
    token = os.environ['OPEN_LAW_LENS_AGENT_FOLLOWUP_TOKEN']
    log.write_text(json.dumps({'type': 'session', 'cwd': str(workspace)}) + '\n')
    count = 0

    def write_turn(text, reason):
        nonlocal count
        count += 1
        with log.open('a') as out:
            for prefix, message in (
                ('q', {'role': 'user', 'content': text}),
                ('a', {'role': 'assistant', 'stopReason': reason,
                       'content': [{'type': 'text', 'text': ANSWER if count == 1 else ANSWER + '\n\nSynthetic follow-up.'}]}),
            ):
                out.write(json.dumps({'type': 'message', 'id': f'{prefix}{count}', 'message': message}) + '\n')

    write_turn('initial', 'stop')
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(os.environ['OPEN_LAW_LENS_AGENT_FOLLOWUP_SOCKET'])
        server.listen()
        while True:
            conn, _ = server.accept()
            with conn, conn.makefile('rb') as reader:
                request = json.loads(reader.readline())
                assert request['token'] == token
                response = {k: request[k] for k in ('v', 'type', 'id')}
                response.update(ok=True, state='ready' if request['type'] == 'status' else 'busy')
                conn.sendall(json.dumps(response).encode() + b'\n')
                if request['type'] == 'submit':
                    text = request['text']
                    write_turn(text, 'aborted' if 'interrupt' in text else 'stop')


def open_catalog(window):
    action = window._agent_mode_menu.get_popover().get_child().get_last_child()
    assert action.get_label() == 'Scrutinize Arguments'
    action.emit('clicked')


def cold_button(*, hold: bool) -> int:
    from open_law_lens import app as ui

    ui.APP_ID += '.ArgumentAnalysisColdButtonPreview'
    os.environ.pop('COURTLISTENER_TOKEN', None)
    app = ui.OpenLawLensApp()
    failures = []
    start = time.monotonic()
    clicked = False
    checked = False

    def tick():
        nonlocal clicked, checked
        try:
            window = app._main_window()
            window.set_title('Synthetic Open Law Lens — First Click')
            if not clicked:
                open_catalog(window)
                clicked = True
                assert window._agent_request_pending
            choice = window._argument_analysis_filing_choice
            if choice is None:
                assert time.monotonic() - start < 8, 'first click did not populate the filing picker'
                return True
            panel, workspace = choice
            assert window._agent_mode_menu.get_label() == 'Scrutinize Arguments'
            assert window._composer_home.get_visible() and not window._agent_ask_row.get_visible()
            row = panel.get_first_child().get_child().get_child().get_first_child()
            assert row is not None and row.get_next_sibling() is None
            assert 'C555555_AOB_Opening.pdf' in row.get_child().get_text()
            assert not row.get_active() and not window._agent_active
            proceed = panel.get_last_child().get_last_child()
            assert not proceed.get_sensitive()
            row.set_active(True)
            assert not proceed.get_sensitive()
            side = panel.get_first_child().get_next_sibling().get_last_child()
            side.set_selected(1)
            assert proceed.get_sensitive() and not window._agent_active
            model_check.assert_not_called()
            checked = True
            print('PASS fresh app launch: first click shows one filing, no model check or launch', flush=True)
            if hold:
                ui.GLib.timeout_add_seconds(30, lambda: (app.quit(), False)[1])
            else:
                menu = window._agent_mode_menu
                menu.get_popover().get_child().get_first_child().get_next_sibling().emit('clicked')
                assert menu.get_label() == 'Search Briefs' and window._agent_ask_row.get_visible()
                assert not workspace.exists() and not window._agent_request_pending
                assert not window._argument_analysis_choice_slot.get_visible()
                window._composer_home.emit('clicked')
                assert menu.get_label() == 'Law' and not window._composer_home.get_visible()
                app.quit()
        except Exception:
            traceback.print_exc()
            failures.append(True)
            app.quit()
        return False

    ui.GLib.timeout_add(150, tick)
    with patch.object(ui.task_prerequisites, 'model_check') as model_check:
        app.run([__file__])
    return 0 if checked and not failures else 1


def primary(root: Path, original: Path, other: Path, *, ambiguous: bool, hold_choice: bool, hold: bool) -> int:
    from open_law_lens import app as ui
    from open_law_lens.library import CaseLibrary
    from test_research_cache_sidebar import rows

    ui.APP_ID += '.ArgumentAnalysisPreview'
    app = ui.OpenLawLensApp()
    error = []
    window = None
    start = time.monotonic()
    successful = False
    attempts = []
    fake_db = CaseLibrary(root / 'library.sqlite3')

    def send(case: Path, kind: str = 'motion'):
        process = subprocess.Popen([sys.executable, __file__, '--send', kind, str(case)], stdout=subprocess.PIPE)
        attempts.append(process)
        return process

    def check_receipt(process, *, accepted: bool, legacy: bool = False):
        assert process.returncode == (0 if accepted else 2)
        selector = 'brief-prep' if legacy else 'argument-analysis'
        assert process.communicate(timeout=2)[0] == f"{selector}: {'requested' if accepted else 'rejected'}\n".encode()
        assert not getattr(window, '_argument_analysis_dialog', None)
        assert app.get_windows() == [window]

    def steps():
        nonlocal window
        window = app._main_window()
        window.set_title('Synthetic Open Law Lens — Argument Analysis')
        assert not getattr(window, '_argument_analysis_dialog', None)
        # Changing Current Case after dispatch must not retarget the active request.
        (root / 'selection').write_text(other.name)
        window._refresh_current_case_context()
        if ambiguous:
            yield lambda: window._argument_analysis_filing_choice is not None
            panel, _ = window._argument_analysis_filing_choice
            assert not getattr(window, '_argument_analysis_dialog', None)
            assert window._argument_analysis_choice_slot.get_visible()
            assert window._agent_request_pending and not window._agent_active
            assert 'B123456' in window._composer_message_label.get_text()
            choice_busy = send(other)
            yield lambda: choice_busy.poll() is not None
            check_receipt(choice_busy, accepted=False)
            assert window._argument_analysis_filing_choice[0] is panel
            proceed = panel.get_last_child().get_last_child()
            assert not proceed.get_sensitive()
            if hold_choice:
                resume_at = time.monotonic() + 15
                yield lambda: time.monotonic() >= resume_at
            picker = panel.get_first_child().get_child().get_child().get_last_child()
            assert picker.get_child().get_text() == 'AOB/B123456_AOB_Two.pdf'
            picker.set_active(True)
            assert proceed.get_sensitive()
            proceed.emit('clicked')
        yield lambda: window._agent_answer_eligible and not window._agent_answer_working
        assert window._argument_analysis_filing_choice is None
        assert not window._argument_analysis_choice_slot.get_visible()
        assert app.get_windows() == [window]
        assert window._agent_subview_name == 'answer'
        assert window._agent_analysis.case_number == 'B123456'
        assert window._agent_analysis.target_side == 'opposing'  # CLI contract is unchanged.
        assert window._agent_last_answer_text == ANSWER
        assert window._agent_save_answer_button.get_sensitive()
        generation = window._agent_request_generation
        workspace = window._agent_workspace_path
        busy = send(other)
        yield lambda: busy.poll() is not None
        check_receipt(busy, accepted=False)  # warm command rejected, not queued
        assert window._agent_request_generation == generation and window._agent_workspace_path == workspace
        assert window._agent_analysis.case_number == 'B123456'
        window._agent_followup_entry.set_text('interrupt this synthetic turn')
        window._on_agent_followup_activate(window._agent_followup_entry)
        yield lambda: (not window._agent_followup_pending and not window._agent_answer_working
                       and not window._agent_answer_eligible and bool(window._agent_answer_failure_status))
        window._on_save_agent_answer_clicked(None)
        assert not window.client.cache.list_agent_answer_entries()
        window._agent_followup_entry.set_text('complete a synthetic follow-up for the original appeal')
        window._on_agent_followup_activate(window._agent_followup_entry)
        yield lambda: (window._agent_answer_eligible and not window._agent_answer_working
                       and 'Synthetic follow-up.' in window._agent_last_answer_text)
        window._on_save_agent_answer_clicked(None)
        cache = window.client.cache
        answer_id = cache.list_agent_answer_entries()[0]['answer_id']
        assert answer_id.startswith('analysis-')
        assert cache.read_agent_answer(answer_id)['argument_analysis'] == window._agent_analysis.payload()
        from open_law_lens.argument_analysis import PrepProvenance
        legacy_id = cache.save_agent_answer('# Legacy Advice\n*Historical subtitle*\n\nSynthetic.',
                                            prep=PrepProvenance('reply', 'B123456'))
        cache.set_agent_answer_selected(legacy_id, True)
        cache.save_agent_answer('# A Regular Answer\n*Regular disposition*\n\nSynthetic.', mode='general')
        cache.set_agent_answer_selected(answer_id, True)
        fake_db.save_research_set('Synthetic Analysis', cache)
        cache.clear()
        fake_db.load_research_set_into_cache('Synthetic Analysis', cache)
        assert cache.is_agent_answer_selected(legacy_id)
        assert cache.is_agent_answer_selected(answer_id)
        window._set_sidebar_authorities([], [], [], select_agent_answer_id=answer_id)
        groups = {r._open_law_lens_cache_section for r in rows(window)}
        assert {'argument_analysis_header', 'agent_answer_header'} <= groups
        row = window.case_list.get_selected_row()
        assert row._open_law_lens_authority_id == answer_id
        assert row.has_css_class('cache-argument-analysis')
        window._open_agent_answer(cache.read_agent_answer_index()[answer_id])
        assert window._selected_agent_answer['answer_id'] == answer_id
        assert window._selected_agent_answer['text'].endswith('Synthetic follow-up.')
        # Stop the fake Pi normally through Vte's child-exited signal, so its
        # final transcript has settled before testing an idle warm launch.
        os.kill(window._agent_pid, 15)
        yield lambda: not (window._agent_active or window._agent_answer_working or window._agent_answer_finishing)
        assert not window._has_unsaved_agent_answer()
        missing = send(other, 'aob')
        yield lambda: missing.poll() is not None and not window._agent_request_pending
        check_receipt(missing, accepted=True)
        assert window._composer_message_is_error
        assert 'opening brief' in window._composer_message_label.get_text()
        assert window._agent_analysis.case_number == 'B123456'
        if ambiguous:
            cancel = send(original, 'rb')
            yield lambda: cancel.poll() is not None and window._argument_analysis_filing_choice is not None
            check_receipt(cancel, accepted=True)
            panel, scratch = window._argument_analysis_filing_choice
            panel.get_last_child().get_first_child().emit('clicked')
            assert not scratch.exists() and window._argument_analysis_filing_choice is None
            assert not window._agent_request_pending and not window._agent_active
        canceled = send(other)
        yield lambda: canceled.poll() is not None and window._argument_analysis_filing_choice is not None
        check_receipt(canceled, accepted=True)
        used_answer = window._agent_last_answer_text
        panel, scratch = window._argument_analysis_filing_choice
        actions = panel.get_last_child()
        listing = panel.get_first_child().get_child().get_child()
        assert listing.get_first_child().get_next_sibling() is listing.get_last_child()
        assert not actions.get_last_child().get_sensitive()
        actions.get_last_child().get_prev_sibling().emit('clicked')
        assert not scratch.exists() and window._argument_analysis_filing_choice is None
        assert window._agent_last_answer_text == used_answer
        warm = send(other, 'legacy-opposition')
        yield lambda: warm.poll() is not None and window._argument_analysis_filing_choice is not None
        check_receipt(warm, accepted=True, legacy=True)
        panel, _ = window._argument_analysis_filing_choice
        motion = panel.get_first_child().get_child().get_child().get_first_child()
        assert motion.get_next_sibling() is None  # old selector cannot widen to judicial notice
        panel.get_last_child().get_last_child().get_prev_sibling().emit('clicked')
        open_catalog(window)
        yield lambda: window._argument_analysis_filing_choice is not None
        panel, _ = window._argument_analysis_filing_choice
        listing = panel.get_first_child().get_child().get_child()
        motion = listing.get_first_child()
        assert motion.get_next_sibling() is listing.get_last_child()
        assert 'Fixture People (respondent)' in motion.get_child().get_text()
        side_box = panel.get_first_child().get_next_sibling()
        confirm = side_box.get_next_sibling().get_next_sibling()
        assert not side_box.get_visible()
        proceed = panel.get_last_child().get_last_child()
        assert not motion.get_active() and not confirm.get_visible() and not proceed.get_sensitive()
        if '--hold-motion' in sys.argv:
            print('READY synthetic motion picker', flush=True)
            resume_at = time.monotonic() + 18
            yield lambda: time.monotonic() >= resume_at
        if not motion.get_active():
            motion.set_active(True)
        assert confirm.get_visible() and confirm.get_sensitive() and not proceed.get_sensitive()
        confirm.set_active(True)
        assert proceed.get_sensitive()
        proceed.emit('clicked')
        yield lambda: window._agent_active
        assert app._main_window() is window
        assert window._agent_analysis.case_number == 'D234567'
        yield lambda: window._agent_answer_eligible and not window._agent_answer_working
        assert window._agent_subview_name == 'answer'
        assert window._agent_last_answer_text == ANSWER
        os.kill(window._agent_pid, 15)
        yield lambda: not (window._agent_active or window._agent_answer_working or window._agent_answer_finishing)
        assert window._has_unsaved_agent_answer()
        unsaved = send(original, 'rb')
        yield lambda: unsaved.poll() is not None
        check_receipt(unsaved, accepted=False)
        assert 'Save the previous answer first' in window._composer_message_label.get_text()
        assert window._agent_analysis.case_number == 'D234567'
        assert window._agent_last_answer_text == ANSWER
        assert window._current_case_socf_path is None
        # A single real filing still appears as one row and never auto-launches.
        # Browsing works even when Lens has no configured CourtListener token.
        token = os.environ.pop('COURTLISTENER_TOKEN')
        (root / 'selection').write_text('C555555 Single Filing')
        open_catalog(window)
        yield lambda: window._argument_analysis_filing_choice is not None
        panel, _ = window._argument_analysis_filing_choice
        row = panel.get_first_child().get_child().get_child().get_first_child()
        assert row.get_next_sibling() is None and 'C555555_AOB_Opening.pdf' in row.get_child().get_text()
        assert not window._agent_active and not row.get_active()
        proceed = panel.get_last_child().get_last_child()
        assert not proceed.get_sensitive()
        row.set_active(True)
        assert not proceed.get_sensitive()
        panel.get_first_child().get_next_sibling().get_last_child().set_selected(1)  # Mine
        assert proceed.get_sensitive()
        proceed.emit('clicked')
        assert window._composer_message_is_error and not window._agent_active
        panel.get_last_child().get_last_child().get_prev_sibling().emit('clicked')
        os.environ['COURTLISTENER_TOKEN'] = token
        (root / 'selection').write_text(original.name)
        open_catalog(window)
        yield lambda: window._argument_analysis_filing_choice is not None
        panel, _ = window._argument_analysis_filing_choice
        listing = panel.get_first_child().get_child().get_child()
        labels = []
        row = listing.get_first_child()
        while row is not None:
            label = row.get_child().get_text()
            labels.append(label)
            if 'nested/RB.pdf' in label:
                row.set_active(True)
            row = row.get_next_sibling()
        assert any('Opening Brief' in label for label in labels)
        assert any('Motion for Judicial Notice' in label for label in labels)
        assert not any('Amended_POS' in label for label in labels)
        side_box = panel.get_first_child().get_next_sibling()
        side = side_box.get_last_child()
        context_box = side_box.get_next_sibling()
        proceed = panel.get_last_child().get_last_child()
        assert not proceed.get_sensitive() and not context_box.get_visible()
        side.set_selected(2)
        assert 'your opening brief' in context_box.get_first_child().get_text()
        context_box.get_last_child().set_selected(1)
        assert proceed.get_sensitive()
        side.set_selected(1)
        assert 'opposing party’s opening brief' in context_box.get_first_child().get_text()
        assert not proceed.get_sensitive()  # A comparison selected for the other side is cleared.
        context_box.get_last_child().set_selected(2 if ambiguous else 1)
        assert proceed.get_sensitive()
        if '--hold-own' in sys.argv:
            print('READY synthetic own RB picker', flush=True)
            resume_at = time.monotonic() + 20
            yield lambda: time.monotonic() >= resume_at
        proceed.emit('clicked')
        assert window._argument_analysis_dialog.get_heading() == 'Replace the unsaved answer?'
        window._argument_analysis_dialog.response('cancel')
        assert window._agent_last_answer_text == ANSWER and not window._agent_active
        proceed.emit('clicked')
        window._argument_analysis_dialog.response('start')
        yield lambda: window._agent_answer_eligible and not window._agent_answer_working
        assert window._agent_analysis.target_side == 'own' and window._agent_analysis.kind == 'rb'
        window._on_save_agent_answer_clicked(None)
        assert any(e.get('argument_analysis', {}).get('target_side') == 'own'
                   for e in cache.list_agent_answer_entries())
        os.kill(window._agent_pid, 15)
        yield lambda: not window._agent_active
        print(f'PASS cold ({"inline choice" if ambiguous else "direct"}), own AOB and RB selection, own RB launch and Save, opposing CLI, warm motion, busy/unsaved guards, case pin, Answer, follow-up and Research Set', flush=True)

    checks = steps()

    def tick():
        nonlocal next_check, successful
        try:
            if time.monotonic() - start > (70 if hold_choice or '--hold-motion' in sys.argv or '--hold-own' in sys.argv else 32):
                raise AssertionError(f'timed out at step {next_check}')
            if next_check():
                next_check = next(checks)
        except StopIteration:
            successful = True
            if hold:
                ui.GLib.timeout_add_seconds(90, lambda: (app.quit(), False)[1])
            else:
                app.quit()
            return False
        except Exception:
            traceback.print_exc()
            error.append(True)
            if window is not None:
                window._stop_agent()
            app.quit()
            return False
        return True

    next_check = lambda: True
    ui.GLib.timeout_add(150, tick)
    with patch.object(ui.task_prerequisites, 'model_check', return_value=SimpleNamespace(reason=None)):
        app.run([__file__, '--argument-analysis', 'rb', '--case-dir', str(original)])
    for process in attempts:
        process.wait(timeout=4)
    return 0 if successful and not error else 1


if __name__ == '__main__':
    if '--pi' in sys.argv:
        fake_pi()
    elif '--send' in sys.argv:
        from open_law_lens import app as ui
        ui.APP_ID += '.ArgumentAnalysisPreview'
        kind = sys.argv[-2]
        selector = ['--brief-prep', 'opposition'] if kind == 'legacy-opposition' else ['--argument-analysis', kind]
        raise SystemExit(ui.main([*selector, '--case-dir', sys.argv[-1]]))
    else:
        with tempfile.TemporaryDirectory(prefix='oll-analysis-', dir='/tmp') as td:
            root = Path(td)
            for key, leaf in {
                'OPEN_LAW_LENS_CONFIG': 'config.json', 'OPEN_LAW_LENS_CACHE_DIR': 'cache',
                'OPEN_LAW_LENS_LIBRARY_DB': 'library.sqlite3', 'OPEN_LAW_LENS_PRIOR_BRIEFS_DB': 'briefs.sqlite3',
                'OPEN_LAW_LENS_PRIOR_BRIEFS_DIR': 'archive', 'OPEN_LAW_LENS_PI_SETTINGS': 'pi-settings.json',
                'OPEN_LAW_LENS_CURRENT_CASE_FILE': 'selection', 'OPEN_LAW_LENS_CASE_ROOTS': 'cases',
                'PI_CODING_AGENT_DIR': 'agent-home', 'XDG_STATE_HOME': 'state',
                'OPEN_LAW_LENS_PI_BIN': 'fake-pi',
            }.items():
                os.environ[key] = str(root / leaf)
            os.environ.update(COURTLISTENER_TOKEN='synthetic-not-a-token', PI_RUN_METRICS_ENABLED='0',
                              OPEN_LAW_LENS_STORAGE='legacy', OPEN_LAW_LENS_PI_NODE_BIN='/usr/bin/node')
            (root / 'config.json').write_text('{}')
            import shlex
            (root / 'fake-pi').write_text('#!/bin/sh\nexec ' + shlex.join([sys.executable, __file__, '--pi']) + ' "$@"\n')
            (root / 'fake-pi').chmod(0o700)
            original = root / 'cases' / "B123456 Synthetic's Appeal"
            other = root / 'cases' / 'D234567 Different Synthetic Appeal'
            other.mkdir(parents=True)
            ambiguous = '--unambiguous' not in sys.argv
            filings = [('B123456_AOB_Two.pdf', 'AOB', 'An opening brief.'), ('RB.pdf', 'RB', 'Respondent text.')]
            if ambiguous:
                filings.append(('B123456_AOB_One.pdf', 'AOB', 'Another opening brief.'))
            pdf(original / 'B123456_Amended_POS.pdf', ['Court of Appeal', 'B123456', TITLE['AOB']],
                ['Synthetic proof of service with a brief cover.'])
            for filename, role, body in filings:
                pdf(original / ('AOB' if role == 'AOB' else 'nested') / filename,
                    ['Court of Appeal', 'B123456', TITLE[role]], [body])
            pdf(original / 'Notice.pdf', ['Court of Appeal', 'B123456', 'Electronically Filed',
                                          "The Appellant's Opening Brief was received."], ['Notice text.'])
            odt(original / 'SOCF/B123456_SOCF_Preview.odt', 'Synthetic SOCF not supplied to Argument Analysis.')
            pdf(other / 'MTD.pdf', ['Court of Appeal', 'D234567', TITLE['MTD'], 'Fixture People, Respondent'],
                ['The respondent moves to dismiss.'])
            pdf(other / 'Other Motion.pdf', ['Court of Appeal', 'D234567', 'Motion for Judicial Notice',
                                             'Attorney for Fixture Co-Party, Respondent'], ['Motion text.'])
            pdf(original / 'Request.pdf', ['Court of Appeal', 'B123456', 'Motion for Judicial Notice',
                                          'Counsel for Fixture Party, Respondent'],
                ['The identified party moves for judicial notice.'])
            pdf(root / 'cases/C555555 Single Filing/C555555_AOB_Opening.pdf',
                ['Court of Appeal', 'C555555', TITLE['AOB']], ['A single synthetic opening brief.'])
            if '--cold-button' in sys.argv:
                (root / 'selection').write_text('C555555 Single Filing')
                raise SystemExit(cold_button(hold='--hold' in sys.argv))
            (root / 'selection').write_text(original.name)
            raise SystemExit(primary(root, original, other, ambiguous=ambiguous,
                                     hold_choice='--hold-choice' in sys.argv, hold='--hold' in sys.argv))
