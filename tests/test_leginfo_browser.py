from __future__ import annotations

import io
import unittest
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError

from open_law_lens import leginfo_browser as browser
from open_law_lens.statutes import LegInfoError, StatuteCitation, fetch_leginfo_statute, statute_url

CITATION = StatuteCitation('GOV', '815.6')
URL = statute_url('GOV', '815.6')
TEXT = 'GOVERNMENT CODE - GOV\n815.6.\nA public entity has a mandatory duty.\n(Added by Stats. 1963, Ch. 1681.)'
TITLE = 'California Code, GOV 815.6'


class ScopeTests(unittest.TestCase):
    def test_exact_identity(self):
        for url in [URL, URL + '.']:
            self.assertTrue(browser.section_url_matches(url, CITATION))
        for url in [URL.replace('https://', ''), URL.replace('https:', 'http:'), URL + '&lawCode=PEN',
                    URL + '&article=1', URL + '#history', URL.replace('GOV', 'WIC'),
                    URL.replace('815.6', '815.60'), URL.replace('.gov/', '.gov.evil/'),
                    URL.replace('codes_displaySection', 'codes_displayText'),
                    URL.replace('https://', 'https://user@')]:
            self.assertFalse(browser.section_url_matches(url, CITATION), url)

    def test_valid_clipboard_excludes_chrome(self):
        result=browser.validated_section_text('Navigation\n'+TEXT+'\nWebsite footer', CITATION)
        self.assertTrue(result.startswith('815.6.'))
        self.assertNotIn('Navigation',result)
        self.assertNotIn('Website footer',result)

    def test_bad_clipboard_rejected(self):
        for value in [TEXT.replace('GOVERNMENT CODE - GOV','PENAL CODE - PEN'),
                      TEXT.replace('GOVERNMENT CODE - GOV',''),
                      TEXT.replace('815.6.', '815.60.'),
                      TEXT.split('(Added')[0], 'Just a moment...',
                      TEXT.replace('A public entity has a mandatory duty.', 'Search'),
                      TEXT+'\n816.\nOther statutory provisions.\n(Added by Stats. 1970.)']:
            with self.assertRaises(LegInfoError):
                browser.validated_section_text(value,CITATION)


class RecoveryTests(unittest.TestCase):
    def test_unpaired_does_not_launch(self):
        with patch.object(browser.zen_bridge, 'enabled', return_value=False), \
                patch.object(browser.zen_bridge, 'Session') as session:
            with self.assertRaisesRegex(LegInfoError, 'Zen Companion'):
                browser.recover_leginfo_text(CITATION)
            session.assert_not_called()

    def test_busy_and_timeout_do_not_launch(self):
        with patch.object(browser.zen_bridge, 'enabled', return_value=True), \
                patch.object(browser.zen_bridge, 'Session') as session, \
                patch.object(browser, 'RecoveryLock') as lock:
            lock.return_value.acquire.return_value = False
            with self.assertRaisesRegex(LegInfoError, 'busy'):
                browser.recover_leginfo_text(CITATION)
            with self.assertRaisesRegex(LegInfoError, 'timed out'):
                browser.recover_leginfo_text(CITATION, timeout=0)
            session.assert_not_called()


class FetchTests(unittest.TestCase):
    def test_403_recovers_once_with_truthful_provenance(self):
        error=HTTPError(URL,403,'Forbidden',{},io.BytesIO(b'challenge'))
        with patch('open_law_lens.statutes.urlopen',side_effect=error), patch.object(browser,'recover_leginfo_text',return_value='815.6. Official body') as recover:
            result=fetch_leginfo_statute(CITATION)
        recover.assert_called_once_with(CITATION)
        self.assertEqual(result['retrieval_mode'],'zen_companion')
        self.assertEqual(result['source_html'],'')
        self.assertEqual(result['source_url'],URL)

    def test_failed_recovery_cannot_write_authority_cache(self):
        from open_law_lens.cache import JsonCache
        from open_law_lens.client import CourtListenerClient
        from open_law_lens.library import CaseLibrary
        with tempfile.TemporaryDirectory() as root:
            cache=JsonCache(Path(root)/'cache')
            client=CourtListenerClient(cache=cache, library=CaseLibrary(Path(root)/'library.sqlite3'))
            with patch('open_law_lens.statutes.urlopen',side_effect=HTTPError(URL,403,'Forbidden',{},None)), patch.object(browser,'recover_leginfo_text',side_effect=LegInfoError('Rejected')), patch.object(cache,'upsert_statute') as upsert:
                with self.assertRaises(LegInfoError):client.lookup_statute('GOV 815.6')
                upsert.assert_not_called()

    def test_403_preserves_clear_failure(self):
        with patch('open_law_lens.statutes.urlopen',side_effect=HTTPError(URL,403,'Forbidden',{},None)), patch.object(browser,'recover_leginfo_text',side_effect=LegInfoError('Browser unavailable')):
            with self.assertRaisesRegex(LegInfoError,'HTTP 403.*Browser unavailable'):fetch_leginfo_statute(CITATION)

    def test_no_browser_for_network_or_other_http_errors(self):
        for error in [HTTPError(URL,404,'Missing',{},None),HTTPError(URL,429,'Throttled',{},None),URLError('offline'),TimeoutError()]:
            with patch('open_law_lens.statutes.urlopen',side_effect=error),patch.object(browser,'recover_leginfo_text') as recover:
                with self.assertRaises(LegInfoError):fetch_leginfo_statute(CITATION)
                recover.assert_not_called()

    def test_200_challenge_recovers(self):
        response=MagicMock();response.__enter__.return_value.read.return_value=b'<title>Just a moment...</title>'
        with patch('open_law_lens.statutes.urlopen',return_value=response),patch.object(browser,'recover_leginfo_text',return_value='body') as recover:
            self.assertEqual(fetch_leginfo_statute(CITATION)['retrieval_mode'],'zen_companion')
            recover.assert_called_once()

    def test_direct_success_and_bad_body_never_launch(self):
        for body,valid in [(b'<div id="single_law_section">815.6. A mandatory duty exists.</div>',True),(b'<h1>Navigation only</h1>',False)]:
            response=MagicMock();response.__enter__.return_value.read.return_value=body
            with patch('open_law_lens.statutes.urlopen',return_value=response),patch.object(browser,'recover_leginfo_text') as recover:
                if valid:self.assertEqual(fetch_leginfo_statute(CITATION)['retrieval_mode'],'direct_http')
                else:
                    with self.assertRaises(LegInfoError):fetch_leginfo_statute(CITATION)
                recover.assert_not_called()


if __name__ == '__main__':
    unittest.main()
