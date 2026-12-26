"""Run the real GTK reader/composer and wrapper with a synthetic Pi and private data.

Use paired disposable project-env overrides, with the live desktop bus. Pass
--hold to leave the tested wide or --narrow synthetic window visible briefly.
"""
from dataclasses import replace
import json
import os
import subprocess
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

from open_law_lens import app as ui
from open_law_lens.config import PiAgentProfile, load_config, save_config
from open_law_lens.pi_runtime import PiModel, PiRuntimeCatalog
from test_research_cache_sidebar import rows, seed
from test_this_authority import ANSWER, LONG_QUOTE, REPEATED, UNMATCHED, case_payload

FAKE_PI = '''
import json, os, pathlib, socket, sys, time
root = pathlib.Path.cwd()
workflow = os.environ.get('OPEN_LAW_LENS_AGENT_PROFILE_KEY') or 'law'
selection = tuple(sys.argv[sys.argv.index(flag) + 1] for flag in ('--provider', '--model', '--thinking'))
assert selection == SELECTIONS[workflow], (workflow, selection)
if workflow == 'skill_selection':
    assert '--no-tools' in sys.argv and '--no-session' in sys.argv and '--no-mcp' in sys.argv
    request = sys.stdin.read()
    assert 'Displayed reader' in request
    if 'In this case,' in request:
        assert 'Statement of Case and Facts' in request and 'Synthetic private' not in request
        assert 'what happened' in (root / '.pi/SYSTEM.md').read_text()
    print(json.dumps({'type': 'message_end', 'message': {'role': 'assistant', 'stopReason': 'stop',
          'content': [{'type': 'text', 'text': 'this-authority'}]}}))
    sys.exit(0)
assert sys.argv[sys.argv.index('--tools') + 1] == ('read' if workflow == 'research_cache' else 'read,bash,grep,find,ls')
system = (root / '.pi/SYSTEM.md').read_text()
assert '--no-skills' in sys.argv and '--no-extensions' in sys.argv
if workflow == 'research_cache':
    assert os.environ['OPEN_LAW_LENS_AGENT_MODE'] == 'law_session'
    assert 'name: this-authority' in system and '--no-mcp' in sys.argv
    assert not (root / 'authority').exists()
    with socket.socket(socket.AF_UNIX) as control:
        control.connect(os.environ['OPEN_LAW_LENS_CONTROL_SOCKET'])
        with control.makefile('rb') as stream:
            for message in [{'type':'ready'}, {'type':'select','skill':'this-authority'}]:
                message.update(v=1, nonce=os.environ['OPEN_LAW_LENS_CONTROL_NONCE'])
                control.sendall((json.dumps(message) + '\\n').encode())
                assert json.loads(stream.readline())['ok']
    assert os.environ['OPEN_LAW_LENS_CASE_RECOVERY'] == 'closed'
    for key in ('LIBRARY_DB', 'CACHE_DIR', 'CONFIG', 'CASE_ROOTS', 'CURRENT_CASE_FILE', 'PRIOR_BRIEFS_DIR', 'PRIOR_BRIEFS_DB'):
        assert pathlib.Path(os.environ['OPEN_LAW_LENS_' + key]).parent == root
    assert 'COURTLISTENER_TOKEN' not in os.environ
    assert 'name: legal-researcher' not in system
    manifest = json.loads((root / 'authority/manifest.json').read_text())
    metadata = json.loads((root / 'authority/metadata.json').read_text())
    kind = metadata['source']['type']
    body = ''.join((root / 'authority' / p['name']).read_text() for p in manifest['parts'])
    assert body == SOURCE_TEXTS[kind]
    assert set(p.name for p in root.iterdir()) <= {'question.txt', 'authority', '.pi', 'tmp', 'uv-cache', 'pi-sessions'}
    answer = CASE_ANSWER if kind == 'case' else ENACTMENT_ANSWER
else:
    assert os.environ['OPEN_LAW_LENS_AGENT_MODE'] == 'general'
    assert os.environ['OPEN_LAW_LENS_CASE_RECOVERY'] == 'research'
    assert 'name: legal-researcher' in system
    skill = 'law-question' if workflow == 'law' else 'subsequent-treatment'
    assert f'name: {skill}' in system
    answer = '# Synthetic Research Answer\\n\\nA synthetic answer.'
path = root / 'pi-sessions/session.jsonl'
path.write_text(json.dumps({'type': 'session', 'cwd': str(root), 'synthetic_selection': selection}) + '\\n')

def turn(n, text):
    with path.open('a') as f:
        for row in ({'type': 'message', 'id': 'q'+str(n), 'message': {'role': 'user', 'content': text}},
                    {'type': 'message', 'id': 'a'+str(n), 'message': {'role': 'assistant', 'stopReason': 'stop',
                        'content': [{'type': 'text', 'text': answer}]}}):
            f.write(json.dumps(row) + '\\n')

turn(1, pathlib.Path(os.environ['OPEN_LAW_LENS_AGENT_PROMPT_FILE']).read_text())
with socket.socket(socket.AF_UNIX) as server:
    server.bind(os.environ['OPEN_LAW_LENS_AGENT_FOLLOWUP_SOCKET'])
    server.listen()
    n = 1
    while True:
        conn, _ = server.accept()
        with conn, conn.makefile('rb') as f:
            req = json.loads(f.readline(100000))
            assert req['token'] == os.environ['OPEN_LAW_LENS_AGENT_FOLLOWUP_TOKEN']
            conn.sendall((json.dumps({'v': req['v'], 'type': req['type'], 'id': req['id'],
                        'state': 'busy', 'ok': True}) + '\\n').encode())
            n += 1
            time.sleep(.15)
            turn(n, req['text'])
'''
ENACTMENT_QUOTE = 'The clerk shall send the second notice by noon on Tuesday'
ENACTMENT_ANSWER = f'# Synthetic Enactment Question\n*Notice required*\n\n“{ENACTMENT_QUOTE}”.'
STATUTE = {'statute_id': 'CIV:43.5', 'code_label': 'Civil Code', 'section': '43.5',
           'citation': 'Civ. Code, § 43.5', 'text': ENACTMENT_QUOTE + '.'}
