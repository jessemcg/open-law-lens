"""Exercise the real launcher and installed CLI against private synthetic state.

The fake Pi invokes CLI children normally; sitecustomize replaces only the
CourtListener transport, browser state machine and clipboard boundaries. The
real lock, resolver, import, SQLite Library, find and export remain in use.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from open_law_lens.browser_recovery import RecoveryLock
from open_law_lens.cache import JsonCache
from open_law_lens.citation_links import cited_case_links
from open_law_lens.client import CourtListenerClient
from open_law_lens.library import CaseLibrary
from open_law_lens.scholar_browser import import_scholar_text

ROOT = Path(__file__).resolve().parents[1]
CITATION = "47 Cal.App.5th 870"
CAPTION = "In re Austin J. (2020) 47 Cal.App.5th 870, 876"
URL = "https://scholar.google.com/scholar_case?case=123456789"
PHRASE = "synthetic fixture passage"
TEXT = f"""{CITATION} (2020)

In re Austin J., a Person Coming Under the Juvenile Court Law.

OPINION

*875 First fixture paragraph for the selected case.

*876 This synthetic fixture passage can be independently verified.

*877 Last fixture paragraph confirms full source delivery.
"""

FIXTURE = '''\
import json
import os
from pathlib import Path

# The fake Pi process is deliberately not patched.
if Path(__import__('sys').argv[0]).name == 'open-law-lens':
    from open_law_lens import scholar_recovery_service as service
    from open_law_lens.browser_recovery import ScholarRecoveryOutcome
    from open_law_lens.client import CourtListenerClient, CourtListenerError
    cfg = json.loads(Path(os.environ['FIXTURE']).read_text())
    def event(*args):
        with open(cfg['log'], 'a') as log:
            log.write(json.dumps(args) + '\\n')
    cluster = {'id': 870, 'case_name': 'In re Austin J.',
               'date_filed': '' if cfg['api'] == 'uncited' else '2020-04-01',
               'precedential_status': 'Unpublished' if cfg['api'] == 'unpublished' else 'Published',
               'citations': [] if cfg['api'] == 'uncited' else [
                   {'volume': 47, 'reporter': 'Cal.App.5th', 'page': 870}],
               'sub_opinions': ['/api/rest/v4/opinions/1/']}
    def request(self, request):
        event('api', request.full_url)
        if 'citation-lookup' in request.full_url:
            if cfg['api'] == 'failure':
                raise CourtListenerError('Synthetic network failure')
            if cfg['api'] == 'miss':
                return [{'status': 404, 'clusters': []}]
            return [{'status': 200, 'clusters': [cluster]}]
        if '/clusters/' in request.full_url:
            return cluster
        if '/opinions/' in request.full_url:
            if cfg['api'] == 'opinion_failure':
                raise CourtListenerError('Synthetic opinion transport failure')
            return {'id': 1, 'plain_text': 'Readable baseline without reporter page markers.'}
        if '/search/' in request.full_url:
            return {'count': 1, 'results': [{'cluster_id': 870, 'caseName': 'In re Austin J.',
                    'citation': ['47 Cal.App.5th 870'], 'court_id': 'calctapp', 'status': 'Published'}]}
        raise AssertionError('Unexpected synthetic request: ' + request.full_url)
    def browser(request, *, timeout, progress, **kwargs):
        event('browser', request.query, timeout)
        if progress:
            progress('Synthetic desktop check', 0)
        if cfg['outcome'] == 'interrupted':
            os._exit(97)
        if cfg['outcome'] == 'copied':
            return ScholarRecoveryOutcome(1, 'copied', request.query, cfg['url'], '',
                                          official_citation=cfg['citation'])
        outcome, stage, reason = cfg['outcome']
        return ScholarRecoveryOutcome(1, outcome, request.query, '', 'Synthetic outcome',
                                      stage=stage, reason_code=reason)
    CourtListenerClient._request_json = request
    CourtListenerClient.fetch_cluster_slip_opinion = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError('No slip'))
    CourtListenerClient.lookup_statute = lambda *args, **kwargs: {'text': 'Synthetic statute.'}
    CourtListenerClient.lookup_rule = lambda *args, **kwargs: {'text': 'Synthetic rule.'}
    from open_law_lens.zen_recovery import CompanionText
    service.run_scholar_recovery = lambda *a, **kw: (browser(*a, **kw), CompanionText(cfg['text']))
    if cfg['readback_failure']:
        service._re_extract_authority = lambda *args: None
'''

FAKE_PI = '''\
import json, os, subprocess
commands = json.loads(os.environ['COMMANDS'])
for args in commands:
    result = subprocess.run([os.environ['OPEN_LAW_LENS_CLI_BIN'], *args], text=True,
                            capture_output=True, timeout=180)
    print(json.dumps([result.returncode, result.stdout, result.stderr]), flush=True)
'''


def installed_cli() -> Path:
    return Path(sys.executable).with_name("open-law-lens")


@unittest.skipUnless(installed_cli().is_file(), "requires the installed same-environment CLI")
class EmbeddedCaseRecoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for name in ("workspace", "runtime", "config", "home", "fixture"):
            (self.root / name).mkdir(mode=0o700)
        self.workspace = self.root / "workspace"
        self.library_path = self.root / "library.sqlite"
        self.cache = self.root / "agent-cache"
        self.log = self.root / "calls"
        self.cfg = dict(log=str(self.log), api="miss", outcome="copied", citation=CITATION,
                        url=URL, text=TEXT, readback_failure=False)
        (self.root / "fixture" / "sitecustomize.py").write_text(FIXTURE)
        self.env = dict(os.environ, HOME=str(self.root / "home"),
                        XDG_RUNTIME_DIR=str(self.root / "runtime"), XDG_CONFIG_HOME=str(self.root / "config"),
                        OPEN_LAW_LENS_CONFIG=str(self.root / "config" / "lens.json"),
                        OPEN_LAW_LENS_CONCORDANCE_FILE=str(self.root / "absent-concordance"),
                        OPEN_LAW_LENS_CACHE_DIR=str(self.cache), OPEN_LAW_LENS_LIBRARY_DB=str(self.library_path),
                        PYTHONPATH=str(self.root / "fixture"), FIXTURE=str(self.root / "fixture.json"),
                        OPEN_LAW_LENS_CASE_RECOVERY="research", PI_RUN_METRICS_ENABLED="0")
        for key in ("COURTLISTENER_TOKEN", "OPEN_LAW_LENS_AGENT_WORKSPACE", "PI_CODING_AGENT",
                    "OPEN_LAW_LENS_PI_NODE_BIN", "OPEN_LAW_LENS_PI_PROVIDER", "OPEN_LAW_LENS_PI_MODEL",
                    "OPEN_LAW_LENS_PI_THINKING", "OPEN_LAW_LENS_PI_SETTINGS"):
            self.env.pop(key, None)
        fake_pi = self.root / "fake-pi"
        fake_pi.write_text(f"#!{sys.executable}\n{FAKE_PI}")
        fake_pi.chmod(0o700)
        prompt = self.root / "prompt"
        prompt.write_text("Synthetic workflow request, no filings or model.")
        self.launch = dict(OPEN_LAW_LENS_AGENT_WORKSPACE=str(self.workspace),
                           OPEN_LAW_LENS_AGENT_PROMPT_FILE=str(prompt), OPEN_LAW_LENS_PROJECT_DIR=str(ROOT),
                           OPEN_LAW_LENS_CLI_BIN=str(installed_cli()), OPEN_LAW_LENS_PI_BIN=str(fake_pi))

    def _configure(self):
        (self.root / "fixture.json").write_text(json.dumps(self.cfg))

    def events(self, kind):
        if not self.log.exists():
            return []
        return [row[1:] for line in self.log.read_text().splitlines() if (row := json.loads(line))[0] == kind]

    def agent(self, *commands, profile="analyze_rb", mode="general", workspace=None):
        self._configure()
        env = dict(self.env, **self.launch)
        env.update(OPEN_LAW_LENS_AGENT_PROFILE_KEY=profile, OPEN_LAW_LENS_AGENT_MODE=mode,
                   COMMANDS=json.dumps(commands))
        if workspace is not None:
            workspace.mkdir(mode=0o700, exist_ok=True)
            env["OPEN_LAW_LENS_AGENT_WORKSPACE"] = str(workspace)
        result = subprocess.run(["bash", str(ROOT / "scripts/open-law-lens-agent-vte.sh")],
                                env=env, text=True, capture_output=True, timeout=35)
        self.assertEqual(result.returncode, 0, result.stderr)
        return [(code, json.loads(stdout) if stdout.strip() else None, stderr)
                for line in result.stdout.splitlines() for code, stdout, stderr in [json.loads(line)]]

    def manual(self, *args):
        self._configure()
        result = subprocess.run([str(installed_cli()), *args], env=self.env, text=True,
                                capture_output=True, timeout=15)
        return result.returncode, json.loads(result.stdout), result.stderr

    def reader(self):
        # Actual GTK reader lookup worker (no widget/input/browser side effects).
        from open_law_lens.app import OpenLawLensWindow

        client = CourtListenerClient(cache=JsonCache(self.root / "reader-cache"),
                                     library=CaseLibrary(self.library_path))
        parent = SimpleNamespace(client=client)
        for name in ("_scholar_lookup_query", "_lookup_context_text", "_lookup_status_text",
                     "_lookup_clusters_for_display", "_format_lookup_statuses"):
            setattr(parent, name, getattr(OpenLawLensWindow, name).__get__(parent))
        link, = cited_case_links(CAPTION)
        with patch.object(CourtListenerClient, "_request_json", side_effect=AssertionError("warm reader used network")):
            result = OpenLawLensWindow._lookup_worker_result(parent, link.lookup_text, link)
        self.assertEqual(result[0], "success")
        self.assertIn("Library", result[3])
        return str(result[2][0]["id"])

    def assert_passage(self, payload):
        self.assertTrue(payload["official_pagination"])
        self.assertEqual(payload["source"], "Library")
        self.assertEqual(payload["source_url"], URL)
        match, = payload["passages"][0]["matches"]
        self.assertEqual((match["start_page"], match["end_page"], match["pinpoint_status"]), ("876", "876", "available"))

    def test_cold_scrutinize_then_warm_reader_and_export(self):
        dest = self.workspace / "export"
        selected, no_phrase, full = self.agent(
            ["extract-case", CAPTION, "--find", PHRASE],
            ["extract-case", "47 Cal. App. 5th 870", "--find", "no such phrase"],
            ["extract-case", CITATION, "--output-dir", str(dest)],
        )
        code, payload, progress = selected
        self.assertEqual(code, 0, payload)
        self.assertIn("Synthetic desktop check", progress)
        self.assertEqual(payload["input"], CAPTION)
        self.assertEqual(payload["resolved_input"], CITATION)
        self.assert_passage(payload)
        self.assertEqual(payload["official_recovery"]["outcome"], "imported")
        self.assertTrue(payload["official_recovery"]["attempted"])
        self.assertEqual(no_phrase[1]["match_count"], 0)
        self.assertGreater(no_phrase[1]["text_length"], 0)
        self.assertEqual(full[0], 0)
        metadata = json.loads((dest / "metadata.json").read_text())
        self.assertEqual(metadata["official_recovery"]["outcome"], "not_needed")
        part_text = "".join(path.read_text() for path in sorted(dest.glob("part-*.txt")))
        self.assertIn("Last fixture paragraph", part_text)
        self.assertEqual(self.manual("extract-case", CITATION)[1]["text"], part_text)
        self.assertEqual(self.reader(), payload["identifier"])
        self.assertEqual(len(self.events("api")), 1)
        self.assertEqual(self.events("browser"), [[CITATION, 120]])

    def test_reader_import_supersedes_stale_agent_miss(self):
        client = CourtListenerClient(cache=JsonCache(self.root / "reader-cache"), library=CaseLibrary(self.library_path))
        client.library.ensure()
        JsonCache(self.cache).write_lookup(CITATION, [{"status": 404, "clusters": []}])
        saved = import_scholar_text(client, citation=CITATION, source_url=URL, clipboard_text=TEXT)
        for code, payload, _ in self.agent(["extract-case", CITATION, "--find", PHRASE],
                                           ["extract", CAPTION, "--refresh"]):
            self.assertEqual(code, 0)
            self.assertEqual(payload["identifier"], saved.cluster_id)
            self.assertEqual(payload["official_recovery"]["outcome"], "not_needed")
            self.assertEqual(payload.get("resolved_input"), CITATION)
        self.assertEqual(self.reader(), saved.cluster_id)
        self.assertEqual(self.events("api") + self.events("browser"), [])

    def test_default_and_boundaries_of_all_real_launcher_profiles(self):
        self.cfg["outcome"] = ["not_found", "search", "no_matching_result"]
        for mode, profile in (("general", "law"), ("appeal", "assess_argument"),
                              ("general", "subsequent_treatment"), ("general", "analyze_rb"),
                              ("general", "analyze_aob"), ("general", "analyze_motion")):
            with self.subTest(profile=profile):
                results = self.agent(["case-search", "Austin"], ["extract-statute", "Welf. & Inst. Code, § 300"],
                                     ["extract", "Cal. Rules of Court, rule 8.1115"],
                                     ["extract-case", CAPTION, "--baseline-only"], ["extract", CAPTION],
                                     ["extract-case", CITATION], profile=profile, mode=mode,
                                     workspace=self.root / profile)
                for code, payload, _ in results[:3]:
                    self.assertEqual(code, 0, payload)
                    self.assertNotIn("official_recovery", payload)
                first, selected, repeated = [result[1]["official_recovery"] for result in results[3:]]
                self.assertEqual(first["reason_code"], "baseline_only")
                self.assertEqual(selected["outcome"], "not_found")
                self.assertTrue(selected["attempted"])
                self.assertFalse(repeated["attempted"])
                self.assertTrue(repeated["previous_attempt"])
        for mode, profile in (("authority", "research_cache"), ("brief", "prior_briefs")):
            plain, explicit = self.agent(["extract-case", CAPTION], ["extract-case", CAPTION, "--recover-official"],
                                         mode=mode, profile=profile)
            self.assertNotIn("official_recovery", plain[1])
            self.assertEqual(explicit[1]["official_recovery"]["reason_code"], "closed_corpus")
        self.assertNotIn("official_recovery", self.manual("extract-case", CAPTION)[1])
        self.assertNotIn("official_recovery", self.manual("extract", CAPTION)[1])
        self.assertEqual(len(self.events("browser")), 6)
        self.assertTrue(self.manual("extract-case", CAPTION, "--recover-official")[1]["official_recovery"]["attempted"])
        self.assertEqual(len(self.events("browser")), 7)

    def test_transport_and_opinion_fetch_failure_recover_without_refetching_cluster(self):
        for scenario in ("failure", "opinion_failure"):
            with self.subTest(scenario=scenario):
                self.cfg["api"] = scenario
                self.library_path = self.root / (scenario + ".sqlite")
                self.env["OPEN_LAW_LENS_LIBRARY_DB"] = str(self.library_path)
                self.env["OPEN_LAW_LENS_CACHE_DIR"] = str(self.root / (scenario + "-cache"))
                result, = self.agent(["extract-case", CAPTION, "--find", PHRASE], workspace=self.root / scenario)
                self.assertEqual(result[0], 0, result[1])
                self.assert_passage(result[1])
        self.assertEqual(len(self.events("browser")), 2)
        self.assertFalse(any("/clusters/" in row[0] for row in self.events("api")))

    def test_blocked_upgrade_preserves_baseline_and_deduplicates_cluster_alias(self):
        self.cfg.update(api="unpaginated", outcome=["blocked", "search", "challenge_captcha"])
        first, second = self.agent(["extract-case", CAPTION, "--find", "Readable baseline"],
                                   ["extract-case", "--cluster-id", "870"])
        for code, payload, _ in (first, second):
            self.assertEqual(code, 0)
            self.assertFalse(payload["official_pagination"])
            self.assertIn("Readable baseline", str(payload))
            self.assertEqual(payload["official_recovery"]["outcome"], "blocked")
        self.assertFalse(second[1]["official_recovery"]["attempted"])
        self.assertTrue(second[1]["official_recovery"]["previous_attempt"])
        self.assertEqual(len(self.events("browser")), 1)
        self.assertEqual(sum("/clusters/" in row[0] for row in self.events("api")), 0)

    def test_invalid_conflicting_and_unpublished_do_not_recover(self):
        self.cfg["api"] = "unpublished"
        args = [CAPTION, "In re Other J. (2020) " + CITATION, "In re Austin J. (2021) " + CITATION,
                CITATION + " and 11 Cal.5th 614", "unrelated text", CITATION + ", 876x"]
        results = self.agent(*(["extract-case", value] for value in args))
        self.assertEqual([row[1]["official_recovery"]["reason_code"] for row in results],
                         ["known_unpublished", "conflicting_identity", "conflicting_identity",
                          "invalid_input", "known_unpublished", "known_unpublished"])
        self.assertEqual(self.events("browser"), [])

    def test_cluster_without_citation_or_trusted_discriminator_skips_browser(self):
        self.cfg["api"] = "uncited"
        result, = self.agent(["extract-case", "--cluster-id", "870"])
        self.assertEqual(result[0], 0)
        self.assertTrue(result[1]["text"])
        self.assertEqual(result[1]["official_recovery"], dict(
            attempted=False, outcome="skipped", stage="identity", reason_code="insufficient_identity",
        ))
        self.assertEqual(self.events("browser"), [])

    def test_busy_is_deferred_then_attempted(self):
        with RecoveryLock(self.env):
            result, = self.agent(["extract-case", CAPTION])
        self.assertEqual(result[1]["official_recovery"], dict(attempted=False, outcome="busy", stage="lock", reason_code="busy"))
        self.assertFalse((self.workspace / ".official-recovery.json").exists())
        result, = self.agent(["extract-case", CITATION])
        self.assertEqual(result[0], 0)
        self.assertEqual(len(self.events("browser")), 1)

    def test_interrupted_claim_stops_run_but_does_not_hide_later_reader_import(self):
        self.cfg["outcome"] = "interrupted"
        interrupted, replay, other = self.agent(["extract-case", CAPTION], ["extract-case", CITATION],
                                                ["extract-case", "11 Cal.5th 614"])
        self.assertEqual(interrupted[0], 97)
        self.assertEqual(replay[1]["official_recovery"]["outcome"], "interrupted")
        self.assertEqual(other[1]["official_recovery"]["reason_code"], "run_recovery_stopped")
        client = CourtListenerClient(cache=JsonCache(self.root / "reader-cache"), library=CaseLibrary(self.library_path))
        import_scholar_text(client, citation=CITATION, source_url=URL, clipboard_text=TEXT)
        result, = self.agent(["extract-case", CAPTION, "--find", PHRASE])
        self.assert_passage(result[1])
        self.assertEqual(len(self.events("browser")), 1)
        record = self.workspace / ".official-recovery.json"
        self.assertEqual(record.stat().st_mode & 0o777, 0o600)
        for secret in (CITATION, PHRASE, URL, "Austin"):
            self.assertNotIn(secret, record.read_text())

    def test_timeout_rejection_unavailable_and_post_save_readback_are_distinct(self):
        for name, expected, reason in (("timeout", "timeout", "page_load_timeout"),
                                       ("unavailable", "unavailable", "runtime_missing"),
                                       ("rejected", "rejected", "validation_rejected"),
                                       ("readback", "saved-but-unverified", "reextract_failed")):
            with self.subTest(name=name):
                outcome = ["failed", "search" if name == "timeout" else "desktop", reason]
                self.cfg.update(outcome=(outcome if name in ("timeout", "unavailable") else "copied"),
                                readback_failure=name == "readback", text="bad clipboard" if name == "rejected" else TEXT)
                workspace = self.root / name
                result, other = self.agent(["extract-case", CAPTION, "--output-dir", str(workspace / "export")],
                                           ["extract-case", "11 Cal.5th 614", "--baseline-only" if name != "unavailable" else "--progress"],
                                           workspace=workspace)
                code, payload, _ = result
                self.assertEqual(code, 1)
                self.assertEqual(payload["export_status"], "failed")
                status = payload["official_recovery"]
                self.assertEqual((status["outcome"], status["reason_code"]), (expected, reason))
                self.assertEqual(status["attempted"], name != "unavailable")
                self.assertFalse((workspace / "export").exists())
                if name == "unavailable":
                    self.assertEqual(other[1]["official_recovery"]["reason_code"], "run_recovery_stopped")
        self.assertEqual(len(self.events("browser")), 4)


if __name__ == "__main__":
    unittest.main()
