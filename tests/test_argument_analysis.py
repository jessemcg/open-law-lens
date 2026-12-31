from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import hashlib
from html import escape
from io import StringIO
import json
from pathlib import Path
import shutil
import tempfile
import textwrap
import unittest
from unittest.mock import Mock, patch
import zipfile

from open_law_lens import argument_analysis as analysis
from open_law_lens.agent_prompts import argument_analysis_request
from open_law_lens.cache import JsonCache
from open_law_lens.library import CaseLibrary


def pdf(path: Path, *sheets: list[str]) -> Path:
    """Small valid synthetic PDF, no external test dependencies."""
    path.parent.mkdir(parents=True, exist_ok=True)
    objects = [b'<< /Type /Catalog /Pages 2 0 R >>', b'', b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>']
    page_ids = []
    for lines in sheets:
        page, content = len(objects) + 1, len(objects) + 2
        page_ids.append(f'{page} 0 R')
        stream = b'BT /F1 12 Tf 30 700 Td 22 TL ' + b' T* '.join(
            b'(' + line.encode('ascii').replace(b'(', b'\\(').replace(b')', b'\\)') + b') Tj' for line in lines
        ) + b' ET\n'
        objects.extend([f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents {content} 0 R >>'.encode(),
                       f'<< /Length {len(stream)} >>\nstream\n'.encode() + stream + b'endstream'])
    objects[1] = f'<< /Type /Pages /Kids [{" ".join(page_ids)}] /Count {len(page_ids)} >>'.encode()
    data, offsets = b'%PDF-1.4\n', [0]
    for i, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data += f'{i} 0 obj\n'.encode() + obj + b'\nendobj\n'
    xref = len(data)
    data += f'xref\n0 {len(offsets)}\n0000000000 65535 f \n'.encode()
    data += b''.join(f'{off:010} 00000 n \n'.encode() for off in offsets[1:])
    data += f'trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode()
    path.write_bytes(data)
    return path


TITLE = {"AOB": "Appellant's Opening Brief", "RB": "Respondent's Brief", "MTD": "Respondent's Motion to Dismiss Appeal"}


def odt(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('content.xml', '<document xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">'
                         f'<text:p>{escape(text)}</text:p></document>')
    return path


@unittest.skipUnless(shutil.which('pdftotext') and shutil.which('pdfimages'), 'Poppler required')
class SourceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "B123456 Synthetic's Case"
        self.root.mkdir()
        self.case = analysis.validate_case_root(self.root)
        self.work = Path(temp.name) / 'workspace'
        self.work.mkdir()

    def filing(self, name, role, number='B123456', text='Synthetic first argument.'):
        cover = ["California Court of Appeal", f"No. {number}", TITLE[role]]
        cover.extend({"MTD": ["The Fixture People, Respondent"], "AOB": ["Fixture Client, Appellant"]}.get(role, []))
        return pdf(self.root / name, cover, [text])

    def test_three_variants_lossless_sources_and_unchanged_tree(self):
        aob = self.filing('1_briefs/Filed originals/B123456_AOB_Final.pdf', 'AOB')
        shutil.copyfile(aob, self.root / '1_briefs/Filed originals/B123456_AOB_Copy.pdf')
        self.filing('1_briefs/drafts/B123456_AOB_Draft.pdf', 'AOB', text='draft only')
        self.filing('archive/B123456_AOB_Old.pdf', 'AOB', text='archived duplicate')
        self.filing('1_briefs/RB.pdf', 'RB')
        self.filing('1_briefs/Other RB.pdf', 'RB', 'C111111')
        self.filing('motions/Final document.pdf', 'MTD')
        before = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        for kind, roles in [('rb', ['rb', 'aob']), ('aob', ['aob']), ('motion', ['motion', 'aob'])]:
            with self.subTest(kind=kind):
                work = self.work / kind
                work.mkdir()
                found = analysis.discover(self.case, kind, work)
                self.assertEqual(found.case_number, 'B123456')
                self.assertEqual(list(found.choices), roles)
                self.assertEqual(len(found.choices[kind]), 1)
                if kind == 'motion':
                    self.assertEqual(len(found.choices['aob']), 2)
                chosen = {role: options[0] for role, options in found.choices.items()}
                if kind == 'motion':
                    with self.assertRaisesRegex(analysis.AnalysisError, 'confirm'):
                        analysis.stage_evidence(self.case, found, chosen, work)
                staged = analysis.stage_evidence(self.case, found, chosen, work,
                                                 opposing_filer=chosen[kind].filer)
                for item in json.loads(staged.manifest.read_text())['filings']:
                    index = work / item['parts']
                    parts = json.loads(index.read_text())['parts']
                    body = b''.join((index.parent / part['name']).read_bytes() for part in parts).decode()
                    self.assertIn('Synthetic first argument.', body)
                    self.assertEqual(body.count('\f'), 2)
                self.assertIn(f'variant: {kind}', argument_analysis_request(kind, staged.manifest, staged.filings))
                self.assertNotIn(str(self.root), staged.manifest.read_text())
                self.assertNotIn(staged.provenance.target_sha256, staged.manifest.read_text())
        self.assertEqual(before, {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob('*') if p.is_file()})

    def test_stamped_court_notice_does_not_outrank_nested_opening_brief(self):
        notice = pdf(self.root / 'Notice.pdf', ['California Court of Appeal', 'No. B123456',
                     'Electronically Filed', "The Appellant's Opening Brief was received."], ['Notice text.'])
        self.filing('Respondent Brief.pdf', 'RB')
        with self.assertRaisesRegex(analysis.AnalysisError, 'opening brief'):
            analysis.discover(self.case, 'rb', self.work)
        original = pdf(self.root / 'AOB/B123456_AOB_Filed.pdf',
                       ['California Court of Appeal', 'No. B123456', "APPELLANT'S", 'OPENING BRIEF'],
                       ['Opening argument in the filed brief.'])
        found = analysis.discover(self.case, 'rb', self.work)
        self.assertEqual([f.path for f in found.choices['aob']], [original.relative_to(self.root)])
        self.assertNotEqual(found.choices['aob'][0].path, notice.relative_to(self.root))

    def test_socf_is_neither_staged_nor_a_substitute_for_a_required_brief(self):
        socf = odt(self.root / 'SOCF/B123456_SOCF_Test.odt', 'Synthetic summary of the opening brief.')
        original = socf.read_bytes()
        self.filing('RB.pdf', 'RB')
        with self.assertRaisesRegex(analysis.AnalysisError, 'opening brief'):
            analysis.discover(self.case, 'rb', self.work)
        self.filing('AOB/B123456_AOB_Final.pdf', 'AOB')
        found = analysis.discover(self.case, 'rb', self.work)
        chosen = {role: options[0] for role, options in found.choices.items()}
        payload = json.loads(analysis.stage_evidence(self.case, found, chosen, self.work).manifest.read_text())
        self.assertEqual([f['role'] for f in payload['filings']], ['rb', 'aob'])
        self.assertNotIn('socf', payload)
        self.assertFalse((self.work / 'socf').exists())
        self.assertEqual(socf.read_bytes(), original)
        prompt = argument_analysis_request('rb', self.work / 'argument-analysis-manifest.json', tuple(payload['filings']))
        self.assertIn('aob/manifest.json', prompt)
        self.assertIn('rb/manifest.json', prompt)
        self.assertIn('"use": "comparison"', prompt)
        self.assertIn('"use": "target"', prompt)
        self.assertFalse(payload['record']['bundle_available'])

    def test_missing_wrong_case_role_and_opposition_without_context(self):
        self.filing('D234567_AOB_Final.pdf', 'AOB', 'D234567')
        self.filing('MTD.pdf', 'MTD')
        pdf(self.root / 'RB.pdf', ['B123456', "Appellant's Reply to Respondent's Brief"])
        with self.assertRaisesRegex(analysis.AnalysisError, r'(?s)opening brief.*different appeal'):
            analysis.discover(self.case, 'aob', self.work)
        found = analysis.discover(self.case, 'motion', self.work)
        self.assertEqual(list(found.choices), ['motion'])
        self.assertNotIn('aob', found.choices)
        self.filing('B123456_AOB_Filed.pdf', 'AOB')
        with self.assertRaisesRegex(analysis.AnalysisError, 'respondent’s brief'):
            analysis.discover(self.case, 'rb', self.work)

    def test_same_rank_nonduplicates_require_a_choice_and_records_are_confined(self):
        self.filing('subfolder/B123456_AOB_1.pdf', 'AOB')
        self.filing('subfolder/B123456_AOB_2.pdf', 'AOB', text='Different filing on the same appeal.')
        bundle = self.root / '0_record/case_bundle'
        pages = bundle / 'text_pages'
        pages.mkdir(parents=True)
        (bundle / 'artifacts').mkdir()
        (bundle / 'manifest.json').write_text(json.dumps({'files': {'toc': '../../toc.txt'}}))
        (self.root / 'toc.txt').write_text('OUTSIDE')
        (bundle / 'config.json').write_text('DO NOT COPY')
        (bundle / 'artifacts/toc.txt').symlink_to(self.root / 'toc.txt')
        for page in range(1, 7):
            (pages / f'{page:04d}.txt').write_text(f'Existing synthetic page {page}.')
        (pages / '0007.txt').symlink_to(self.root / 'toc.txt')
        rows = [('RT 3', 'selected'), ('RT 4', 'ambiguous'), ('CT 6', 'selected'), ('CT 6', 'selected'),
                ('CT 7', 'missing'), ('CT 8', 'selected'), ('RT 12', 'selected')]
        (bundle / 'artifacts/transcript_page_numbers.json').write_text(json.dumps({'schema_version': 2, 'entries': [
            {'file_name': f'{i:04d}.txt', 'citation_label': label, 'status': status, 'confidence': 'low' if i == 6 else 'high'}
            for i, (label, status) in enumerate(rows, 1)]}))
        found = analysis.discover(self.case, 'aob', self.work)
        self.assertEqual([f.path.as_posix() for f in found.choices['aob']], ['subfolder/B123456_AOB_1.pdf', 'subfolder/B123456_AOB_2.pdf'])
        manifest = analysis.stage_evidence(self.case, found, {'aob': found.choices['aob'][1]}, self.work)
        record = json.loads(manifest.manifest.read_text())['record']
        self.assertEqual(record['page_count'], 6)
        self.assertEqual(record['unmapped_or_ambiguous_pages'], 6)
        self.assertEqual(record['omitted_text_pages'], 1)
        self.assertNotIn('toc', record['sources'])
        self.assertEqual((self.work / 'record/selected_page_map/part-0001.txt').read_text(), 'RT 3\ttext_pages/0001.txt\n')
        self.assertFalse(list(self.work.rglob('config.json')))

    def test_scan_requires_searchable_copy_without_local_ocr(self):
        source = pdf(self.root / 'B123456_AOB_Final.pdf', [])
        def ocr(staged):
            self.assertNotEqual(staged, source)
            self.assertEqual(staged.read_bytes(), source.read_bytes())
            raise analysis.AnalysisError('Provide a searchable PDF copy.')
        with patch.object(analysis, '_scanned_sheets', return_value={0}), patch.object(analysis, '_local_ocr', side_effect=ocr):
            with self.assertRaisesRegex(analysis.AnalysisError, 'searchable PDF copy'):
                analysis.discover(self.case, 'aob', self.work, allow_ocr=True)
        self.assertEqual(list(self.work.iterdir()), [])
        self.assertFalse(source.with_suffix('.txt').exists())

    def test_mixed_ocr_keeps_searchable_sheets_verbatim_and_requires_every_scan(self):
        source = self.filing('B123456_AOB_Final.pdf', 'AOB')
        with patch.object(analysis, '_local_ocr', return_value='lower-quality OCR\fRecovered scan text\f'):
            self.assertEqual(analysis._fill_scanned_sheets(source, 'Native searchable text\f 1\f', {1}),
                             'Native searchable text\fRecovered scan text\f')
        with patch.object(analysis, '_local_ocr', return_value='only one sheet\f'):
            with self.assertRaisesRegex(analysis.AnalysisError, 'searchable PDF copy'):
                analysis._fill_scanned_sheets(source, 'Native text\f\f', {1})

    def motion(self, name, title, *cover_lines, number='B123456'):
        return pdf(self.root / name, ['California Court of Appeal', f'No. {number}', title, *cover_lines],
                   ['The identified party moves this court to grant the stated relief.'])

    def test_unified_catalog_lists_actual_filings_and_derives_method_from_selection(self):
        self.assertEqual(analysis.discover_catalog(self.case, self.work).targets, ())
        rb = self.filing('RB.pdf', 'RB')
        catalog = analysis.discover_catalog(self.case, self.work)
        self.assertEqual([f.path for f in catalog.targets], [rb.relative_to(self.root)])
        with self.assertRaisesRegex(analysis.AnalysisError, 'opening brief for comparison'):
            catalog.selection(catalog.targets[0], None, target_side='own')
        aob = self.filing('B123456_AOB_Final.pdf', 'AOB')
        shutil.copyfile(aob, aob.with_name('B123456_AOB_Copy.pdf'))
        motion = self.motion('Filing.pdf', 'Motion for Judicial Notice', 'Attorney for Alpha, Appellant')
        self.motion('Wrong appeal.pdf', 'Motion for Judicial Notice', 'Attorney for Alpha, Appellant', number='D222222')
        catalog = analysis.discover_catalog(self.case, self.work)
        self.assertEqual(len(catalog.targets), 3)
        targets = {f.role: f for f in catalog.targets}
        self.assertEqual(set(targets), {'aob', 'rb', 'motion'})
        self.assertEqual(targets['motion'].path, motion.relative_to(self.root))
        self.assertEqual(targets['aob'].sha256, hashlib.sha256(aob.read_bytes()).hexdigest())
        opening = targets['aob']
        self.assertEqual(catalog.contexts_for(targets['rb']), (opening,))
        self.assertEqual(catalog.contexts_for(targets['motion']), (opening,))
        self.assertEqual(catalog.contexts_for(opening), ())
        for role, context in (('rb', opening), ('aob', None), ('motion', None), ('motion', opening)):
            discovery, selected = catalog.selection(targets[role], context, target_side='opposing')
            self.assertEqual(discovery.kind, role)
            self.assertEqual(set(selected), {role} if context is None else {role, 'aob'})
        self.assertEqual(analysis.inspect_filing(self.case, catalog, aob, self.work).role, 'aob')
        self.assertEqual(list(self.work.iterdir()), [])  # Browsing does not stage model evidence.

    def test_spelled_out_opening_brief_in_case_root(self):
        brief = self.filing('B123456_Agency_Appellants_Opening_Brief.pdf', 'AOB')
        self.filing('B123456_Appellants_Opening_Brief_Proof_of_Service.pdf', 'AOB', text='Attachment')
        self.filing('B123456_Appellants_Opening_Brief_Amended_POS.pdf', 'AOB', text='Service')
        self.filing('D234567_Appellants_Opening_Brief.pdf', 'AOB', 'D234567')
        pdf(self.root / 'B123456_Appellants_Opening_Brief_Notice.pdf', ['B123456', 'Notice'])
        catalog = analysis.discover_catalog(self.case, self.work)
        self.assertEqual([f.path for f in catalog.openings], [brief.relative_to(self.root)])
        self.assertEqual(analysis.inspect_filing(self.case, catalog, brief, self.work), catalog.openings[0])
        self.assertEqual(list(analysis.discover(self.case, 'aob', self.work).choices['aob']), list(catalog.openings))

    def test_aob_requires_filename_evidence_and_verified_cover(self):
        # Model a proof of service with an attached brief cover that fooled title-only detection.
        pos = self.filing('B123456_Amended_POS.pdf', 'AOB', text='Synthetic proof of service.')
        pos_with_marker = self.filing('B123456_AOB_Amended_POS.pdf', 'AOB', text='Another proof of service.')
        own = self.filing('B123456_AOB_MyClient.pdf', 'AOB')
        other = pdf(self.root / 'B123456_aob_OtherAppellant.pdf',
                    ['California Court of Appeal', 'B123456', TITLE['AOB'], 'Co-appellant, Appellant'],
                    ['Argument from another party.'])
        unrelated = pdf(self.root / 'B123456_AOB_NotActuallyABrief.pdf',
                        ['California Court of Appeal', 'B123456', 'Proof of Service'])
        self.filing('B123456-AOB-Hyphenated.pdf', 'AOB', text='Missing underscore delimiters.')
        catalog = analysis.discover_catalog(self.case, self.work, allow_ocr=True)
        expected = {p.relative_to(self.root) for p in (own, other)}
        self.assertEqual({f.path for f in catalog.openings}, expected)
        self.assertEqual({f.path for f in analysis.discover(self.case, 'aob', self.work).choices['aob']}, expected)
        for path in (pos, pos_with_marker, unrelated):
            with self.subTest(path=path), self.assertRaises(analysis.AnalysisError):
                analysis.inspect_filing(self.case, catalog, path, self.work)

    def test_explicit_brief_sides_are_bound_to_evidence(self):
        self.filing('B123456_AOB_Opening.pdf', 'AOB')
        self.filing('RB.pdf', 'RB')
        catalog = analysis.discover_catalog(self.case, self.work)
        aob, rb = (next(f for f in catalog.targets if f.role == kind) for kind in ('aob', 'rb'))
        with self.assertRaisesRegex(analysis.AnalysisError, 'whose filing'):
            catalog.selection(aob, None, target_side='')
        for target, context in ((aob, None), (rb, aob)):
            for side, other in (('own', 'opposing'), ('opposing', 'own')):
                with self.subTest(target=target.role, side=side):
                    found, selected = catalog.selection(target, context, target_side=side)
                    workspace = self.work / f'{target.role}-{side}'
                    workspace.mkdir()
                    staged = analysis.stage_evidence(self.case, found, selected, workspace)
                    manifest = json.loads(staged.manifest.read_text())
                    self.assertEqual([f['side'] for f in manifest['filings']], [side, other] if context else [side])
                    self.assertEqual(staged.provenance.target_side, side)
                    prompt = argument_analysis_request(target.role, staged.manifest, staged.filings)
                    self.assertIn(f'"side": "{side}"', prompt)
                    self.assertEqual((workspace / 'rb').exists(), target is rb)

    def test_distinct_motions_ranked_not_eliminated_and_legacy_restricted(self):
        first = self.motion('motions/filed.pdf', "Respondent's Motion to Dismiss Appeal", 'Alpha, Respondent')
        second = self.motion('archive/other.pdf', 'Motion for Judicial Notice', 'Attorney for Beta, Respondent')
        shutil.copyfile(first, first.with_name('filed-copy.pdf'))
        self.filing('B123456_AOB_Verified.pdf', 'AOB')
        found = analysis.discover(self.case, 'motion', self.work)
        one, two = found.choices['motion']
        self.assertEqual((one.filer, two.filer), ('Alpha (respondent)', 'Beta (respondent)'))
        self.assertEqual(two.path, second.relative_to(self.root))
        self.assertEqual(found.choices['aob'][0].filer, 'Fixture Client')
        restricted = analysis.discover(self.case, 'motion', self.work, legacy_dismissal=True)
        self.assertEqual(len(restricted.choices['motion']), 1)
        with self.assertRaisesRegex(analysis.AnalysisError, 'limited to'):
            analysis.inspect_motion(self.case, restricted, second, self.work)
        staged = analysis.stage_evidence(self.case, found, {'motion': two}, self.work, opposing_filer=two.filer)
        self.assertEqual([f['role'] for f in staged.filings], ['motion'])
        self.assertFalse((self.work / 'aob').exists())
        corpus = '\n'.join(p.read_text() for p in self.work.rglob('*') if p.is_file())
        self.assertNotIn('Alpha', corpus)
        self.assertNotIn('Fixture Client', corpus)

    def test_motion_cover_exclusions_and_manual_checks(self):
        excluded = [
            self.motion('caption only.pdf', 'Motion to Dismiss Appeal', 'Alpha, Respondent'),
            self.motion('ambiguous.pdf', "Respondent's Motion to Dismiss Appeal", 'Alpha, Respondent', 'Beta, Respondent'),
            self.motion('notice.pdf', 'Notice of Motion to Dismiss Appeal', 'Attorney for Alpha, Respondent'),
            pdf(self.root / 'notice masquerading.pdf',
                ['California Court of Appeal', 'B123456', 'Notice and Motion to Dismiss Appeal',
                 'Attorney for Alpha, Respondent'], ['The matter is set for hearing on a particular date.']),
            self.motion('reply.pdf', 'Reply in Support of Motion to Dismiss', 'Motion to Dismiss Appeal', 'Attorney for Alpha, Respondent'),
            self.motion('opposition.pdf', 'Opposition to Motion to Dismiss', 'Motion to Dismiss Appeal', 'Attorney for Alpha, Respondent'),
            self.motion('order.pdf', 'Order Granting Motion to Dismiss', 'Motion to Dismiss Appeal', 'Attorney for Alpha, Respondent'),
            self.motion('proof.pdf', 'Proof of Service', 'Motion to Dismiss Appeal', 'Attorney for Alpha, Respondent'),
            self.motion('other appeal.pdf', "Alpha's Motion for Judicial Notice", number='C111111'),
            self.motion('draft motion.pdf', "Alpha's Motion for Judicial Notice"),
            pdf(self.root / 'trial.pdf', ['Superior Court, State of California', 'B123456', "Alpha's Motion for Judicial Notice"]),
        ]
        included = self.motion('unusually named.pdf', 'Notice of Motion and Motion to Dismiss Appeal',
                               'Alpha, Respondent', 'Beta, Respondent', 'Attorney for Beta, Respondent')
        found = analysis.discover(self.case, 'motion', self.work)
        self.assertEqual(len(found.choices['motion']), 1)
        for path in excluded:
            with self.subTest(path=path), self.assertRaises(analysis.AnalysisError):
                analysis.inspect_motion(self.case, found, path, self.work)
        outside = pdf(self.root.parent / 'outside.pdf', ['Court of Appeal', 'B123456', "Alpha's Motion for Judicial Notice"])
        link = self.root / 'linked.pdf'
        link.symlink_to(outside)
        for path in (outside, link, self.root / '..' / outside.name):
            with self.assertRaises(analysis.AnalysisError):
                analysis.inspect_motion(self.case, found, path, self.work)
        candidate = analysis.inspect_motion(self.case, found, included, self.work)
        self.assertEqual(candidate.filer, 'Beta (respondent)')
        found = found.with_motion(candidate)
        original = included.read_bytes()
        included.unlink()
        included.write_bytes(original)  # even a byte-identical replacement is not the selection
        with self.assertRaisesRegex(analysis.AnalysisError, 'changed or was replaced'):
            analysis.stage_evidence(self.case, found, {'motion': candidate}, self.work, opposing_filer=candidate.filer)
        self.assertEqual(list(self.work.iterdir()), [])

    def test_unreadable_required_comparison_stops_and_manual_scan_is_opt_in(self):
        self.filing('B123456_AOB_Final.pdf', 'AOB')
        self.filing('RB.pdf', 'RB')
        found = analysis.discover(self.case, 'rb', self.work)
        chosen = {k: v[0] for k, v in found.choices.items()}
        with patch.object(analysis, '_scanned_sheets', side_effect=[set(), {1}]):
            with self.assertRaisesRegex(analysis.AnalysisError, 'opening brief in full'):
                analysis.stage_evidence(self.case, found, chosen, self.work)
        scan = pdf(self.root / 'Unusual.pdf', [], [])
        motion = analysis.discover(self.case, 'motion', self.work)
        with patch.object(analysis, '_scanned_sheets', return_value={0}), patch.object(analysis, '_local_ocr') as ocr:
            with self.assertRaisesRegex(analysis.AnalysisError, 'cover is scanned'):
                analysis.inspect_motion(self.case, motion, scan, self.work)
            ocr.assert_not_called()
        self.assertEqual(list(self.work.iterdir()), [])

    def test_quality_fixture_transport_and_map_confidence(self):
        fixture = json.loads((Path(__file__).parent / 'fixtures/argument_analysis.json').read_text())
        for role in ('aob', 'rb', 'motion'):
            cover = ['California Court of Appeal', 'B123456', TITLE['MTD' if role == 'motion' else role.upper()],
                     'Fixture Client, Appellant', 'Fixture People, Respondent']
            sheets = [[line for paragraph in sheet for line in textwrap.wrap(paragraph, width=86)]
                      for sheet in fixture[role]]
            name = 'B123456_AOB_Final.pdf' if role == 'aob' else f'{role}.pdf'
            pdf(self.root / name, cover, *sheets)
        bundle = self.root / '0_record/case_bundle'
        pages = bundle / 'text_pages'
        pages.mkdir(parents=True)
        (bundle / 'artifacts').mkdir()
        entries = []
        for name, (label, body) in fixture['record'].items():
            (pages / name).write_text(body)
            entries.append(dict(file_name=name, citation_label=label, status='selected', confidence='high'))
        for i, (label, confidence, method) in enumerate([
            ('1ART 8', 'medium', 'sequence'), ('SCT 32', 'manual', 'manual_audit'),
            ('RT 31', '', 'sequence'), ('CT 9', 'unknown', 'manual_audit'), ('CT 10', 'manual', 'sequence'),
            ('CT 11', 'low', 'image_review'), ('3SRT 12', 'high', 'sequence'), ('RT 60', 'high', 'sequence'),
        ], 100):
            name = f'{i:04d}.txt'
            (pages / name).write_text('Synthetic page.')
            entries.append(dict(file_name=name, citation_label=label, status='selected', confidence=confidence, method=method))
        entries.append({**entries[-1], 'citation_label': 'RT 61'})  # duplicate physical file
        (bundle / 'artifacts/transcript_page_numbers.json').write_text(json.dumps({'schema_version': 2, 'entries': entries}))
        (bundle / 'artifacts/toc.txt').write_text('Hearing on proffer — RT 16 to RT 18')
        found = analysis.discover(self.case, 'rb', self.work)
        staged = analysis.stage_evidence(self.case, found, {role: options[0] for role, options in found.choices.items()}, self.work)
        record = json.loads(staged.manifest.read_text())['record']
        self.assertEqual(record['page_map_status'], 'usable')
        self.assertEqual(record['mapped_pages'], 8)
        self.assertEqual(record['unmapped_or_ambiguous_pages'], 8)
        index = self.work / record['sources']['selected_page_map']
        rows = (index.parent / 'part-0001.txt').read_text().splitlines()
        mapping = dict(line.split('\t') for line in rows)
        self.assertEqual(set(mapping), {'RT 16', 'RT 17', 'RT 18', 'CRT 12', 'CT 25', '1ART 8', 'SCT 32', '3SRT 12'})
        self.assertIn('Foundation objection', (self.work / 'record' / mapping['RT 17']).read_text())
        rb = (self.work / 'rb/part-0001.txt').read_text()
        for quoted in ('Independently', 'CT 25', 'An alleged later withdrawal', '2RT 55',
                       'No objection was made. (RT 17.)', '99 Cal.9th 200, 206'):
            self.assertIn(quoted, ' '.join(rb.split()))
        self.assertIn('except', fixture['fixture_authorities']['Fixture Limitation']['passage'])
        self.assertEqual(len(fixture['rubric']), 5)
        skill = (Path(__file__).parents[1] / '.pi/skills/argument-analysis/SKILL.md').read_text()
        for clause in ('all** listed parts in index order', 'each material record-dependent premise',
                       'published-case floor', 'alternative grounds', 'weakest opposing argument first',
                       'unnumbered `##` heading that states the flaw', 'narrative prose, not bullets',
                       'split it into two or more short paragraphs under the same heading',
                       'weave in the supporting legal authority and verified pinpoint',
                       'Do not include an inventory or a section on supported or unresolved arguments',
                       'Do not turn a missing or ambiguously mapped page into a weakness',
                       'If no material weakness was verified', 'Own filing — keep the filing-order review',
                       'No numeric scores', 'recommended concessions', 'draft language'):
            self.assertIn(clause, skill)
        self.assertNotIn('Suggested reply', skill)
        self.assertFalse((self.work / 'motion').exists())

    def test_root_pin_fails_on_replacement_and_symlinks(self):
        alias = self.root.with_name('link')
        alias.symlink_to(self.root, target_is_directory=True)
        for path in (alias, Path('relative'), self.root / '..'):
            with self.assertRaises(analysis.AnalysisError):
                analysis.validate_case_root(path)
        self.root.rename(self.root.with_name('original'))
        self.root.mkdir()
        with self.assertRaisesRegex(analysis.AnalysisError, 'folder changed'):
            analysis.discover(self.case, 'rb', self.work)


class DispatchTests(unittest.TestCase):
    def test_argparse_and_hidden_alias_validate_before_gui_dispatch(self):
        from open_law_lens import cli
        fake_app = Mock(main=Mock(return_value=0))
        for selector, kind in (('--argument-analysis', 'rb'), ('--argument-analysis', 'aob'),
                               ('--argument-analysis', 'motion'), ('--brief-prep', 'reply'),
                               ('--brief-prep', 'respondent'), ('--brief-prep', 'opposition')):
            args = [selector, kind, '--case-dir', '/tmp/B123456 Synthetic']
            with self.subTest(args=args), patch.dict('sys.modules', {'open_law_lens.app': fake_app}):
                self.assertEqual(cli.main(['app', *args]), 0)
                fake_app.main.assert_called_once_with(args)
                fake_app.main.reset_mock()
        for args in (['--argument-analysis', 'rb'], ['--case-dir', '/tmp/case'],
                     ['--argument-analysis', 'rb', '--case-dir', 'relative'],
                     ['--argument-analysis', 'rb', '--case-dir', '/tmp/case', '--open-authority', ''],
                     ['--argument-analysis', 'rb', '--brief-prep', 'reply', '--case-dir', '/tmp/case']):
            stdout = StringIO()
            with self.subTest(args=args), patch.dict('sys.modules', {'open_law_lens.app': fake_app}), \
                    redirect_stdout(stdout), redirect_stderr(StringIO()):
                self.assertEqual(cli.main(['app', *args]), 2)
                fake_app.main.assert_not_called()
                self.assertEqual(stdout.getvalue(), 'argument-analysis: rejected\n')

    def test_diagnostics_and_legacy_selector_contract(self):
        from open_law_lens.diagnostics import RESOURCE_ROOT, RESOURCES
        path = '.pi/skills/argument-analysis/SKILL.md'
        self.assertIn(path, RESOURCES)
        self.assertNotIn('.pi/skills/brief-prep/SKILL.md', RESOURCES)
        self.assertTrue((RESOURCE_ROOT / path).is_file())
        self.assertEqual(analysis.parse_selection(None, 'opposition', '/tmp/case', None), ('motion', '/tmp/case', True))
        self.assertEqual(analysis.parse_selection(None, 'respondent', '/tmp/case', None), ('aob', '/tmp/case', False))
        self.assertEqual(analysis.parse_selection(None, 'reply', '/tmp/case', None), ('rb', '/tmp/case', False))


class SavedPrepTests(unittest.TestCase):
    def test_namespaced_ids_and_research_set_restore(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = JsonCache(root / 'cache')
            library = CaseLibrary(root / 'library.sqlite3')
            library.ensure()
            text = '# Argument About Notice\n*Check the waiver*\n\nSynthetic.'
            plain = cache.save_agent_answer(text)
            self.assertEqual(plain, hashlib.sha256(text.encode()).hexdigest()[:24])
            self.assertNotIn('brief_prep', cache.read_agent_answer(plain))
            profs = [analysis.PrepProvenance('reply', 'B123456'), analysis.PrepProvenance('respondent', 'B123456'),
                     analysis.PrepProvenance('reply', 'A765432')]
            ids = [cache.save_agent_answer(text, prep=profile) for profile in profs]
            reports = [analysis.AnalysisProvenance('motion', 'B123456', key * 64, context)
                       for key, context in [('a', None), ('b', None), ('a', 'c' * 64)]]
            reports.extend(analysis.AnalysisProvenance('rb', 'B123456', 'a' * 64, 'c' * 64, side)
                           for side in ('opposing', 'own'))
            self.assertNotIn('target_side', reports[-2].payload())  # Preserve the historical ID.
            self.assertIn('Opposing filing', reports[-2].label)
            self.assertIn('My filing', reports[-1].label)
            analysis_ids = [cache.save_agent_answer(text, analysis=report, title='Synthetic title', subtitle='Synthetic subtitle')
                            for report in reports]
            self.assertTrue(all(value.startswith('analysis-') for value in analysis_ids))
            self.assertTrue(all(value.startswith('prep-') for value in ids))
            self.assertEqual(len(set([plain, *ids, *analysis_ids])), 9)
            self.assertEqual(cache.save_agent_answer(text, analysis=reports[0]), analysis_ids[0])
            self.assertIsNone(analysis.AnalysisProvenance.from_payload({'kind': 'rb', 'case_number': 'B123456'}))
            cache.set_agent_answer_selected(ids[0], True)
            cache.set_agent_answer_selected(analysis_ids[2], True)
            library.save_research_set('Synthetic', cache)
            cache.clear()
            self.assertEqual(cache.list_agent_answer_entries(), [])
            library.load_research_set_into_cache('Synthetic', cache)
            self.assertTrue(cache.is_agent_answer_selected(ids[0]))
            self.assertTrue(cache.is_agent_answer_selected(analysis_ids[2]))
            self.assertEqual({e['answer_id'] for e in cache.list_agent_answer_entries()}, {plain, *ids, *analysis_ids})
            for answer_id, report in zip(analysis_ids[1:], reports[1:]):
                answer = cache.read_agent_answer(answer_id)
                self.assertEqual((answer['text'], answer['title'], answer['subtitle']),
                                 (text, 'Synthetic title', 'Synthetic subtitle'))
                self.assertEqual(answer['argument_analysis'], report.payload())
                self.assertEqual(analysis.AnalysisProvenance.from_payload(answer['argument_analysis']), report)
            for answer_id, profile in zip(ids, profs):
                self.assertEqual(cache.read_agent_answer(answer_id)['brief_prep'], profile.payload())
                self.assertEqual(cache.read_agent_answer_index()[answer_id]['brief_prep'], profile.payload())
