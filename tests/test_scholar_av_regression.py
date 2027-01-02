"""Public A.V. regression through the actual Zen DOM matching path."""
import unittest
from unittest.mock import patch

from open_law_lens import browser_recovery as b, zen_bridge, zen_recovery
from open_law_lens.scholar_browser import build_scholar_case_search_url

QUERY = '"In re A.V." C092928'
METADATA = '73 Cal. App. 5th 949 - Cal: Court of Appeal, 3rd Dist., 2021'
URL = 'https://scholar.google.com/scholar_case?case=12345&hl=en'


class AVRegressionTests(unittest.TestCase):
    def run_job(self, *, query=QUERY, metadata=METADATA, docket='C092928',
                front='No. C092928.', duplicate=False):
        request = b.ScholarRecoveryRequest(query, case_name='In re A.V.',
                                           docket_number=docket, filing_year='2022')
        rows = [dict(title='In re AV', meta=metadata, href=URL),
                dict(title='In re AV', meta='Unpublished', href=URL, snippet=METADATA)]
        if duplicate:
            rows.append(dict(rows[0], href=URL.replace('12345', '67890')))
        with patch.object(zen_bridge, 'enabled', return_value=True), patch.object(zen_bridge, 'Session') as session:
            send = session.return_value.__enter__.return_value.request
            send.side_effect = [
                dict(url=build_scholar_case_search_url(query), rows=rows),
                dict(url=URL, title='In re AV', text=f'73 Cal.App.5th 949 (2022)\n{front}'),
            ]
            result, text = zen_recovery.scholar(request, 2, None, None)
            if result.outcome != 'copied':
                self.assertIsNone(text)
            if result.stage == b.STAGE_SEARCH:
                self.assertEqual(send.call_count, 1)
            return result

    def test_confirmed_docket_accepts_different_metadata_year(self):
        result = self.run_job()
        self.assertEqual(result.outcome, 'copied')
        self.assertEqual(result.official_citation, '73 Cal.App.5th 949')

    def test_ambiguous_results(self):
        self.assertEqual(self.run_job(duplicate=True).reason_code, b.REASON_AMBIGUOUS_RESULTS)

    def test_conflicts_or_unverified_query_cannot_relax(self):
        for kwargs in [dict(query='In re AV'), dict(docket=''), dict(metadata=METADATA + ' No. C999999')]:
            with self.subTest(kwargs=kwargs):
                self.assertEqual(self.run_job(**kwargs).reason_code, b.REASON_NO_MATCHING_RESULT)

    def test_missing_wrong_or_body_only_docket_prevents_copy(self):
        for front in ['', 'No. C999999.', 'Synthetic body. ' * 80 + 'No. C092928.']:
            self.assertEqual(self.run_job(front=front).reason_code, b.REASON_IDENTITY_MISMATCH)
