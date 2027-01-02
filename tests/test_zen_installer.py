"""The public installer ships the XPI even if the user declines Pi."""
import contextlib
import io
import shutil
import subprocess

from test_source_installer import InstallerSandbox, ROOT, m


class ZenInstallTests(InstallerSandbox):
    def test_install_repair_and_uninstall_do_not_manage_native_binary(self):
        repo = self.fixture_install()
        shutil.copytree(ROOT / 'extensions', repo / 'extensions')
        (repo / 'docs').mkdir()
        shutil.copyfile(ROOT / 'docs/zen-companion.md', repo / 'docs/zen-companion.md')
        subprocess.run(['git', '-C', repo, 'add', 'extensions', 'docs'], check=True)
        subprocess.run(['git', '-C', repo, '-c', 'user.name=Synthetic', '-c', 'user.email=test@example.invalid',
                        'commit', '-qm', 'Companion'], check=True)
        for repair in (False, True):
            self.args.repair = repair
            result, output = self.install_quietly()
            self.assertEqual(result, 0)
            self.assertIn('zen-companion prepare', output)
            for asset in ['extensions/open-law-lens-zen.xpi', 'docs/zen-companion.md']:
                path = self.paths['source'] / asset
                self.assertIn(str(path), output)
                self.assertEqual(path.read_bytes(), (ROOT / asset).read_bytes())
            self.assertFalse(any('computer-use-linux' in str(c) for c in self.calls))
            self.assertFalse((self.paths['tools'] / 'computer-use').exists())
            self.assertNotIn('computer_use_release', self.receipt())
            self.assertFalse(any(c[0] == 'curl' for c in self.calls))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(m.uninstall(self.removal), 0)
