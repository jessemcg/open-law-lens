"""Real wrapper + installed Pi; only scripted localhost completions, no provider secrets."""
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


@unittest.skipUnless(shutil.which('pi') and os.environ.get('LENS_OFFLINE_PI'), 'opt-in offline PTY')
class Wrapper(unittest.TestCase):
    def test_scripted_provider(self):
        cases = [(choice, 'enabled') for choice in (*law.MODES, 'skip', 'parallel', 'partial', 'wrong', 'mixed')]
        cases += [('prior-briefs', variant) for variant in ('disabled', 'missing', 'unwritable')]
        for choice, metrics in cases:
            with self.subTest(choice=choice, metrics=metrics), tempfile.TemporaryDirectory(dir='/tmp') as d:
                self.exercise(Path(d), choice, metrics)

    def exercise(self, root, choice, metrics):
        requests, errors, bindings = [], [], []
        workspace = root / 'workspace'
        workspace.mkdir(mode=0o700)
        authority = authority_source('rule', 'CRC:8.11', 'current', 'Rule 8.11', '', 'PRIVATE_OPINION')
        task = {'prior-briefs': 'Where did I last argue this?', 'this-authority': 'What does this rule say?'}.get(choice, 'What law applies?')
        question = law_session_request(task + ' /skill:CANARY', authority)
        prompt = workspace / 'question.txt'
        prompt.write_text(question)
        briefs = Mock()
        briefs.sync.return_value.errors = ()
        def backup(path):
            law.PriorBriefLibrary(root / 'offline', path).ensure()
            return path
        briefs.backup.side_effect = backup
        source = law.Sources(authority, briefs, root / 'library', 'SECRET_CANARY')
        valid = choice in law.MODES
        skill = choice if valid else 'this-authority'
        path = str(workspace / '.pi/choices' / skill / 'SKILL.md')

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass

            def do_POST(self):
                requests.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                calls = []
                if len(requests) == 1 and choice != 'skip':
                    args = {'path': path}
                    if choice == 'partial': args['limit'] = 1
                    if choice == 'wrong': args['path'] = str(prompt)
                    calls = [('read', args)] * (2 if choice == 'parallel' else 1)
                    if choice == 'mixed': calls.append(('bash', {'command': 'false'}))
                elif len(requests) == 2 and valid:
                    if skill == 'this-authority':
                        calls = [('read', {'path': str(workspace / 'authority/manifest.json')}),
                                 ('read', {'path': str(workspace / 'authority/part-9999.txt')}),
                                 ('read', {'path': str(workspace / '.pi/choices/prior-briefs/SKILL.md')})]
                    elif skill == 'prior-briefs':
                        calls = [('bash', {'command': '"$OPEN_LAW_LENS_CLI_BIN" search-briefs "issue" --limit 5'})]
                    else:
                        calls = [('bash', {'command': '"$OPEN_LAW_LENS_CLI_BIN" search-briefs "forbidden"'})]
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.end_headers()
                delta = {'role': 'assistant'}
                if calls:
                    delta['tool_calls'] = [{'index': i, 'id': f'call_{len(requests)}_{i}', 'type': 'function',
                        'function': {'name': name, 'arguments': json.dumps(args)}} for i, (name, args) in enumerate(calls)]
                else:
                    delta['content'] = 'SYNTHETIC_ANSWER'
                for obj, reason in [(delta, None), ({}, 'tool_calls' if calls else 'stop')]:
                    chunk = {'id': 'synthetic', 'object': 'chat.completion.chunk', 'model': 'fixture',
                             'choices': [{'index': 0, 'delta': obj, 'finish_reason': reason}]}
                    self.wfile.write(b'data: ' + json.dumps(chunk).encode() + b'\n\n')
                self.wfile.write(b'data: [DONE]\n\n')

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        (root / 'models.json').write_text(json.dumps({'providers': {'local-fixture': {
            'baseUrl': f'http://127.0.0.1:{server.server_port}/v1', 'api': 'openai-completions',
            'apiKey': 'synthetic', 'models': [{'id': 'fixture', 'contextWindow': 128000, 'maxTokens': 2048}]}}}))
        with patch.dict(os.environ, XDG_RUNTIME_DIR=str(root)):
            channel = law.LawSession(workspace, source)
            runtime = create_followup_runtime(generation=1)
            client = FollowUpClient(runtime.endpoint)
            env = dict(HOME=str(root), PATH=os.environ['PATH'], TERM='xterm-256color', LANG='C.UTF-8',
                PI_CODING_AGENT_DIR=str(root), PI_OFFLINE='1', PI_SKIP_VERSION_CHECK='1',
                PI_RUN_METRICS_ENABLED='1', PI_RUN_METRICS_ROOT=str(root / 'archive'),
                OPEN_LAW_LENS_AGENT_WORKSPACE=str(workspace), OPEN_LAW_LENS_AGENT_PROMPT_FILE=str(prompt),
                OPEN_LAW_LENS_AGENT_MODE='law_session', OPEN_LAW_LENS_AGENT_PROFILE_KEY='law',
                OPEN_LAW_LENS_PROJECT_DIR=str(PROJECT), OPEN_LAW_LENS_PI_PROVIDER='local-fixture',
                OPEN_LAW_LENS_PI_MODEL='fixture', OPEN_LAW_LENS_PI_BIN=shutil.which('pi'),
                OPEN_LAW_LENS_CLI_BIN=str(Path(sys.executable).parent / 'open-law-lens'),
                OPEN_LAW_LENS_CONTROL_SOCKET=str(channel.path), OPEN_LAW_LENS_CONTROL_NONCE=channel.nonce,
                OPEN_LAW_LENS_AGENT_FOLLOWUP_SOCKET=str(runtime.endpoint.socket_path),
                OPEN_LAW_LENS_AGENT_FOLLOWUP_TOKEN=runtime.endpoint.token,
                OPEN_LAW_LENS_AGENT_FOLLOWUP_RUNTIME_DIR=str(runtime.directory))
            if metrics == 'disabled': env['PI_RUN_METRICS_ENABLED'] = '0'
            if metrics == 'missing': env['PI_RUN_METRICS_COLLECTOR'] = str(root / 'missing.ts')
            if metrics == 'unwritable': env['PI_RUN_METRICS_ROOT'] = '/dev/null/runs'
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
                proc = subprocess.Popen(['bash', PROJECT / 'scripts/open-law-lens-agent-vte.sh'], env=env,
                                        stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
                os.close(slave)
                threading.Thread(target=drain, daemon=True).start()
                try:
                    sent = False
                    for _ in range(200):
                        time.sleep(.08)
                        if proc.poll() is not None: break
                        try:
                            if client.status() == 'ready':
                                if not valid or sent: break
                                client.submit('FOLLOWUP_CANARY')
                                sent = True
                        except FollowUpError: pass
                    time.sleep(.2)
                    self.assertEqual(len(requests), 4 if valid else 1,
                                     (errors, bindings, log[-1700:].decode(errors='ignore')))
                finally:
                    proc.kill(); proc.wait(); channel.close(); server.shutdown(); server.server_close(); os.close(master)
        self.assertEqual([t['function']['name'] for t in requests[0]['tools']], ['read'])
        first = json.dumps(requests[0])
        for name in law.MODES: self.assertIn('/' + name + '/SKILL.md', first)
        self.assertNotIn('PRIVATE_OPINION', first)
        self.assertIn(task, first)
        self.assertNotIn('OUTSIDE_CANARY', json.dumps(requests))
        self.assertNotIn('SECRET_CANARY', json.dumps(requests))
        self.assertEqual(briefs.sync.call_count, int(choice == 'prior-briefs'))
        self.assertEqual((workspace / 'authority').exists(), choice == 'this-authority')
        transcript = next((workspace / 'pi-sessions').rglob('*.jsonl')).read_text()
        self.assertNotIn('SECRET_CANARY', transcript)
        if not valid:
            self.assertFalse(bindings)
            self.assertIn('"stopReason":"error"', transcript)
            return
        self.assertEqual(bindings, [law.MODES[skill]])
        self.assertIn('FOLLOWUP_CANARY', json.dumps(requests[-1]))
        self.assertIn('name: ' + skill, json.dumps(requests[1]))
        for request in requests[1:]:
            self.assertEqual({t['function']['name'] for t in request['tools']},
                             {'read'} if skill == 'this-authority' else {'read', 'bash'})
        self.assertNotIn('Choose the one best-fitting skill', requests[-1]['messages'][0]['content'])
        if skill == 'this-authority':
            self.assertIn('Outside the selected Lens source', json.dumps(requests[2]))
            self.assertNotIn('name: prior-briefs', json.dumps(requests[2]))
        if skill == 'prior-briefs':
            self.assertIn('has_more', json.dumps(requests[2]))
        if skill == 'law-question':
            self.assertIn('name: legal-researcher', json.dumps(requests[1]))
            self.assertIn('Use one direct Lens command', json.dumps(requests[2]))
        if metrics != 'enabled':
            self.assertFalse(list((root / 'archive').rglob('*.jsonl')))
        elif (PROJECT.parent / 'PiRunMetrics/run-collector.ts').is_file():
            records = list((root / 'archive').rglob('*.jsonl'))
            self.assertEqual(len(records), 2)
            for record in records:
                self.assertNotIn('CANARY', record.read_text())
                start, finish = map(json.loads, record.read_text().splitlines())
                self.assertEqual((start['workflow'], finish['workflow']), ('law_session', 'law_session'))
                self.assertEqual(finish['selected_workflow'], {'this-authority': 'research_cache',
                    'law-question': 'law', 'prior-briefs': 'prior_briefs'}[skill])
                self.assertEqual(finish['bash_activity']['available'], skill != 'this-authority')
