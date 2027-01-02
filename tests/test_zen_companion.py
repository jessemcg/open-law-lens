"""Offline Companion tests. No active profile, personal files or live sites."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from open_law_lens import zen_bridge as bridge
from open_law_lens import zen_recovery as recovery
from open_law_lens import leginfo_browser
from open_law_lens import scholar_recovery_service as service
from open_law_lens.browser_recovery import ScholarRecoveryRequest
from open_law_lens.scholar_browser import build_scholar_case_search_url
from open_law_lens.statutes import LegInfoError, StatuteCitation, statute_url
from tests.test_scholar_browser import CADEN_CITATION, CADEN_CASE_URL, CADEN_OPINION, _client


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, XDG_STATE_HOME=self.temp, XDG_RUNTIME_DIR=self.temp))

    def test_private_pairing_and_explicit_activation(self):
        self.assertFalse(bridge.enabled())
        self.assertEqual(bridge.setup('prepare', None), 0)
        key = bridge._key()
        self.assertFalse(bridge.enabled())
        with patch.object(bridge, 'Session') as session:
            session.return_value.__enter__.return_value.request.return_value = {'version': 1}
            self.assertEqual(bridge.setup('enable', None), 0)
        self.assertTrue(bridge.enabled())
        self.assertEqual(bridge.setup('disable', None), 0)
        self.assertFalse(bridge.enabled())
        self.assertEqual(key, bridge._key())
        (bridge.directory() / 'pair.key').chmod(0o644)
        with self.assertRaises(bridge.Unavailable):
            bridge._key()

    def test_launch_only_zen_when_stopped(self):
        with patch.object(shutil, 'which', return_value='/usr/bin/flatpak'), \
                patch.object(subprocess, 'run') as ps, patch.object(subprocess, 'Popen') as launch:
            ps.return_value.stdout = 'app.zen_browser.zen   \n'
            with bridge._Server(0, b'synthetic') as server:
                bridge._launch_if_stopped(server)
                launch.assert_not_called()
                self.assertFalse(server.launch_marker)
                ps.return_value.stdout = 'org.mozilla.firefox\n'
                bridge._launch_if_stopped(server)
                self.assertRegex(server.launch_marker, '^[0-9a-f]{48}$')
                self.assertEqual(launch.call_args.args[0], [
                    'flatpak', 'run', 'app.zen_browser.zen', '--blank-window',
                    f'http://127.0.0.1:{server.server_port}/start#{server.launch_marker}',
                ])

    def test_package_without_secret_or_general_browsing(self):
        path = Path(self.temp) / 'extension.xpi'
        self.assertEqual(bridge.setup('build', str(path)), 0)
        self.assertNotEqual(bridge.setup('build', str(path)), 0)
        public = Path(__file__).parents[1] / 'extensions/open-law-lens-zen.xpi'
        self.assertEqual(public.read_bytes(), path.read_bytes())
        with ZipFile(path) as z:
            self.assertEqual(set(z.namelist()), {'manifest.json', 'options.html', 'options.js',
                                                'parked.html', 'parked.js', 'background.js', 'extract.js'})
            manifest = json.loads(z.read('manifest.json'))
            self.assertEqual(manifest['browser_specific_settings']['gecko']['id'],
                             'zen-companion@open-law-lens.invalid')
            self.assertEqual(set(manifest['permissions']), {
                'storage', 'http://127.0.0.1/*', 'https://scholar.google.com/*',
                'https://leginfo.legislature.ca.gov/*',
            })

    @unittest.skipUnless(shutil.which('node'), 'Node required for JS integration test')
    def test_background_round_trip_and_window_ownership(self):
        self.assertEqual(bridge.setup('prepare', None), 0)
        script = Path(__file__).with_name('zen_companion.mjs')
        with patch.object(bridge, 'JOB', 0), patch.object(bridge, '_launch_if_stopped'), bridge.Session(8) as session:
            with subprocess.Popen(['node', str(script), str(session.server.server_port)], stdin=subprocess.PIPE) as proc:
                try:
                    proc.stdin.write(bridge._key())
                    proc.stdin.close()
                    self.assertEqual(session.request('ping'), {'version': 1})
                    self.assertIn('error', session.request('statute', url='https://example.invalid/'))
                    for op, url in [('search', build_scholar_case_search_url(CADEN_CITATION)),
                                    ('opinion', CADEN_CASE_URL + '&hl=en')]:
                        self.assertEqual(session.request(op, url=url), {'url': url, 'text': '§ 1 — café'})
                    url = statute_url('PEN', '1')
                    self.assertEqual(session.request('statute', url=url), {'url': url, 'text': '§ 1 — café'})
                    self.assertEqual(session.request('statute', url=statute_url('PEN', '2')), {'error': 'blocked'})
                    self.assertEqual(proc.wait(timeout=4), 0)
                finally:
                    if proc.poll() is None:
                        proc.kill()

    def test_authentication_replay_and_correlation(self):
        key = b'f' * 64
        with bridge._Server(0, key) as server:
            server.command = {'op': 'ping'}
            server.deadline = time.monotonic() + 10
            def send(path, body):
                mac = bridge._mac(key, path.encode() + b':' + body)
                envelope = json.loads(server.exchange(path, body, mac))
                nonce = body.decode() if path == '/hello' else json.loads(body)['nonce']
                self.assertEqual(envelope['mac'], bridge._mac(key, f"response:{nonce}:{envelope['data']}".encode()))
                return json.loads(envelope['data'])

            server.launch_marker = 'e' * 48
            hello = send('/hello', b'a' * 64)
            self.assertNotIn('launch', hello)
            take = json.dumps(dict(hello, nonce='b' * 64)).encode()
            with self.assertRaises(ValueError):
                server.exchange('/take', take, '0' * 64)
            cmd = send('/take', take)
            self.assertEqual(cmd['op'], 'ping')
            self.assertEqual(cmd['launch'], 'e' * 48)
            self.assertFalse(server.launch_marker)
            with self.assertRaises(ValueError):
                send('/take', take)
            self.assertIsNone(server.command)
            reply = dict(nonce='c' * 64, ticket='wrong', result={'version': 1})
            with self.assertRaises(ValueError):
                send('/reply', json.dumps(reply).encode())
            reply['ticket'] = cmd['ticket']
            self.assertEqual(send('/reply', json.dumps(reply).encode()), {'op': 'ack'})
            with self.assertRaises(ValueError):
                send('/reply', json.dumps(reply).encode())
            self.assertEqual(server.result, {'version': 1})


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, XDG_STATE_HOME=temp, XDG_RUNTIME_DIR=temp))
        self.enterContext(patch.object(bridge, 'enabled', return_value=True))
        self.client = _client(temp)
        self.request = self.enterContext(patch.object(bridge, 'Session')).return_value.__enter__.return_value.request
        self.enterContext(patch('open_law_lens.scholar_browser.read_regular_clipboard',
                                side_effect=AssertionError('clipboard invoked')))
        self.row = dict(title='In re Caden C.', meta='11 Cal. 5th 614 - Cal: Supreme Court, 2021',
                        href=CADEN_CASE_URL + '&q=ignored')
        self.search = dict(url=build_scholar_case_search_url(CADEN_CITATION), rows=[self.row])
        self.opinion = dict(url=CADEN_CASE_URL + '&hl=en', title='In re Caden C.', text=CADEN_OPINION)

    def recover(self, **kwargs):
        return service.recover_official_copy(self.client, query=CADEN_CITATION,
                                             citation=CADEN_CITATION, **kwargs)

    def test_persist_and_read_back_without_clipboard(self):
        self.request.side_effect = [self.search, self.opinion]
        result = self.recover()
        self.assertEqual(result.reason_code, 'verified_library_copy')
        opinion = self.client.library.read_opinion(result.imported.opinion_id)
        self.assertEqual(opinion['retrieval_mode'], 'zen_companion')
        self.assertEqual(opinion['source_url'], CADEN_CASE_URL + '&hl=en')
        self.assertNotIn('juvenile court', str(result.recovery.to_json()))
        self.assertTrue(result.to_json()['authority']['official_pagination'])

    def test_no_guess_or_second_attempt(self):
        for search, status in [
            (dict(error='blocked'), 'blocked'),
            (dict(self.search, rows=[]), 'failed'),
            (dict(self.search, rows=[], empty=True), 'not_found'),
            (dict(self.search, rows=[self.row, self.row]), 'failed'),
            (dict(self.search, url=self.search['url'] + 'x'), 'failed'),
            (dict(self.search, rows=[dict(self.row, href='https://example.org/')]), 'failed'),
            (dict(self.search, rows=[dict(self.row, meta='12 Cal.5th 614', snippet=CADEN_CITATION)]), 'not_found'),
        ]:
            with self.subTest(status=status):
                self.request.reset_mock()
                self.request.return_value = search
                self.assertEqual(self.recover().outcome, status)
                self.request.assert_called_once()
        self.assertEqual(self.client.library.list_case_entries(), [])

    def test_redirect_is_not_a_confirmed_challenge(self):
        for stage, pages in [('search', []), ('opinion', [self.search])]:
            self.request.side_effect = [*pages, {'error': 'redirect'}]
            result = self.recover()
            self.assertEqual((result.outcome, result.stage, result.reason_code),
                             ('failed', stage, 'unexpected_redirect'))
        self.assertEqual(self.client.library.list_case_entries(), [])

    def test_cancel_offline_and_changed_document(self):
        self.request.side_effect = InterruptedError
        self.assertEqual(self.recover().outcome, 'cancelled')
        self.request.side_effect = bridge.Unavailable
        self.assertTrue(self.recover().desktop_unavailable)
        self.request.side_effect = [self.search, dict(self.opinion, url=CADEN_CASE_URL + '9')]
        self.assertEqual(self.recover().outcome, 'failed')
        self.assertEqual(self.client.library.list_case_entries(), [])

    def test_docket_exception_still_requires_front_matter_confirmation(self):
        q = '"In re Caden C." S123456'
        request = ScholarRecoveryRequest(q, case_name='In re Caden C.', docket_number='S123456', filing_year='2022')
        search = dict(self.search, url=build_scholar_case_search_url(q))
        self.request.side_effect = [search, self.opinion]
        outcome, text = recovery.scholar(request, 1, None, None)
        self.assertEqual(outcome.reason_code, 'identity_mismatch')
        self.assertIsNone(text)
        self.request.side_effect = [search, dict(self.opinion, text='S123456\n' + CADEN_OPINION)]
        outcome, text = recovery.scholar(request, 1, None, None)
        self.assertEqual(outcome.outcome, 'copied')

    def test_leginfo_rejects_wrong_section_truncation_and_challenges(self):
        c = StatuteCitation('GOV', '815.6')
        page = dict(url=statute_url('GOV', '815.6'), title='California Code, GOV 815.6',
                    text='GOVERNMENT CODE - GOV\n815.6.\nA public entity has a mandatory duty.\n(Added by Stats. 1963, Ch. 1681.)')
        self.request.return_value = page
        self.assertIsInstance(leginfo_browser.recover_leginfo_text(c), recovery.CompanionText)
        for change in [dict(url=page['url'] + '1'), dict(title='Other'), dict(error='blocked'),
                       dict(text=page['text'].split('(Added')[0])]:
            self.request.return_value = dict(page, **change)
            with self.assertRaises(LegInfoError):
                leginfo_browser.recover_leginfo_text(c)
