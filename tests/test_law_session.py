"""Network-free Law lifecycle, request and command boundary checks."""
import json
import os
from pathlib import Path
from queue import Queue
import socket
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from open_law_lens import agent_prompts, law_session as law
from open_law_lens.authority_qa import AuthorityQA, authority_source, reader_document
from open_law_lens.law_command import parse
from open_law_lens.prior_briefs import PriorBriefLibrary, PriorBriefExtraction


class LawTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir='/tmp')
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        env = patch.dict(os.environ, XDG_RUNTIME_DIR=directory.name)
        env.start()
        self.addCleanup(env.stop)
        self.view = authority_source('rule', 'CRC:8.11', 'current', 'Title {one}', 'Rule 8.11', 'OPINION_CANARY')
        self.sources = law.Sources(self.view, Mock(), self.root / 'private-db', 'TOKEN_CANARY')

    def test_only_literal_question_and_metadata(self):
        question = '/skill:no {literal} $x\nWhere did I last argue this?'
        request = agent_prompts.law_session_request(question, self.view)
        self.assertIn(question, request)
        self.assertEqual(json.loads(request.splitlines()[-1]), {'title': 'Title {one}', 'citation': 'Rule 8.11'})
        self.assertNotIn('OPINION_CANARY', request)
        self.assertNotIn('SOCF', request)
        self.assertTrue(agent_prompts.law_session_request(question, None).endswith('null'))

    def test_private_documents_disclose_only_kind_until_selected(self):
        question = 'In this case, didn’t the court find the issue difficult?'
        text = 'PRIVATE_FACT: The court called it “a difficult question.” (RT 10.)'
        for kind in ('socf', 'brief', 'report', 'answer'):
            with self.subTest(kind=kind):
                source = reader_document(kind, text)
                request = agent_prompts.law_session_request(question, source)
                self.assertEqual(json.loads(request.splitlines()[-1]), {'title': source.title, 'citation': ''})
                self.assertNotIn('PRIVATE_FACT', request)
                self.assertNotIn(source.identity.authority_id, request)
                qa = AuthorityQA(source.identity, ())
                self.assertEqual(AuthorityQA.from_payload(qa.payload()), qa)
                self.assertNotIn('PRIVATE_FACT', json.dumps(qa.payload()))
                self.assertNotEqual(reader_document(kind, text + ' changed').identity, source.identity)
                workspace = self.root / kind
                workspace.mkdir()
                sources = law.Sources(source, Mock(), self.root, '')
                binding = sources.prepare('this-authority', workspace, threading.Event())
                self.assertEqual(binding.mode, 'authority')
                sources.briefs.sync.assert_not_called()
                self.assertEqual((workspace / 'authority/part-0001.txt').read_text(), text)
        self.assertIsNone(reader_document('socf', '  '))
        self.assertIsNone(reader_document('loading', text))

    def test_requirements_are_conditional(self):
        empty = law.Sources(None, Mock(), self.root, '')
        for skill, reason in [('law-question', 'CourtListener'), ('this-authority', 'Open a case')]:
            with self.assertRaisesRegex(law.Unavailable, reason):
                empty.prepare(skill, self.root, threading.Event())
        empty.briefs.sync.assert_not_called()
        empty.briefs.sync.return_value.errors = ('SECRET_PATH',)
        with self.assertRaisesRegex(law.Unavailable, 'Prior Briefs Folder') as caught:
            empty.prepare('prior-briefs', self.root, threading.Event())
        self.assertNotIn('SECRET_PATH', str(caught.exception))
        empty.briefs.backup.assert_not_called()
        binding = self.sources.prepare('law-question', self.root, threading.Event())
        self.assertNotIn('TOKEN_CANARY', binding.context)
        self.assertNotIn('TOKEN_CANARY', repr(binding))
        self.assertFalse((self.root / 'authority').exists())
        self.sources.briefs.sync.assert_not_called()

    def test_brief_links_and_commands_share_the_frozen_copy(self):
        folder = self.root / 'archive'
        folder.mkdir()
        library = PriorBriefLibrary(folder, self.root / 'live.db')
        sources = law.Sources(self.view, library, self.root, '')
        path = folder / 'First.odt'
        path.write_bytes(b'one')
        with patch('open_law_lens.prior_briefs.extract_prior_brief_document', return_value=PriorBriefExtraction('First argument.')), \
             patch.object(law, 'export_source_artifacts') as export:
            binding = sources.prepare('prior-briefs', self.root, threading.Event())
            export.assert_not_called()
        path.unlink()
        library.sync()
        self.assertFalse(library.list_briefs())
        self.assertEqual(binding.snapshot.read(binding.sources[0].prior_brief_id).text, 'First argument.')
        self.assertEqual(binding.sources[0].text, 'First argument.')

    def test_fixed_command_grammar(self):
        def command(value, skill='law-question'):
            return parse('"$OPEN_LAW_LENS_CLI_BIN" ' + value, skill, '/bin/true', self.root)
        args, capture = command('extract-case "1 Cal.5th 2" --find "a phrase" --find burden '
                                '>"$OPEN_LAW_LENS_AGENT_WORKSPACE/research-one.json"')
        self.assertEqual(args[-4:], ['--find', 'a phrase', '--find', 'burden'])
        self.assertEqual(capture, self.root / 'research-one.json')
        self.assertEqual(command('extract-brief abc --output-dir "$OPEN_LAW_LENS_AGENT_WORKSPACE/brief-x"',
                                 'prior-briefs')[0][-1], str(self.root / 'brief-x'))
        (self.root / 'case-linked').symlink_to('/tmp')
        for bad in ('search-briefs test', 'model-settings --stdin', 'case-search x && echo surprise',
                    'extract x | cat', 'extract x; pwd', 'extract x\nls', 'extract $(pwd)',
                    'extract-case x --output-dir /tmp/case-x', 'extract-case x --output-dir=/tmp/case-x',
                    'extract-case x --output-dir $OPEN_LAW_LENS_AGENT_WORKSPACE/case-linked',
                    'extract-case x --output-dir $OPEN_LAW_LENS_AGENT_WORKSPACE/../case-x',
                    'extract x > /tmp/x.json', 'case-search --next https://example.org/',
                    'extract-case x' + ' --find x' * 7):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                command(bad)
        with self.assertRaises(ValueError):
            command('extract-rule example', 'prior-briefs')

    def launch(self):
        self.events = Queue()
        self.publish = Mock(return_value=True)
        self.failed = Mock()
        self.session = law.LawSession(self.root, self.sources, 'law-question')
        self.addCleanup(self.session.close)
        self.assertEqual(self.session.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.session.directory.stat().st_mode & 0o777, 0o700)
        self.session.start(lambda *args: self.events.put(args), self.publish, self.failed)
        self.sock = socket.socket(socket.AF_UNIX)
        self.addCleanup(self.sock.close)
        self.sock.settimeout(2)
        self.sock.connect(str(self.session.path))

    def send(self, kind, **kwargs):
        self.sock.sendall(json.dumps({'v': 1, 'type': kind, 'nonce': self.session.nonce, **kwargs}).encode() + b'\n')

    def test_selector_requires_one_complete_known_choice(self):
        def reply(text, stop='stop', extra=()):
            return json.dumps({'type': 'message_end', 'message': {'role': 'assistant', 'stopReason': stop,
                'content': [{'type': 'thinking', 'thinking': 'prior-briefs'}, {'type': 'text', 'text': text}, *extra]}}).encode()
        self.assertEqual(law.parse_selection(reply(' this-authority\n')), 'this-authority')
        for output in (b'', b'not JSON', reply('law-question', 'length'), reply('law-question', 'error'),
                       reply('law-question', extra=[{'type': 'toolCall'}]), reply('law-question prior-briefs'),
                       reply('law-question') + b'\n' + reply('law-question'), reply('../this-authority')):
            with self.assertRaises(law.Unavailable):
                law.parse_selection(output)

    def test_selector_timeout_and_replacement(self):
        script = self.root / 'slow.sh'
        script.write_text('exec /bin/sleep 10')
        with patch.object(law, 'ROUTE_SECONDS', .01), self.assertRaisesRegex(law.Unavailable, 'timed out'):
            law.select_skill(script, {}, lambda: False)
        with self.assertRaises(law.Unavailable):
            law.select_skill(script, {}, Mock(side_effect=[False, True]))

    def test_cannot_switch_source_after_model_authorization(self):
        self.launch()
        self.send('ready')
        self.sock.recv(4096)
        self.send('select', skill='prior-briefs')
        callback, _ = self.events.get(timeout=2)
        self.assertIs(callback, self.failed)
        self.sources.briefs.sync.assert_not_called()

    def test_wrong_nonce(self):
        self.launch()
        self.send('ready', nonce='wrong')
        callback, reason = self.events.get(timeout=2)
        self.assertIs(callback, self.failed)
        self.assertEqual(reason, law.STARTUP)
        self.assertFalse(self.session.path.exists())

    def test_late_publication_cannot_bind(self):
        self.launch()
        self.send('ready')
        self.assertTrue(json.loads(self.sock.recv(4096))['ok'])
        self.send('select', skill='law-question')
        apply, = self.events.get(timeout=2)
        self.assertEqual(self.session.state, 'preparing')
        self.session.close()
        apply()
        self.publish.assert_not_called()
        self.assertEqual(self.session.state, 'failed')

    def test_disconnect_cancels_pending_publication(self):
        self.launch()
        self.send('ready')
        self.sock.recv(4096)
        self.send('select', skill='law-question')
        apply, = self.events.get(timeout=2)
        self.sock.close()
        self.assertTrue(self.session.cancelled.wait(2))
        callback, _ = self.events.get(timeout=2)
        self.assertIs(callback, self.failed)
        apply()
        self.publish.assert_not_called()
        self.assertFalse(self.session.path.exists())

    def test_untrusted_parameters_are_not_accepted(self):
        self.launch()
        self.send('ready')
        self.sock.recv(4096)
        self.send('select', skill='prior-briefs', path='/tmp')
        callback, _ = self.events.get(timeout=2)
        self.assertIs(callback, self.failed)
        self.sources.briefs.sync.assert_not_called()
