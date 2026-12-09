"""Assembled research contracts; no real settings, network, desktop, or models."""
from pathlib import Path
import unittest

from open_law_lens.cli_commands import CLI_COMMANDS
from test_workflow_skills import assembled

PROJECT = Path(__file__).resolve().parents[1]


class ResearchExecutionContractTests(unittest.TestCase):
    def test_assembled_bounds_without_weakening_routes(self):
        for workflow in ('law', 'assess_argument', 'subsequent_treatment',
                         'analyze_rb', 'analyze_aob', 'analyze_motion'):
            text = ' '.join(assembled(workflow).split())
            for phrase in (
                'timeout: 180', 'limits recovery to 120 seconds', '--baseline-only',
                'complete JSON stdout and separate stderr', 'one attempt across corroborated citation',
                'final `official_recovery` status', 'Zero phrase matches is not zero opinion text',
                'suspend further Scholar attempts for this run', 'not semantic question answering',
                'query_accounting', 'pinpoint_status', 'resolved_input', 'identifier',
                'Never use Computer Use', 'mandatory enactment-plus-case route',
                'at least one leading published California case',
            ):
                self.assertIn(phrase, text)
        treatment = ' '.join(assembled('subsequent_treatment').split())
        self.assertIn('Do not retry network timeouts', treatment)
        self.assertIn('Never use generic web search, Google Scholar', treatment)
        self.assertIn('No general web-search tool is available', treatment)
        shared = (PROJECT / '.pi/skills/legal-researcher/SKILL.md').read_text()
        self.assertNotIn('Run at most two non-paginated', shared)
        self.assertIn("workflow skill's discovery ceiling", ' '.join(shared.split()))

    def test_proposition_search_stops_at_verified_answers_not_general_doctrine(self):
        text = ' '.join(assembled('law').split())
        for phrase in (
            'For a request to locate authority for a proposition, continue within the workflow limits only if '
            'a focused lookup could resolve a material gap',
            'Stop when the inspected sources answer the precise point and another source would only repeat it',
            'A case reciting the general doctrine does not establish the specific proposition',
            'For an ordinary single-issue best-argument request, target one initial discovery search '
            'and up to two distinct gap-driven follow-ups',
            'No case can be verified: disclose the case-law verification gap and confine the answer '
            'to the extracted enactment',
        ):
            self.assertIn(phrase, text)
        treatment = ' '.join(assembled('subsequent_treatment').split())
        self.assertIn('That ceiling supersedes the general discovery allowance above', treatment)

    def test_system_has_no_obsolete_browser_permission(self):
        text = ' '.join((PROJECT / '.pi/SYSTEM.md').read_text().split())
        self.assertIn('No desktop-control tools or browser-recovery bridge', text)
        self.assertNotIn('Desktop-control tools are available', text)
        self.assertIn('save complete Open Law Lens JSON', text)
        self.assertIn('Closed-corpus modes remain closed', text)

    def test_cli_catalog_advertises_bounded_recovery(self):
        command = next(c for c in CLI_COMMANDS if c.name == 'extract-case')
        self.assertIn('--timeout 120 --progress', command.example)
        self.assertIn('not semantic questions', command.description)
        self.assertIn('separate from stderr', command.description)