RULE = {'rule_id': 'CRC:8.11', 'rule_number': '8.11', 'citation': 'Cal. Rules of Court, rule 8.11',
        'text': ENACTMENT_QUOTE + '.'}


def wait(predicate=lambda: False, seconds=7):
    context = ui.GLib.MainContext.default()
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        while context.pending():
            context.iteration(False)
        if predicate():
            return
        time.sleep(.01)
    if seconds >= 1:
        raise AssertionError('Timed out waiting for GTK or fake Pi')


def click_quote(window, words, *, saved=False, linked=True):
    wait(seconds=.12)
    view = window.reader_view if saved else window._agent_answer_view
    buffer = view.get_buffer()
    text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
    start = text.index(words)
    opening = buffer.get_text(buffer.get_iter_at_offset(start - 1),
                              buffer.get_iter_at_offset(start), False)
    assert opening == ('' if linked else '“'), (words, opening)
    offset = start + 1
    it = buffer.get_iter_at_offset(offset)
    rect = view.get_iter_location(it)
    x, y = view.buffer_to_window_coords(ui.Gtk.TextWindowType.WIDGET, rect.x + 1, rect.y + rect.height // 2)
    target = (window._reader_citation_link_at_coords if saved else window._agent_link_at_coords)(x, y)
    if not linked:
        assert target is None, (words, target)
        return
    assert isinstance(target, ui.AuthorityQuoteAnchor), (words, target)
    gesture = SimpleNamespace(get_current_button=lambda: 1, set_state=lambda _state: True)
    press, release = ((window._on_reader_citation_pressed, window._on_reader_citation_click) if saved
                      else (window._on_agent_answer_pressed, window._on_agent_answer_click))
    press(gesture, 1, x, y)
    release(gesture, 1, x, y)


def highlighted(window):
    buffer = window.reader_buffer
    tag = window._reader_highlight_tag
    start = buffer.get_start_iter()
    parts = []
    while start.has_tag(tag) or start.forward_to_tag_toggle(tag):
        end = start.copy()
        end.forward_to_tag_toggle(tag)
        parts.append(buffer.get_text(start, end, True))
        start = end
    return ''.join(parts)


def run(root):
    for key, name in {'CONFIG': 'config.json', 'CACHE_DIR': 'research', 'LIBRARY_DB': 'library.db',
                      'PRIOR_BRIEFS_DB': 'briefs.db', 'PRIOR_BRIEFS_DIR': 'briefs',
                      'CURRENT_CASE_FILE': 'current-case', 'CASE_ROOTS': 'cases'}.items():
        os.environ['OPEN_LAW_LENS_' + key] = str(root / name)
    for key, name in {'XDG_CONFIG_HOME': 'config', 'XDG_STATE_HOME': 'state', 'XDG_DATA_HOME': 'data',
                      'XDG_CACHE_HOME': 'cache', 'PI_CODING_AGENT_DIR': 'pi-agent'}.items():
        os.environ[key] = str(root / name)
    os.environ['OPEN_LAW_LENS_STORAGE'] = 'standalone'
    os.environ['PI_RUN_METRICS_ENABLED'] = '0'
    os.environ.pop('COURTLISTENER_TOKEN', None)
    (root / 'runtime').mkdir(mode=0o700)
    fake_pi = root / 'fake-pi'
    sources = {'case': case_payload().authority.text, 'statute': STATUTE['text'], 'rule': RULE['text'],
               'socf': 'Synthetic private facts. ' + ENACTMENT_QUOTE + '. (RT 10.)'}
    selections = {'research_cache': ('quick-provider', 'fast', 'off'),
                  'subsequent_treatment': ('deep-provider', 'careful', 'high'),
                  'skill_selection': ('default-provider', 'regular', 'low')}
    quick, deep, default = (PiAgentProfile(*p) for p in selections.values())
    config_path = root / 'config.json'
    save_config(replace(load_config(config_path), courtlistener_token='synthetic-token',
                        agent_runtime_profile=default, quick_review_profile=quick, quick_review_tasks=frozenset({'research_cache'}),
                        deep_review_profile=deep, deep_review_tasks=frozenset({'subsequent_treatment'})), config_path)
    fake_pi.write_text(f'#!{sys.executable}\nCASE_ANSWER = {ANSWER!r}\nENACTMENT_ANSWER = {ENACTMENT_ANSWER!r}\n'
                       f'SOURCE_TEXTS = {sources!r}\nSELECTIONS = {selections!r}\n' + FAKE_PI)
    fake_pi.chmod(0o700)
    speech = root / 'speech.txt'
    speech.write_text('A dictated new question {literal}.\n')
    model_gate = threading.Event()
    model_gate.set()
    requested = []
    authorized = [PiModel(provider, model, model) for provider, model, _ in selections.values()]
    model_check = ui.task_prerequisites.check_catalog

    def record_model_check(profile, catalog):
        requested.append(profile)
        assert model_gate.wait(5)
        return model_check(profile, catalog)

    def assign_authority_to_deep(use_deep):
        config = load_config(config_path)
        authority = frozenset({'research_cache'})
        save_config(replace(config, quick_review_tasks=frozenset() if use_deep else authority,
                            deep_review_tasks=config.deep_review_tasks | authority if use_deep
                            else config.deep_review_tasks - authority), config_path)

    def forbid(*args, **kwargs):
        raise AssertionError('Unexpected network request or current-case export')

    with (patch.object(ui.OpenLawLensWindow, '_refresh_case_suggestion_index_async'),
          patch.object(ui.OpenLawLensWindow, '_refresh_current_case_context'),
          patch.object(ui, 'export_fact_pattern', side_effect=forbid),
          patch.object(ui.CourtListenerClient, 'fetch_url', side_effect=forbid),
          patch.object(ui, 'load_config', side_effect=lambda: load_config(config_path)),
          patch.object(ui, 'courtlistener_token', side_effect=lambda: load_config(config_path).courtlistener_token),
          patch.object(ui, 'find_pi_executable', return_value=str(fake_pi)),
          patch.object(ui.task_prerequisites.pi_runtime, 'require_pi_executable', return_value=str(fake_pi)),
          patch.object(ui.task_prerequisites.pi_runtime, 'available_pi_runtime_catalog',
                       side_effect=lambda: PiRuntimeCatalog(tuple(authorized), authorized[-1], 'low')),
          patch.object(ui.task_prerequisites, 'check_catalog', side_effect=record_model_check),
          patch.object(ui, 'DEFAULT_SPEECH_QUESTION_FILE', speech),
          patch('open_law_lens.paths.runtime_root', return_value=root / 'runtime'),
          patch.object(ui.law_session, 'runtime_root', return_value=root / 'runtime')):
        app = ui.OpenLawLensApp()
        app.set_application_id('com.mcglaw.OpenLawLens.ThisAuthorityProbe')
        app.register()
        app._install_bundled_icon_path()
        window = ui.OpenLawLensWindow(app)
        window.set_title('Synthetic Lens — This Authority')
        wide, narrow = 1400, 900
        window.set_default_size(wide, 730)
        window.present()
        try:
            seed(window.client.cache)
            window.client.cache.upsert_rule({**RULE, 'text': 'Unrelated marked rule text.'})
            window.client.cache.set_agent_selected('42', True)
            window.client.cache.set_rule_agent_selected('CRC:8.11', True)
            window._load_cached_cases()
            assert not any(isinstance(child, ui.Gtk.CheckButton)
                           for child in window._current_case_context_row.get_child())
            assert all(isinstance(row.get_child().get_last_child(), ui.Gtk.Button)
                       for row in rows(window) if row.get_selectable())
            assert not app.get_accels_for_action('win.focus_cache_question')
            assert window.activate_action('win.focus_law_question', None)
            assert not window._composer_message_row.get_visible()
            window.agent_question_entry.set_text('What did this court hold?')

            # Build a transient version of a case, without a corresponding sidebar row.
            window.client.cache.remove_case('42')
            window._load_cached_cases()
            payload = case_payload()
            generation = window._begin_case_load(payload.cluster)
            window._start_reader_payload_render(replace(payload, generation=generation, cache_generation=-1))
            assert window._reader_authority_view is None
            wait(lambda: window._reader_authority_view is not None)
            assert window._research_cache_authority_row('case', '42') is None
            assert window._reader_authority_view.authority.identity == payload.authority.identity
            model_gate.clear()
            window.agent_question_entry.emit('activate')
            wait(lambda: len(requested) == 1)
            assert requested == [default]
            assert not window._law_badge.get_visible()
            assert not list(ui.workspace_root().glob('workspace.*'))
            window.client.cache.upsert_statute(STATUTE)
            window._open_statute_in_reader(STATUTE)
            assert window._reader_authority_view.authority.identity.authority_id == 'CIV:43.5'
            model_gate.set()
            wait(lambda: window._agent_answer_eligible and not window._agent_answer_finishing)
            assert window._reader_text == STATUTE['text']
            assert window._agent_authority_view.authority.identity == payload.authority.identity
            assert not window._composer_message_row.get_visible()
            assert window._agent_followup_entry.get_visible()
            assert 'Synthetic v. Reader' in window._agent_followup_entry.get_tooltip_text()
            badge = window._law_badge
            assert badge.get_mapped() and badge.get_label() == 'Document'
            tooltip = badge.get_tooltip_text()
            assert 'This Document\nModel: fast — quick-provider\nThinking: Off' in tooltip
            assign_authority_to_deep(True)
            window.reload_settings()
            assert ui.shared_agent_profile(load_config(config_path), 'research_cache') == deep
            session = window._agent_session_log_path
            window._agent_followup_entry.set_text('Followup about the same case')
            window._agent_followup_entry.emit('activate')
            wait(lambda: window._agent_answer_turn_count == 2 and not window._agent_answer_finishing)
            assert window._agent_session_log_path == session and requested == [default, quick]
            assert badge.get_mapped() and badge.get_tooltip_text() == tooltip
            assert window._agent_authority_view.authority.identity == payload.authority.identity
            transcript = session.read_text()
            assert json.loads(transcript.splitlines()[0])['synthetic_selection'] == list(selections['research_cache'])
            assert 'Followup about the same case' in transcript and window._reader_text == STATUTE['text']
            assign_authority_to_deep(False)
            click_quote(window, UNMATCHED, linked=False)
            click_quote(window, LONG_QUOTE)
            wait(lambda: window._reader_authority_view is not None and window._reader_authority_view.authority.identity.kind == 'case')
            assert highlighted(window) == LONG_QUOTE
            click_quote(window, 'The clerk did not mail')
            assert highlighted(window) == 'The clerk did not  mail a second notice'
            marker = window.reader_buffer.get_iter_at_offset(window._reader_text.index('[*23]'))
            assert not marker.has_tag(window._reader_highlight_tag)
            click_quote(window, REPEATED)
            assert window._reader_find_count_label.get_text() == '1/2'
            window._on_reader_find_next_clicked(None)
            assert window._reader_find_count_label.get_text() == '2/2'
            assert highlighted(window) == REPEATED
            window._on_reader_find_previous_clicked(None)
            assert window._reader_find_count_label.get_text() == '1/2'

            # Model failure keeps the previous answer. Replacement cancels staged work.
            old_workspace = window._agent_workspace_path
            removed = authorized.pop(0)  # Default and Deep are still authorized; neither can replace Quick.
            window._open_statute_in_reader(STATUTE)
            with patch.object(window, '_set_composer_error', wraps=window._set_composer_error) as status:
                window.agent_question_entry.emit('activate')
                assert not badge.get_visible()
                wait(lambda: len(requested) == 4 and not window._agent_request_pending)
                assert badge.get_visible() and badge.get_tooltip_text() == tooltip
                status.assert_called_with('This Document: ' + ui.task_prerequisites.MESSAGES[ui.task_prerequisites.Reason.MODEL])
            assert requested[-1] == quick
            assert window._agent_workspace_path == old_workspace and window._agent_last_answer_text == ANSWER
            authorized.insert(0, removed)
            with patch.object(ui, '_law_launch_resources_ready', return_value=False):
                window.agent_question_entry.emit('activate')
                wait(lambda: not window._agent_request_pending)
            assert len(requested) == 4 and window._agent_workspace_path == old_workspace
            assert window._agent_last_answer_text == ANSWER
            stage_gate, staged = threading.Event(), []
            export = ui.law_session.export_source_artifacts
            def delayed_export(*args, **kwargs):
                value = export(*args, **kwargs)
                staged.append(kwargs['workspace'])
                assert stage_gate.wait(5)
                return value
            with patch.object(ui.law_session, 'export_source_artifacts', side_effect=delayed_export):
                window.agent_question_entry.emit('activate')
                wait(lambda: bool(staged))
                assert badge.get_visible() and badge.get_label() == 'Document'
                window._set_reader_text('Unclassified placeholder.')
                window.agent_question_entry.emit('activate')
                wait(lambda: window._agent_workspace_path != staged[0])
                stage_gate.set()
                wait(lambda: not (staged[0] / 'authority').exists())
                wait(lambda: window._composer_message_label.get_text() == ui.law_session.AUTHORITY_REQUIRED)
            assert not window._agent_answer_eligible and not window._agent_followup_entry.get_visible()
            assert len(requested) == 8

            # The existing speech action starts the next session from what is now open.
            window._open_statute_in_reader(STATUTE)
            app.activate_action('submit_speech_law_question', None)
            wait(lambda: window._agent_workspace_path != old_workspace and window._agent_answer_eligible
                 and not window._agent_answer_finishing)
            assert window._agent_authority_view.authority.identity.authority_id == 'CIV:43.5'
            assert 'A dictated new question {literal}.' in (window._agent_workspace_path / 'question.txt').read_text()
            click_quote(window, ENACTMENT_QUOTE)
            assert highlighted(window) == ENACTMENT_QUOTE
            window._on_save_agent_answer_clicked(None)
            saved_statute = next(e for e in window.client.cache.list_agent_answer_entries() if e['mode'] == 'authority')

            window.client.cache.upsert_rule(RULE)
            window._open_rule_in_reader(RULE)
            statute_workspace = window._agent_workspace_path
            window.agent_question_entry.emit('activate')
            wait(lambda: window._agent_workspace_path != statute_workspace and window._agent_answer_eligible
                 and not window._agent_answer_finishing)
            click_quote(window, ENACTMENT_QUOTE)
            assert highlighted(window) == ENACTMENT_QUOTE
            window._on_save_agent_answer_clicked(None)
            ids = {e['answer_id'] for e in window.client.cache.list_agent_answer_entries() if e['mode'] == 'authority'}
            assert len(ids) == 2
            window.client.library.save_research_set('Synthetic Authority', window.client.cache)

            rule_workspace = window._agent_workspace_path
            window._start_later_treatment_agent(payload.cluster, '42', '100 Cal.App.5th 20')
            wait(lambda: window._agent_workspace_path != rule_workspace and window._agent_answer_eligible
                 and not window._agent_answer_finishing)
            assert requested[-1] == deep
            assert not badge.get_visible()
            treatment_workspace = window._agent_workspace_path
            window._set_agent_mode('general')
            window._open_rule_in_reader(RULE)
            window.agent_question_entry.set_text('What does this rule say?')
            window.agent_question_entry.emit('activate')
            wait(lambda: window._agent_workspace_path != treatment_workspace and window._agent_answer_eligible
                 and not window._agent_answer_finishing)
            assert requested[-1] == quick
            for kind in ('brief', 'report', 'answer'):
                window._set_reader_text('Synthetic private document.', kind=kind)
                assert window._reader_authority_view.authority.identity.kind == kind
            previous = window._agent_workspace_path
            current = ui.CurrentCaseSocf('Synthetic private client', root, root / 'private.odt')
            with (patch.object(window, '_refresh_current_case_context', return_value=current),
                  patch.object(ui, 'extract_fact_pattern_document', return_value=ui.FactPatternDocument(sources['socf']))):
                window._open_current_case_socf()
                assert window._reader_authority_view is None
                wait(lambda: window._reader_text == sources['socf'])
            window.agent_question_entry.set_text('In this case, didn’t the court order notice?')
            window.agent_question_entry.emit('activate')
            window._open_rule_in_reader(RULE)
            wait(lambda: window._agent_workspace_path != previous and window._agent_answer_eligible
                 and not window._agent_answer_finishing)
            assert window._agent_authority_view.authority.identity.kind == 'socf'
            click_quote(window, ENACTMENT_QUOTE)
            assert highlighted(window) == ENACTMENT_QUOTE and window._reader_text == sources['socf']
            window._on_save_agent_answer_clicked(None)
            saved = next(e for e in window.client.cache.list_agent_answer_entries()
                         if e['mode'] == 'authority' and e['answer_id'] not in ids)
            window._set_reader_text(sources['socf'], kind='socf')
            window._open_agent_answer(saved)
            wait(lambda: bool(window._reader_saved_authority_links))
            click_quote(window, ENACTMENT_QUOTE, saved=True)
            wait(lambda: highlighted(window) == ENACTMENT_QUOTE)
            assert window._reader_text == sources['socf']
            window._set_reader_text(sources['socf'] + ' Edited.', kind='socf')
            with patch.object(window, '_saved_authority_links_unavailable', return_value=False) as notice:
                window._open_agent_answer(saved)
                wait(lambda: notice.called)
                assert not window._reader_saved_authority_links
            print('PASS — private reader snapshot, navigation and verified quote return', flush=True)
            print('PASS — checked and launched Law and Treatment; unavailable Quick kept the answer; '
                  'live follow-up kept its original model and authority', flush=True)
            window._stop_agent()
            window.close()
        finally:
            if window.get_application() is not None:
                window._stop_agent()
                window.destroy()

    # A different process boots from the saved synthetic data and named set.
    subprocess.run([sys.executable, __file__, '--resume', saved_statute['answer_id'],
                    *[flag for flag in ('--narrow', '--hold') if flag in sys.argv]], check=True)


def resume(saved_id):
    with (patch.object(ui.OpenLawLensWindow, '_refresh_case_suggestion_index_async'),
          patch.object(ui.OpenLawLensWindow, '_refresh_current_case_context'),
          patch.object(ui.CourtListenerClient, 'fetch_url', side_effect=AssertionError('Network forbidden'))):
        app = ui.OpenLawLensApp()
        app.set_application_id('com.mcglaw.OpenLawLens.ThisAuthorityResumeProbe')
        app.register()
        app._install_bundled_icon_path()
        window = ui.OpenLawLensWindow(app)
        window.set_title('Synthetic Lens — This Authority')
        window.present()
        saved_statute = {'answer_id': saved_id}
        wide, narrow = 1400, 900
        try:
            window.client.library.load_research_set_into_cache('Synthetic Authority', window.client.cache)
            window._load_cached_cases()
            window._open_agent_answer(saved_statute)
            wait(lambda: bool(window._reader_saved_authority_links))
            click_quote(window, ENACTMENT_QUOTE, saved=True)
            wait(lambda: highlighted(window) == ENACTMENT_QUOTE)
            # Verify again at click, not just when the saved answer was opened.
            window._open_agent_answer(saved_statute)
            wait(lambda: bool(window._reader_saved_authority_links))
            window.client.cache.upsert_statute({**STATUTE, 'text': STATUTE['text'] + ' Changed.'})
            click_quote(window, ENACTMENT_QUOTE, saved=True)
            wait(lambda: not window._reader_saved_authority_links)
            assert ENACTMENT_QUOTE in window._reader_text
            assert window._reader_authority_view.authority.identity.kind == 'answer'
            window.client.cache.remove_statute(STATUTE['statute_id'])
            with patch.object(window, '_saved_authority_links_unavailable', wraps=window._saved_authority_links_unavailable) as notice:
                window._open_agent_answer(saved_statute)
                wait(lambda: notice.called)
                assert 'not available locally' in notice.call_args.args[1]
            assert ENACTMENT_QUOTE in window._reader_text

            # Leave a simple, inspectable reader and composer after the assertions.
            window._open_statute_in_reader(STATUTE)
            window.activate_action('win.focus_law_question', None)
            for width in (wide, narrow, narrow if '--narrow' in sys.argv else wide):
                window.set_default_size(width, 730)
                wait(seconds=.25)
                assert not window._composer_message_row.get_mapped() and window._agent_ask_row.get_mapped()
                assert window._agent_mode_menu.get_label() == 'Law'
                assert not window._agent_followup_entry.get_mapped()
            print('PASS — GTK reader, quote clicks, save/restore, scopes, speech, and fake Pi follow-up', flush=True)
            if '--hold' in sys.argv:
                loop = ui.GLib.MainLoop()
                ui.GLib.timeout_add_seconds(90, loop.quit)
                loop.run()
        finally:
            window.destroy()


if __name__ == '__main__':
    if '--resume' in sys.argv:
        if not Path(os.environ.get('OPEN_LAW_LENS_CONFIG', '/')).parent.name.startswith('oll-auth-'):
            raise SystemExit('Resume must use the private synthetic app data created by this probe.')
        resume(sys.argv[sys.argv.index('--resume') + 1])
    else:
        with TemporaryDirectory(prefix='oll-auth-') as root:
            run(Path(root))
