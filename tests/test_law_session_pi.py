"""Real wrapper and Pi, scripted localhost providers only. No user data or credentials."""
import json
import os
from pathlib import Path
import pty
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock, patch

from open_law_lens import law_session as law
from open_law_lens.agent_followup import create_followup_runtime, FollowUpClient, FollowUpError
from open_law_lens.authority_qa import authority_source
from open_law_lens.agent_prompts import law_session_request

PROJECT = Path(__file__).resolve().parents[1]
WRAPPER = PROJECT / 'scripts/open-law-lens-agent-vte.sh'
WORKFLOWS = {'this-authority': 'research_cache', 'law-question': 'law', 'prior-briefs': 'prior_briefs'}


@unittest.skipUnless(shutil.which('pi') and os.environ.get('LENS_OFFLINE_PI'), 'opt-in offline PTY')
class Wrapper(unittest.TestCase):
    def test_scripted_provider(self):
        cases = [(choice, 'enabled') for choice in (*law.MODES, 'law-question prior-briefs', 'invalid')]
        cases += [('prior-briefs', variant) for variant in ('disabled', 'missing', 'unwritable')]
        for choice, metrics in cases:
            with self.subTest(choice=choice, metrics=metrics), tempfile.TemporaryDirectory(dir='/tmp') as d:
                self.exercise(Path(d), choice, metrics)

    def test_responses_general_law(self):
        with tempfile.TemporaryDirectory(dir='/tmp') as d:
            self.exercise(Path(d), 'law-question', 'enabled', responses=True)

    def exercise(self, root, choice, metrics, responses=False):
        requests, errors, bindings = [], [], []
        workspace = root / 'workspace'
        workspace.mkdir(mode=0o700)
        router = root / 'router'
        router.mkdir(mode=0o700)
        authority = authority_source('rule', 'CRC:8.11', 'current', 'Rule 8.11', '', 'PRIVATE_OPINION')
        if choice == 'prior-briefs':
            authority = None
        task = {'prior-briefs': 'Who did I represent in the current case being shown?',
                'this-authority': 'What does this rule say?'}.get(choice, 'What law applies?')
        question = task + ' /skill:CANARY'
        (router / 'request.txt').write_text(law_session_request(question, authority))
        briefs = Mock()
        briefs.sync.return_value.errors = ()

        def backup(path):
            law.PriorBriefLibrary(root / 'offline', path).ensure()
            return path

        briefs.backup.side_effect = backup
        source = law.Sources(authority, briefs, root / 'library', 'SECRET_CANARY')

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass

            def do_POST(self):
                requests.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                calls = []
                n = len(requests)
                text = choice if n == 1 else 'SYNTHETIC_ANSWER'
                if n == 2:
                    if choice == 'this-authority':
                        calls = [('read', {'path': str(workspace / 'authority/manifest.json')}),
                                 ('read', {'path': str(workspace / 'authority/part-9999.txt')}),
                                 ('read', {'path': str(workspace / '.pi/SYSTEM.md')})]
                    elif choice == 'prior-briefs':
                        calls = [('bash', {'command': '"$OPEN_LAW_LENS_CLI_BIN" search-briefs "issue" --limit 5'})]
                    else:
                        calls = [('bash', {'command': '"$OPEN_LAW_LENS_CLI_BIN" search-briefs "forbidden"'})]
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.end_headers()
                if responses:
                    def emit(kind, **data):
                        event = json.dumps({'type': 'response.' + kind, **data})
                        self.wfile.write(f'data: {event}\n\n'.encode())
                    if calls:
                        name, args = calls[0]
                        item = dict(type='function_call', id=f'fc_{n}', call_id=f'call_{n}', name=name, arguments='')
                        emit('output_item.added', item=item, output_index=0)
                        item['arguments'] = json.dumps(args)
                        emit('function_call_arguments.delta', delta=item['arguments'], output_index=0)
                    else:
                        item = dict(type='message', id=f'msg_{n}', role='assistant', content=[])
                        emit('output_item.added', item=item, output_index=0)
                        item['content'].append(dict(type='output_text', text=text, annotations=[]))
                        emit('output_text.delta', delta=text, output_index=0, content_index=0)
                    emit('output_item.done', item=item, output_index=0)
                    emit('completed', response=dict(id=f'resp_{n}', status='completed', output=[item]))
                    return
                delta = {'role': 'assistant'}
                if calls:
                    delta['tool_calls'] = [{'index': i, 'id': f'call_{n}_{i}', 'type': 'function',
                        'function': {'name': name, 'arguments': json.dumps(args)}} for i, (name, args) in enumerate(calls)]
                else:
                    delta['content'] = text
                for obj, reason in [(delta, None), ({}, 'tool_calls' if calls else 'stop')]:
                    chunk = {'id': 'synthetic', 'object': 'chat.completion.chunk', 'model': 'fixture',
                             'choices': [{'index': 0, 'delta': obj, 'finish_reason': reason}]}
                    self.wfile.write(b'data: ' + json.dumps(chunk).encode() + b'\n\n')
                self.wfile.write(b'data: [DONE]\n\n')

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        providers = {'route-fixture': 'selector', 'answer-fixture': 'answerer'}
        (root / 'models.json').write_text(json.dumps({'providers': {provider: {
            'baseUrl': f'http://127.0.0.1:{server.server_port}/v1',
            'api': 'openai-responses' if responses else 'openai-completions',
            'apiKey': 'synthetic', 'models': [{'id': model, 'contextWindow': 128000, 'maxTokens': 2048}]}
            for provider, model in providers.items()}}))
        env = dict(HOME=str(root), PATH=os.environ['PATH'], TERM='xterm-256color', LANG='C.UTF-8',
            PI_CODING_AGENT_DIR=str(root), PI_OFFLINE='1', PI_SKIP_VERSION_CHECK='1',
            PI_RUN_METRICS_ENABLED='1', PI_RUN_METRICS_ROOT=str(root / 'archive'),
            OPEN_LAW_LENS_AGENT_WORKSPACE=str(router), OPEN_LAW_LENS_AGENT_PROMPT_FILE=str(router / 'request.txt'),
            OPEN_LAW_LENS_AGENT_MODE='skill_selection', OPEN_LAW_LENS_AGENT_PROFILE_KEY='skill_selection',
            OPEN_LAW_LENS_PROJECT_DIR=str(PROJECT), OPEN_LAW_LENS_PI_PROVIDER='route-fixture',
            OPEN_LAW_LENS_PI_MODEL='selector', OPEN_LAW_LENS_PI_BIN=shutil.which('pi'),
            OPEN_LAW_LENS_CLI_BIN=str(Path(sys.executable).parent / 'open-law-lens'))
        if metrics == 'disabled': env['PI_RUN_METRICS_ENABLED'] = '0'
        if metrics == 'missing': env['PI_RUN_METRICS_COLLECTOR'] = str(root / 'missing.ts')
        if metrics == 'unwritable': env['PI_RUN_METRICS_ROOT'] = '/dev/null/runs'
        if choice not in law.MODES:
            with self.assertRaisesRegex(law.Unavailable, 'one supported skill'):
                law.select_skill(WRAPPER, env, lambda: False)
            self.assertEqual(len(requests), 1)
            briefs.sync.assert_not_called()
            return
        skill = law.select_skill(WRAPPER, env, lambda: False)
        self.assertEqual(skill, choice)
        self.assertFalse(list((router / 'pi-sessions').rglob('*.jsonl')))
        self.assertFalse(requests[0].get('tools'))
        self.assertEqual(requests[0]['model'], 'selector')
        first = json.dumps(requests[0])
        for name in law.MODES: self.assertIn(name, first)
        self.assertIn(question, first)
        self.assertIn('Displayed reader', first)
        self.assertNotIn('PRIVATE_OPINION', first)
        self.assertNotIn('name: legal-researcher', first)
        self.assertFalse((workspace / 'authority').exists())
        briefs.sync.assert_not_called()
        (workspace / 'question.txt').write_text(law_session_request(question, authority)
                                              if choice == 'law-question' else question)
        with patch.dict(os.environ, XDG_RUNTIME_DIR=str(root)):
            channel = law.LawSession(workspace, source, skill)
            runtime = create_followup_runtime(generation=1)
            client = FollowUpClient(runtime.endpoint)
            env.update(OPEN_LAW_LENS_AGENT_WORKSPACE=str(workspace),
                OPEN_LAW_LENS_AGENT_PROMPT_FILE=str(workspace / 'question.txt'),
                OPEN_LAW_LENS_AGENT_MODE='law_session', OPEN_LAW_LENS_AGENT_PROFILE_KEY=WORKFLOWS[skill],
                OPEN_LAW_LENS_PI_PROVIDER='answer-fixture', OPEN_LAW_LENS_PI_MODEL='answerer',
                OPEN_LAW_LENS_CONTROL_SOCKET=str(channel.path), OPEN_LAW_LENS_CONTROL_NONCE=channel.nonce,
                OPEN_LAW_LENS_AGENT_FOLLOWUP_SOCKET=str(runtime.endpoint.socket_path),
                OPEN_LAW_LENS_AGENT_FOLLOWUP_TOKEN=runtime.endpoint.token,
                OPEN_LAW_LENS_AGENT_FOLLOWUP_RUNTIME_DIR=str(runtime.directory))

            def publish(binding):
                bindings.append(binding.mode)
                if binding.mode == 'authority':
                    (root / 'outside').write_text('OUTSIDE_CANARY')
                    (workspace / 'authority/part-9999.txt').symlink_to(root / 'outside')
                return True

            channel.start(lambda fn, *a: fn(*a), publish, errors.append)
            master, slave = pty.openpty()
            log = bytearray()

            def drain():
                try:
                    while data := os.read(master, 8192): log.extend(data)
                except OSError: pass

            with patch.object(law.PriorBriefLibrary, 'list_briefs', return_value=[Mock()]):
                proc = subprocess.Popen(['bash', WRAPPER], env=env, stdin=slave, stdout=slave,
                                        stderr=slave, start_new_session=True)
                os.close(slave)
                threading.Thread(target=drain, daemon=True).start()
                try:
                    sent = False
                    for _ in range(200):
                        time.sleep(.08)
                        if proc.poll() is not None or errors: break
                        try:
                            if client.status() == 'ready' and len(requests) >= 3:
                                if sent and len(requests) == 4: break
                                if not sent:
                                    client.submit('FOLLOWUP_CANARY')
                                    sent = True
                        except FollowUpError: pass
                    time.sleep(.2)
                    self.assertEqual(len(requests), 4, (errors, bindings, log[-1300:].decode(errors='ignore')))
                finally:
                    proc.kill(); proc.wait(); channel.close(); os.close(master)
        self.assertNotIn('OUTSIDE_CANARY', json.dumps(requests))
        self.assertNotIn('SECRET_CANARY', json.dumps(requests))
        self.assertEqual(briefs.sync.call_count, int(choice == 'prior-briefs'))
        self.assertEqual((workspace / 'authority').exists(), choice == 'this-authority')
        transcript = next((workspace / 'pi-sessions').rglob('*.jsonl')).read_text()
        self.assertNotIn('SECRET_CANARY', transcript)
        self.assertEqual('Displayed reader' in transcript, skill == 'law-question')
        self.assertEqual(bindings, [law.MODES[skill]])
        self.assertIn('FOLLOWUP_CANARY', json.dumps(requests[-1]))
        self.assertIn(question, json.dumps(requests[1]))
        for request in requests[1:]:
            self.assertEqual(request['model'], 'answerer')
            tools = {t.get('function', t)['name'] for t in request['tools']}
            self.assertEqual(tools, {'read'} if skill == 'this-authority' else {'read', 'bash'})
            self.assertIn('name: ' + skill, json.dumps(request))
            self.assertNotIn('Select the single most appropriate skill', json.dumps(request))
        if skill == 'this-authority':
            self.assertIn('Outside the selected Lens source', json.dumps(requests[2]))
            self.assertNotIn('name: prior-briefs', json.dumps(requests[2]))
        if skill == 'prior-briefs':
            self.assertIn('has_more', json.dumps(requests[2]))
        if skill == 'law-question':
            self.assertIn('name: legal-researcher', json.dumps(requests[1]))
            self.assertIn('Use one direct Lens command', json.dumps(requests[2]))
        records = list((root / 'archive').rglob('*.jsonl'))
        if metrics != 'enabled':
            self.assertFalse(records)
        elif (PROJECT.parent / 'PiRunMetrics/run-collector.ts').is_file():
            workflows = []
            for record in records:
                self.assertNotIn('CANARY', record.read_text())
                start, finish = map(json.loads, record.read_text().splitlines())
                self.assertEqual(start['workflow'], finish['workflow'])
                workflows.append(finish['workflow'])
                self.assertEqual(finish['bash_activity']['available'],
                                 finish['workflow'] != 'skill_selection' and skill != 'this-authority')
            self.assertCountEqual(workflows, ['skill_selection', WORKFLOWS[skill], WORKFLOWS[skill]])
