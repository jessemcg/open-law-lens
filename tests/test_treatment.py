import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from open_law_lens.agent_prompts import treatment_request
from open_law_lens.cli import main
from open_law_lens.client import CourtListenerClient, CourtListenerError


TITLE = 'In re A.B.'
CITATION = '87 Cal.App.5th 1140'
LOCAL = 'external-1234567890abcdef'
TEXT = ' '.join(f'The court considered evidence about witness {x} and the remaining facts.'
                for x in 'abcdefghijklmnopqrstuvwxyz')


def hit(number, title=TITLE, date='2023-01-27'):
    return dict(cluster_id=number, caseName=title, dateFiled=date,
                status='Published', court_id='calctapp')


class TreatmentTests(unittest.TestCase):
    def setUp(self):
        cache, library = Mock(), Mock()
        self.client = CourtListenerClient(cache, library)
        cache.read_resource.return_value = None
        saved = dict(id=LOCAL, case_name=TITLE, date_filed='2023', official_citation=CITATION)
        library.read_cluster.side_effect = lambda key: saved if key == LOCAL else None
        library.read_case_opinion_ids.return_value = ['official-import-local']
        library.read_opinion.side_effect = lambda key: (
            dict(id=key, plain_text='Reporter header *1141 ' + TEXT) if key.startswith('official-') else None
        )
        self.hits = [hit(11, date='2024-01-01'), hit(12), hit(13, 'Later Decision', '2025-01-01')]
        self.queries = []
        self.graph = []
        self.body = TEXT.upper()
        self.graph_error = False
        self.empty_graph = False
        self.reporters = []
        self.citation_hits = []
        self.citation_error = False
        self.client._request_json = self.respond

    def respond(self, request):
        url = urlsplit(request.full_url)
        self.assertNotIn('external-', request.full_url)
        self.assertNotIn('official-import-', request.full_url)
        query = parse_qs(url.query)
        if 'q' in query:
            self.queries.append(query['q'][0])
            if self.citation_error and len(self.queries) == 1:
                raise CourtListenerError('Search unavailable')
            return {'results': self.citation_hits if len(self.queries) == 1 else self.hits}
        if 'cited_opinion' in query:
            self.graph.append(query['cited_opinion'][0])
            if self.graph_error:
                raise CourtListenerError('Graph unavailable')
            if self.empty_graph:
                return {'results': []}
            return {'results': [{'citing_opinion': {'cluster_id': '13'}, 'depth': 1}]}
        number = int(url.path.rstrip('/').split('/')[-1])
        if '/clusters/' in url.path:
            self.assertIn(number, (12, 13, 14))
            return dict(id=number, citations=self.reporters,
                        case_name='Later Decision' if number == 13 else TITLE,
                        date_filed='2025-01-01' if number == 13 else '2023-01-27',
                        precedential_status='Published', sub_opinions=[f'/api/rest/v4/opinions/{number + 100}/'])
        self.assertIn(number, (112, 114))
        return dict(id=number, plain_text=self.body)

    def invoke(self, key=LOCAL):
        output = StringIO()
        with patch.object(CourtListenerClient, 'default', return_value=self.client), redirect_stdout(output):
            status = main(['published-citing-cases', '--cluster-id', key, '--json'])
        data = json.loads(output.getvalue())
        self.assertEqual(status, 0 if data['ok'] else 1)
        return data

    def test_missing_reporter_matches_saved_body_not_first_namesake(self):
        data = self.invoke()
        self.assertEqual(data['resolved_cluster_id'], '12')
        self.assertEqual(data['results'][0]['cluster_id'], '13')
        self.assertEqual(self.graph, ['112'])
        self.assertEqual(len(self.queries), 2)
        self.assertTrue(self.queries[0].endswith(f'"{CITATION}"'))
        self.assertTrue(self.queries[1].endswith(f'"{TITLE}"'))
        self.client.library.upsert_cluster.assert_not_called()
        self.assertIn('Local import id:', treatment_request(TITLE, LOCAL, CITATION))

    def test_unrelated_body_keeps_search_leads_without_graph(self):
        self.body = 'Different facts and reasoning. ' * 90
        data = self.invoke()
        self.assertFalse(data['ok'])
        self.assertIsNone(data['resolved_cluster_id'])
        self.assertEqual(self.graph, [])
        self.assertIn('13', [row['cluster_id'] for row in data['fallback_leads']])
        self.assertEqual(data['searches_attempted'], ['citation', 'name'])

    def test_ambiguous_matches_do_not_query_graph(self):
        self.hits.append(hit(14))
        self.assertIsNone(self.invoke()['resolved_cluster_id'])
        self.assertEqual(self.graph, [])

    def test_graph_error_preserves_deduplicated_text_search_leads(self):
        self.graph_error = True
        self.citation_hits = [self.hits[-1]]
        data = self.invoke()
        self.assertEqual(data['error'], 'Graph unavailable')
        self.assertEqual([r['cluster_id'] for r in data['fallback_leads']].count('13'), 1)
        self.assertEqual(self.graph, ['112'])

    def test_contradictory_reporter_rejects_same_name_and_year(self):
        self.reporters = [dict(volume='87', reporter='Cal.App.5th', page='1141')]
        data = self.invoke()
        self.assertFalse(data['ok'])
        self.assertIsNone(data['resolved_cluster_id'])
        self.assertEqual(self.graph, [])
        self.assertIn('13', [row['cluster_id'] for row in data['fallback_leads']])

    def test_empty_graph_keeps_independent_leads(self):
        self.empty_graph = True
        data = self.invoke()
        self.assertEqual(data['resolved_cluster_id'], '12')
        self.assertEqual(data['results'], [])
        self.assertIn('13', [row['cluster_id'] for row in data['fallback_leads']])

    def test_failed_citation_search_still_checks_name_once(self):
        self.citation_error = True
        data = self.invoke()
        self.assertEqual(len(self.queries), 2)
        self.assertEqual(data['resolved_cluster_id'], '12')
        self.assertIn('CourtListener citation search failed.', data['warnings'])

    def test_numeric_cluster_uses_original_reference_not_imported_opinion(self):
        self.assertTrue(self.invoke('12')['ok'])
        self.assertEqual(self.graph, ['112'])
        self.assertEqual(self.queries, [])

    def test_missing_library_entry_never_sent_to_api(self):
        data = self.invoke('external-unknown')
        self.assertFalse(data['ok'])
        self.assertEqual(data['searches_attempted'], [])
        self.assertFalse(self.graph or self.queries)
