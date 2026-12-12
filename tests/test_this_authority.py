"""Exact quote and persistence contracts for This Authority, with no live data."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from open_law_lens import app as ui
from open_law_lens.agent_prompts import authority_request
from open_law_lens.answer_rendering import prepare_answer
from open_law_lens.authority_qa import AuthorityQA
from open_law_lens.cache import JsonCache
from open_law_lens.client import CourtListenerClient
from open_law_lens.library import CaseLibrary, DisplayText, PageMarker
from open_law_lens.slip_opinions import display_to_payload
from open_law_lens.source_artifacts import export_source_artifacts

LONG_QUOTE = 'The court cannot issue an order unless both parties received notice'
REPEATED = 'the exception must remain narrow'
CROSS = 'The clerk did not mail a second notice'
UNMATCHED = 'The court always issues an order without notice'
FIRST = f'{LONG_QUOTE}. {REPEATED}. The clerk did not [*23] mail a second notice. First opinion ends'
SECOND = f'The second opinion begins. {REPEATED}. The concurrence’s résumé remained unchanged.'
CLUSTER = {'id': 42, 'case_name': 'Synthetic v. Reader',
           'citations': [{'volume': 1, 'reporter': 'Cal.5th', 'page': '22'}],
           'date_filed': '2017-01-01', 'sub_opinions': ['/opinions/71/', '/opinions/73/']}
ANSWER = (f'# Synthetic Reader Question\n*Notice remains required*\n\n“{LONG_QUOTE}”. “{REPEATED}”. '
          f'“The clerk **did not** mail a second notice”. “{UNMATCHED}”. '
          '“First opinion ends The second opinion begins”. “The concurrence\'s re\u0301sume\u0301 remained unchanged”. '
          '(Synthetic Example v. Notice (2019) 3 Cal.5th 99.)')


def case_payload():
    start = FIRST.index('[*23]')
    return ui.build_case_reader_payload(
        CLUSTER, [DisplayText(FIRST, 'plain_text', [PageMarker('23', '[*23]', start, start+5, 'plain_text')]),
                  DisplayText('', 'plain_text', []), DisplayText(SECOND, 'plain_text', [])],
        opinion_ids=('70', '71', '72', '73'), displayed_opinion_ids=('71', '72', '73'),
    )


def prepare(text, source):
    return prepare_answer(text, 'authority', [], ui._AgentAnswerTextFormatter().format_authority,
                          ui.OpenLawLensWindow._external_url_links, source)


class ThisAuthorityTests(unittest.TestCase):
    def test_complete_render_and_quote_offsets(self):
        payload = case_payload()
        source = payload.authority
        self.assertEqual(source.identity.opinion_ids, ('71', '73'))
        self.assertEqual([source.text[s:e] for s, e in source.sections], [FIRST, SECOND])
        plan = prepare(ANSWER, source)
        quotes = [s for s in plan.styles if s.kind == 'quote']
        self.assertEqual([plan.text[s.start:s.end] for s in quotes][:3], [LONG_QUOTE, REPEATED, CROSS])
        self.assertEqual(len(quotes), 4)
        self.assertEqual(len(quotes[1].target.matches), 2)
        start, end = quotes[2].target.matches[0]
        self.assertEqual(source.text[start:end], CROSS.replace('not ', 'not [*23] '))
        start, end = quotes[3].target.matches[0]
        self.assertEqual(source.text[start:end], 'The concurrence’s résumé remained unchanged')
        self.assertIn(f'“{UNMATCHED}”', plan.text)
        self.assertTrue(any(style.kind == 'citation' for style in plan.styles))
        self.assertEqual(plan.authority_qa, AuthorityQA.from_payload(plan.authority_qa.payload()))

    def test_table_quote_revalidates_at_raw_offsets_on_reopen(self):
        source = case_payload().authority
        raw = f'Issue | Exact words\n--- | ---\nNotice | “{LONG_QUOTE}”\n\nAfter: “{REPEATED}”.'
        plan = prepare(raw, source)
        qa = AuthorityQA.from_payload(plan.authority_qa.payload())
        saved = ui.OpenLawLensWindow._validate_saved_authority_qa(raw, qa, source)
        for answer in (plan, saved):
            links = [s for s in answer.styles if s.kind == 'quote']
            self.assertEqual([answer.text[s.start:s.end] for s in links], [LONG_QUOTE, REPEATED])
            self.assertEqual([raw[a:b] for a, b in (s.target.answer for s in links)],
                             [LONG_QUOTE, REPEATED])
            marks = [answer.text[s.start:s.end] for s in answer.styles if s.kind == 'quote-mark']
            self.assertEqual(marks, ['“', '”', '“', '”'])

    def test_editorial_punctuation_initial_case_and_single_word(self):
        source = case_payload().authority
        raw = '“[t]he court cannot,” then "exception." but “not an exception.”'
        plan = prepare(raw, source)
        links = [s for s in plan.styles if s.kind == 'quote']
        self.assertEqual([source.text[s.target.matches[0][0]:s.target.matches[0][1]] for s in links],
                         ['The court cannot', 'exception'])
        hidden = {s.start for s in plan.styles if s.kind == 'quote-mark'}
        self.assertEqual(''.join(c for i, c in enumerate(plan.text) if i not in hidden),
                         '[t]he court cannot, then exception. but “not an exception.”')
        old = AuthorityQA(source.identity, ())
        restored = ui.OpenLawLensWindow._validate_saved_authority_qa(raw, old, source)
        self.assertEqual(restored.authority_qa, plan.authority_qa)

    def test_artifacts_are_lossless_and_only_for_one_source(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            text = ('É — complete preservation.\n' * 2800) + 'Final text.'
            view = ui.build_enactment_authority('statute', {'statute_id': 'CIV:43.5', 'text': text,
                'code_label': 'Civil Code', 'section': '43.5', 'citation': 'Civ. Code, § 43.5'})
            export = export_source_artifacts(view.authority.artifact(), root / 'authority', workspace=root)
            manifest = json.loads(Path(export['manifest_path']).read_text())
            parts = manifest['parts']
            self.assertGreater(len(parts), 2)
            self.assertEqual(''.join((root / 'authority' / p['name']).read_text() for p in parts), text)
            self.assertTrue(all(p['line_count'] <= 1500 and p['byte_count'] <= 32768 for p in parts))
            self.assertEqual(view.authority.label, 'Civil Code § 43.5')
            question = 'Literal {question} /skill:no $(no)'
            request = authority_request(question, view.authority, export)
            self.assertIn(question, request)
            self.assertNotIn('SOCF', request)
            self.assertNotIn(text, request)

    def test_versioned_save_round_trip_and_no_collisions(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            cache = JsonCache(root / 'cache')
            library = CaseLibrary(root / 'library.sqlite3')
            library.ensure()
            client = CourtListenerClient(cache=cache, library=library)
            host = SimpleNamespace(client=client)
            statement = 'Notice must be sent to both parties before the hearing.'
            answer = 'The rule states “Notice must be sent to both parties before the hearing”.'
            first = {'rule_id': 'CRC:8.11', 'rule_number': '8.11', 'text': statement}
            second = {**first, 'rule_id': 'CRC:8.12', 'rule_number': '8.12'}
            changed = {**first, 'text': statement + ' Amended.'}
            qa, other, amended = [prepare(answer, ui.build_enactment_authority('rule', d).authority).authority_qa
                                  for d in (first, second, changed)]
            ids = [cache.save_agent_answer(answer, mode='authority', authority_qa=meta)
                   for meta in (qa, other, amended)]
            legacy = cache.save_agent_answer(answer, mode='case')
            self.assertEqual(len(set([legacy, *ids])), 4)
            cache.upsert_rule(first)
            cache.upsert_rule(second)
            cache.set_rule_agent_selected('CRC:8.11', True)
            library.save_research_set('Synthetic', cache)
            restored = JsonCache(root / 'restored')
            self.assertEqual(library.load_research_set_into_cache('Synthetic', restored).item_count, 6)
            host.client = CourtListenerClient(cache=restored, library=library)
            self.assertTrue(restored.is_rule_agent_selected('CRC:8.11'))
            self.assertEqual(restored.read_agent_answer(legacy)['mode'], 'case')
            for answer_id, expected in zip(ids, (qa, other, amended), strict=True):
                saved = restored.read_agent_answer(answer_id)
                self.assertEqual(AuthorityQA.from_payload(saved['authority_qa']), expected)
                encoded = json.dumps(saved['authority_qa'])
                self.assertNotIn(statement, encoded)
                self.assertNotIn(directory, encoded)
            resolve = lambda: ui.OpenLawLensWindow._local_authority_view(host, qa.source)
            source = resolve().authority
            ui.OpenLawLensWindow._validate_saved_authority_qa(answer, qa, source)
            malformed = qa.payload()
            malformed['anchors'][0]['matches'][0][1] += 1
            with self.assertRaisesRegex(ValueError, 'ranges'):
                ui.OpenLawLensWindow._validate_saved_authority_qa(answer, AuthorityQA.from_payload(malformed), source)
            restored.upsert_rule(changed)
            with self.assertRaisesRegex(ValueError, 'changed'):
                resolve()
            restored.remove_rule('CRC:8.11')
            with self.assertRaisesRegex(LookupError, 'not available locally'):
                resolve()
            self.assertEqual(restored.read_agent_answer(ids[0])['text'], answer)

    def test_saved_case_resolves_only_named_opinions_and_refuses_substitution(self):
        library = Mock()
        cache = Mock()
        library.read_cluster.return_value = CLUSTER
        library.read_case_opinion_ids.return_value = ['70', '71', '72', '73']
        cache.read_case_index.return_value = {}
        payload = case_payload()
        library.read_opinion.side_effect = lambda oid, **_: {'id': oid, 'cluster_id': '42'}
        library.read_opinion_display.side_effect = [DisplayText(FIRST, 'plain_text', payload.page_markers),
                                                      DisplayText(SECOND, 'plain_text', [])]
        host = SimpleNamespace(client=SimpleNamespace(cache=cache, library=library))
        resolve = lambda: ui.OpenLawLensWindow._local_authority_view(host, payload.authority.identity)
        self.assertEqual(resolve().authority, payload.authority)
        self.assertEqual([call.args[0] for call in library.read_opinion.call_args_list], ['71', '73'])
        library.read_opinion.side_effect = lambda oid, **_: {'id': oid, 'cluster_id': '99'}
        library.read_opinion_display.side_effect = None
        with self.assertRaisesRegex(ValueError, 'associated'):
            resolve()
        cache.read_resource.assert_not_called()

    def test_imported_and_slip_editions_stay_separate(self):
        cluster = {**CLUSTER, 'docket_number': 'A123456'}
        with TemporaryDirectory() as directory:
            root = Path(directory)
            library = CaseLibrary(root / 'library.sqlite3')
            library.ensure()
            cache = JsonCache(root / 'cache')
            client = CourtListenerClient(cache=cache, library=library)
            host = SimpleNamespace(client=client)
            host._cached_slip_opinion_for_cluster = (
                lambda c: ui.OpenLawLensWindow._cached_slip_opinion_for_cluster(host, c))
            library.upsert_cluster(cluster)
            imported = {'id': 'official-import-42-synthetic', 'cluster_id': '42', 'type': '010combined',
                        'plain_text': FIRST, 'source_provider': 'google_scholar',
                        'source_type': 'user_imported_official_text'}
            library.upsert_opinion(imported, cluster=cluster)
            display = library.read_opinion_display(imported['id'])
            imported_source = ui.build_case_reader_payload(
                cluster, [display], displayed_opinion_ids=(imported['id'],),
                source_provider=ui.displayed_case_source_provider(cluster, [imported]),
            ).authority
            self.assertEqual(ui.OpenLawLensWindow._local_authority_view(host, imported_source.identity).authority,
                             imported_source)

            slip_display = DisplayText('[Slip opn. p. 1]\nThe published slip court requires notice.', 'slip_pdf',
                                       [PageMarker('1', '[Slip opn. p. 1]', 0, 16, 'slip_pdf')])
            cache.write_slip_opinion_payload('A123456', {'case_number': 'A123456',
                'display': display_to_payload(slip_display)})
            slip = ui.build_case_reader_payload(
                cluster, [slip_display], source_provider=ui.SOURCE_PROVIDER_CALIFORNIA_COURTS,
                pagination_mode=ui.READER_PAGINATION_SLIP, slip_case_number='A123456',
            ).authority
            self.assertEqual(ui.OpenLawLensWindow._local_authority_view(host, slip.identity).authority, slip)
            self.assertNotEqual(slip.identity, imported_source.identity)
            cache.write_slip_opinion_payload('A123456', {'case_number': 'A123456',
                'display': display_to_payload(DisplayText('Replacement edition.', 'slip_pdf', []))})
            with self.assertRaisesRegex(ValueError, 'changed'):
                ui.OpenLawLensWindow._local_authority_view(host, slip.identity)

    def test_empty_case_or_enactment_is_not_a_source(self):
        self.assertIsNone(ui.build_case_reader_payload(CLUSTER, [DisplayText('', '', [])]).authority)
        self.assertIsNone(ui.build_enactment_authority('rule', {'rule_id': 'CRC:8.11', 'text': ' '}))
