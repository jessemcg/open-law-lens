"""Offline production-wrapper/SDK/session-transport acceptance; synthetic data only."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from types import SimpleNamespace

from open_law_lens import agent_prompts
from open_law_lens.authority_qa import authority_source

from open_law_lens.agent import extract_latest_pi_final_answer_from_jsonl, PiSessionSnapshotCache
import test_agent_vte_wrapper as wrapper_tests

PROJECT = Path(__file__).resolve().parents[1]


class RunMetricsSDKTests(unittest.TestCase):
    def test_all_workflows_metrics_and_answer_transport_are_passive(self):
        node = shutil.which('node')
        collector = Path(os.environ.get('PI_METRICS_TEST_COLLECTOR', PROJECT.parent / 'PiRunMetrics/run-collector.ts'))
        if not node or not collector.is_file():
            self.skipTest('Installed Node and sibling PiRunMetrics required for offline SDK acceptance')
        helper = wrapper_tests.AgentVteWrapperTests()
        for mode, workflow in [('general', 'law'), ('authority', 'research_cache'), ('brief', 'prior_briefs'),
                               ('appeal', 'assess_argument'), ('general', 'subsequent_treatment'),
                               ('general', 'analyze_rb'), ('general', 'analyze_aob'), ('general', 'analyze_motion')]:
            with self.subTest(workflow=workflow), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                project, workspace, prompt = helper._fixture(root)
                for resource in (PROJECT / '.pi').rglob('*.md'):
                    if resource.name not in {'SKILL.md', 'SYSTEM.md'}:
                        continue
                    target = project / resource.relative_to(PROJECT)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(resource.read_bytes())
                export = SimpleNamespace(text_path=workspace / 'facts.txt',
                    source_copy_path=workspace / 'facts.odt', source_path=Path('/synthetic/facts.odt'),
                    manifest_path=workspace / 'manifest.json', case_dir=workspace / 'authorities', authority_count=2)
                literal = 'CANARY initial {literal} /skill:not-expanded é'
                requests = {
                    'law': agent_prompts.law_request(literal, export, True),
                    'research_cache': agent_prompts.authority_request(
                        literal, authority_source('rule', 'CRC:8.11', 'current', 'Rule 8.11', '', 'Synthetic rule.'),
                        {'manifest_path': workspace / 'manifest.json', 'metadata_path': workspace / 'metadata.json'}),
                    'prior_briefs': agent_prompts.briefs_request(literal, workspace / 'briefs.sqlite3', 7),
                    'assess_argument': agent_prompts.assessment_request(literal, export),
                    'subsequent_treatment': agent_prompts.treatment_request(literal, '42', '10 Cal.App.5th 25'),
                }
                if workflow.startswith('analyze_'):
                    literal = 'CANARY B123456 argument-analysis manifest é.json'
                    kind = workflow.removeprefix('analyze_')
                    filings = ({'use': 'target', 'role': kind, 'side': 'opposing', 'title': 'Private Fixture Filing',
                                'author': 'Private Fixture Filer', 'parts': f'{kind}/manifest.json'},)
                    request = agent_prompts.argument_analysis_request(kind, workspace / literal, filings)
                else:
                    request = requests[workflow]
                prompt.write_text(request)
                executable = root / 'synthetic-pi.mjs'
                shutil.copyfile(PROJECT / 'tests/metrics_sdk_fixture.mjs', executable)
                executable.chmod(0o700)
                env = dict(os.environ, OPEN_LAW_LENS_AGENT_PROMPT_FILE=str(prompt),
                           OPEN_LAW_LENS_AGENT_WORKSPACE=str(workspace), OPEN_LAW_LENS_AGENT_MODE=mode,
                           OPEN_LAW_LENS_AGENT_PROFILE_KEY=workflow, OPEN_LAW_LENS_PROJECT_DIR=str(project),
                           OPEN_LAW_LENS_PI_BIN=str(executable), OPEN_LAW_LENS_PI_NODE_BIN=node,
                           OPEN_LAW_LENS_CLI_BIN='/bin/true',
                           PI_CODING_AGENT_DIR=str(root / 'pi-agent'), PI_RUN_METRICS_COLLECTOR=str(collector))
                env.pop('PI_RUN_METRICS_ROOT', None)
                captures = []
                for variant in ('enabled', 'disabled', 'missing', 'unwritable'):
                    capture = root / f'capture-{variant}.json'
                    env['PI_RUN_METRICS_ROOT'] = str(root / 'archive')
                    env.update(PI_RUN_METRICS_ENABLED='0' if variant == 'disabled' else '1',
                               PI_RUN_METRICS_COLLECTOR=str(root / 'missing.ts') if variant == 'missing' else str(collector),
                               PI_METRICS_TEST_CAPTURE=str(capture))
                    if variant == 'unwritable':
                        env['PI_RUN_METRICS_ROOT'] = '/dev/null/runs'
                    result = subprocess.run(['bash', str(wrapper_tests.WRAPPER)], env=env,
                                            capture_output=True, text=True, timeout=45)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    if variant in {'missing', 'unwritable'}:
                        self.assertIn('Pi run metrics:', result.stderr)
                    data = json.loads(capture.read_text())
                    session_path = Path(data['session_file'])
                    self.assertEqual(extract_latest_pi_final_answer_from_jsonl(session_path), data['answer'])
                    snapshot = PiSessionSnapshotCache().read(session_path)
                    self.assertTrue(snapshot.current_completed)
                    self.assertEqual(snapshot.successful_answer_count, 2)
                    self.assertEqual(snapshot.answer_id, snapshot.response_id)
                    self.assertEqual(snapshot.answer_request_id, snapshot.request_id)
                    data.pop('session_file')
                    # Follow-ups stay in the original session's preloaded workflow,
                    # with no new skill selection or prompt-template expansion.
                    skill_names = {'law': 'law-question', 'research_cache': 'this-authority',
                        'prior_briefs': 'prior-briefs', 'assess_argument': 'case-assessment',
                        'subsequent_treatment': 'subsequent-treatment'}
                    skill = 'argument-analysis' if workflow.startswith('analyze_') else skill_names[workflow]
                    systems = []
                    for context in data['contexts']:
                        # Current Pi normalizes systemPrompt into transcript system
                        # messages before calling a provider; keep older SDK support.
                        text = context.get('systemPrompt', '')
                        if not text:
                            for message in context['messages']:
                                if message['role'] != 'system':
                                    continue
                                content = message.get('content', '')
                                text += content if isinstance(content, str) else ''.join(
                                    block.get('text', '') for block in content)
                                text += ''.join(section for section in message.get('sections', {}).values()
                                                if isinstance(section, str))
                        systems.append(text)
                        self.assertEqual(text.count(f'name: {skill}\n'), 1)
                        self.assertEqual(text.count('name: legal-researcher\n'), int(mode in {'general', 'appeal'}))
                    self.assertEqual(systems[0], systems[-1])
                    self.assertIn(literal, json.dumps(data['contexts'], ensure_ascii=False))
                    captures.append(data)
                for capture in captures[1:]:
                    self.assertEqual(captures[0], capture)
                expected_tools = {'read', 'bash', 'grep', 'find', 'ls'}
                self.assertEqual(set(captures[0]['tools']), expected_tools)
                archive = root / 'archive'
                self.assertFalse((project / '.run-metrics').exists())
                files = list(archive.glob('*/*.jsonl'))
                self.assertEqual(len(files), 2)
                records = []
                for path in files:
                    text = path.read_text()
                    self.assertNotIn('CANARY', text)
                    self.assertNotIn('B123456', text)
                    self.assertNotIn('synthetic.txt', text)
                    self.assertNotIn('Private Fixture Filer', text)
                    self.assertNotIn('Private Fixture Filing', text)
                    start, end = map(json.loads, text.splitlines())
                    self.assertEqual(start['run_id'], end['run_id'])
                    self.assertEqual(end['workflow'], workflow)
                    self.assertEqual(end['app'], 'open-law-lens')
                    self.assertEqual(end['outcome'], 'completed')
                    self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                    self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
                    records.append(end)
                first = next(r for r in records if r['cycles'] == 2)
                self.assertEqual(first['assistant_responses'], 3)
                self.assertEqual(first['usage_total']['input'], 33)
                self.assertEqual(first['tools']['read']['calls'], 1)
                self.assertEqual(first['tools']['read']['result_bytes'], len('CANARY synthetic tool result é'.encode()))
                self.assertEqual({r['cycles'] for r in records}, {1, 2})
                self.assertEqual(archive.stat().st_mode & 0o777, 0o700)


if __name__ == '__main__':
    unittest.main()
