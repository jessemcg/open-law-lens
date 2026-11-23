"""The public installer offers only the shared Pi package; no private runtime."""
import contextlib
import io
import json
import subprocess
from unittest.mock import MagicMock, patch

from test_source_installer import InstallerSandbox, m


class PiComputerUseInstallTests(InstallerSandbox):
    def test_install_repair_and_uninstall_do_not_manage_native_binary(self):
        self.fixture_install()
        for repair in (False, True):
            self.args.repair = repair
            self.install_quietly()
            self.assertFalse((self.paths['tools'] / 'computer-use').exists())
            self.assertNotIn('computer_use_release', self.receipt())
            self.assertFalse(any(c[0] == 'curl' for c in self.calls))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(m.uninstall(self.removal), 0)

    def test_package_consent_install_reuse_and_decline(self):
        for accept, present in [(False, True), (True, False), (True, True)]:
            with self.subTest(accept=accept, present=present):
                tty = MagicMock(); tty.__enter__.return_value.isatty.return_value = True
                env = {'PI_CODING_AGENT_DIR': str(self.home / 'agent')}
                report = json.dumps({'missing_packages': []})
                results = [subprocess.CompletedProcess([], code, text) for code, text in
                           [(0, ''), (0 if present else 1, ''), (0, report), (0, '')]]
                with patch.object(m, 'open', return_value=tty, create=True), patch.object(m, 'browser_setup_offer', return_value=accept), patch.object(m, 'discover_pi', return_value=['/fake/pi']), patch.object(m, 'browser_setup_helper', side_effect=results), patch.object(m, 'execute') as run, contextlib.redirect_stdout(io.StringIO()):
                    m.offer_browser_recovery(self.paths, self.data, lambda: None, env)
                if accept and not present:
                    run.assert_called_once_with(['/fake/pi', 'install', 'npm:@agent-sh/computer-use-linux'], env=env, cwd=self.paths['state'])
                else:
                    run.assert_not_called()
                self.assertEqual(self.data['optional_setup']['browser_recovery'], 'ready' if accept else 'skipped')
