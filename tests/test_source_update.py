"""Public update lifecycle with a local origin and disposable HOME/XDG roots."""
import argparse
from contextlib import redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
ENGINE = "open_law_lens_maintenance.py"
APP = "open-law-lens"
SPEC = importlib.util.spec_from_file_location("app_maintenance", ROOT / "scripts" / ENGINE)
m = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(m)


def git(cwd, *argv):
    return subprocess.check_output(["/usr/bin/git", "-C", cwd, *argv], stderr=subprocess.DEVNULL).decode().strip()


class UpdateLifecycle(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="update-fixture-")))
        home = self.temp / "home space"
        home.mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ, {"HOME": str(home), **{
            f"XDG_{kind}_HOME": str(home / kind.lower()) for kind in ("STATE", "DATA", "CONFIG", "CACHE")}}))
        self.remote = self.temp / "official"
        self.remote.mkdir()
        git(self.remote, "init", "-q", "-b", "main", "--template=")
        self.enterContext(patch.object(m, "REPOSITORY", str(self.remote)))
        self.paths = m.layout(home / "custom checkout")
        self.source = self.paths["source"]
        self.state = self.paths["state"]
        self.receipt = self.state / "receipt.json"
        self.contract = self.paths["environment"] / f"{APP}-env.json"
        self.data = dict(schema=m.SCHEMA, installation_id="a" * 32, phase="complete", source_ref="main",
                         created=["source", "environment", "python", "cache", "tools", "maintenance"],
                         paths={key: str(value) for key, value in self.paths.items()}, files={},
                         tool_versions={}, package_family="apt", config_created=False)
        shutil.copytree(ROOT / "scripts/desktop", self.remote / "scripts/desktop")
        shutil.copyfile(ROOT / "scripts" / ENGINE, self.remote / "scripts" / ENGINE)
        shutil.copyfile(ROOT / "scripts/open-law-lens.desktop.in", self.remote / "scripts/open-law-lens.desktop.in")
        for name in ('open-law-lens-icon.svg', 'open-law-lens-icon-symbolic.svg', 'open-law-lens-icon.png'):
            shutil.copyfile(ROOT / name, self.remote / name)
        (self.remote / "pyproject.toml").write_text("synthetic project\n")
        (self.remote / "uv.lock").write_text("first locked bytes\n")
        (self.remote / ".gitignore").write_text(".pi/settings.json\nlocal-*\n")
        self.base = self.commit()
        git(self.temp, "clone", "-q", str(self.remote), str(self.source))
        git(self.source, "switch", "-c", m.UPDATE_BRANCH, "origin/main")
        self.data["source_revision"] = self.base
        self.data["dependency_fingerprint"] = m.fingerprint(self.source)
        for key in self.data["created"]:
            path = self.paths[key]; path.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.chmod(0o700)
            m.marker(path, self.data["installation_id"], self.source)
        m.atomic_json(self.contract, {"schema": 1, "source": str(self.source), "dev": False,
                                     "fingerprint": self.data["dependency_fingerprint"]})
        for key, (content, mode) in m.update_payload(self.paths, self.data, self.source).items():
            target = self.paths["maintenance"] / ENGINE if key == "engine" else self.paths[key]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"# legacy engine\n" if key == "engine" else content)
            target.chmod(mode)
            self.data["files"][key] = m.digest(target)
        m.atomic_json(self.receipt, self.data)
        self.sentinels = [self.source / ".pi/settings.json", self.source / "local-ignore/document.txt"] + [
            home / "private" / name for name in ("settings.json", "game", "profile", "case", "library", "research", "credential")]
        for i, path in enumerate(self.sentinels):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(f"private fixture {i}\n".encode())
        self.enterContext(patch.object(m, "verify_environment", side_effect=lambda *_: m.private_json(self.contract)))
        self.enterContext(patch.object(m, "active_processes", return_value=[]))
        self.enterContext(patch.object(m, "refresh_caches"))
        self.native = self.enterContext(patch.object(m, "update_smoke"))
        self.enterContext(patch.object(m, "update_uv", return_value=Path("/fake/uv")))
        self.probe = m.update_probe
        self.sync = self.enterContext(patch.object(m, "update_sync"))
        self.enterContext(patch.object(m, "update_interpreter", return_value=self.paths["python"] / "bin/python"))
        self.enterContext(patch.object(m, "update_probe", wraps=m.update_probe, side_effect=lambda argv, **kw: None if "--record" in argv else self.probe(argv, **kw)))

    def commit(self):
        git(self.remote, "add", "-A")
        git(self.remote, "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid", "commit", "-m", "Fixture")
        return git(self.remote, "rev-parse", "HEAD")

    def update(self, action, base=None, target=None):
        output = io.StringIO()
        with redirect_stdout(output):
            code = m.source_update(argparse.Namespace(action=action, base=base, target=target,
                                                      project=None, prefix=None, socket=None))
        return code, json.loads(output.getvalue())

    def version(self, dependency=False, collision=False):
        (self.remote / "new.py").write_text("# new version\n")
        if dependency:
            (self.remote / "uv.lock").write_text("updated locked bytes\n")
        if collision:
            path = self.remote / ".pi/settings.json"
            path.parent.mkdir(exist_ok=True)
            path.write_text("Not the user’s file.\n")
            git(self.remote, "add", "-f", ".pi/settings.json")
        return self.commit()

    def assertPrivateBytes(self):
        for i, path in enumerate(self.sentinels):
            self.assertEqual(path.read_bytes(), f"private fixture {i}\n".encode())

    def test_check_while_leased_then_bootstrap_updates_legacy_install(self):
        with m.lock(self.state, shared=True):
            self.assertEqual(self.update("check")[1]["status"], "current")
            target = self.version()
            self.assertEqual(self.update("check")[1], {"status": "available", "base": self.base, "target": target})
            self.assertEqual(self.update("apply", self.base, target)[0], 1)
        self.assertEqual(git(self.source, "rev-parse", "HEAD"), self.base)
        self.assertEqual(m.private_json(self.receipt), self.data)
        self.assertEqual(self.update("bootstrap-update")[1]["status"], "updated")
        self.assertEqual(git(self.source, "rev-parse", "HEAD"), target)
        self.assertEqual(git(self.source, "rev-parse", "origin/main"), target)
        self.assertEqual(git(self.source, "branch", "--show-current"), m.UPDATE_BRANCH)
        applied = m.private_json(self.receipt)
        self.assertEqual(applied["source_revision"], target)
        self.assertNotEqual(applied["files"]["engine"], self.data["files"]["engine"])
        self.assertTrue(all(m.update_owned(self.paths, key) == applied["files"][key] for key in m.UPDATE_FILES))
        self.sync.assert_not_called()
        self.assertEqual(self.update("check")[1]["status"], "current")
        self.assertPrivateBytes()

    def test_dependency_change_stages_and_then_syncs_original_offline(self):
        target = self.version(dependency=True)
        self.assertEqual(self.update("apply", self.base, target)[1]["status"], "updated")
        staged, live = self.sync.call_args_list
        self.assertNotEqual(staged.args[2], self.paths["environment"])
        self.assertNotEqual(staged.args[1], self.source)
        self.assertFalse(staged.kwargs["offline"])
        self.assertEqual(live.args[1:3], (self.source, self.paths["environment"]))
        self.assertTrue(live.kwargs["offline"])
        self.assertEqual(staged.args[3], False)
        self.assertEqual(m.private_json(self.contract)["fingerprint"], m.fingerprint(self.source))
        self.assertFalse((self.source / ".venv").exists())
        self.assertEqual((self.source / "uv.lock").read_bytes(), (self.remote / "uv.lock").read_bytes())
        self.assertPrivateBytes()

    def test_ignored_collision_blocks_without_disclosing_filename(self):
        self.version(collision=True)
        code, result = self.update("check")
        self.assertEqual(code, 1)
        self.assertIn("overwrite", result["message"])
        self.assertNotIn("settings.json", result["message"])
        self.assertEqual(git(self.source, "rev-parse", "HEAD"), self.base)
        self.assertPrivateBytes()

    def test_local_edit_untracked_origin_pin_and_tampering(self):
        self.version()
        lockfile = self.source / "uv.lock"
        original = lockfile.read_bytes()
        lockfile.write_bytes(b"edit")
        self.assertIn("edited", self.update("check")[1]["message"])
        lockfile.write_bytes(original)
        extra = self.source / "untracked"; extra.touch()
        self.assertIn("untracked", self.update("check")[1]["message"])
        extra.unlink()
        git(self.source, "remote", "set-url", "origin", str(self.temp / "fork"))
        self.assertIn("official origin", self.update("check")[1]["message"])
        git(self.source, "remote", "set-url", "origin", str(self.remote))
        m.atomic_json(self.receipt, {**self.data, "source_ref": self.base})
        self.assertIn("pinned", self.update("check")[1]["message"])
        m.atomic_json(self.receipt, self.data)
        self.paths["command"].write_text("# foreign\n")
        self.assertIn("modified", self.update("check")[1]["message"])
        self.assertPrivateBytes()

    def test_offline_and_detached_and_changed_approval(self):
        target = self.version()
        self.remote.rename(self.temp / "offline")
        self.assertIn("Check your connection", self.update("check")[1]["message"])
        (self.temp / "offline").rename(self.remote)
        git(self.source, "checkout", "--detach", self.base)
        self.assertIn("branch", self.update("check")[1]["message"])
        git(self.source, "switch", m.UPDATE_BRANCH)
        (self.remote / "more.py").write_text("# newer version\n"); self.commit()
        self.assertIn("changed", self.update("apply", self.base, target)[1]["message"])
        self.assertFalse((self.state / m.UPDATE_JOURNAL).exists())
        self.assertPrivateBytes()

    def test_recovery_refuses_unexpected_edit_and_resumes_approved_target(self):
        target = self.version(dependency=True)
        with patch.object(m, "update_sync", side_effect=[None, m.MaintenanceError("interrupted")]):
            self.assertIn("resume-update", self.update("apply", self.base, target)[1]["message"])
        self.assertEqual(m.private_json(self.receipt), self.data)
        self.assertEqual(git(self.source, "rev-parse", "HEAD"), target)
        self.assertEqual(m.private_json(self.state / m.UPDATE_JOURNAL)["phase"], "runtime")
        with self.assertRaisesRegex(m.MaintenanceError, "resume-update"):
            m.run_environment(argparse.Namespace(operation="run", project=str(self.source), arguments=[APP]))
        with self.assertRaisesRegex(m.MaintenanceError, "resume-update"):
            m.uninstall(argparse.Namespace(dry_run=True, purge=False, cleanup_packages=False, cleanup_pi=False))
        entry = self.source / "new.py"
        text = entry.read_bytes(); entry.write_bytes(b"local edits")
        self.assertEqual(self.update("resume-update")[0], 1)
        self.assertEqual(entry.read_bytes(), b"local edits")
        entry.write_bytes(text)
        (self.remote / "more.py").write_text("# beyond approved\n"); self.commit()
        self.assertEqual(self.update("resume-update")[1]["status"], "updated")
        self.assertEqual(git(self.source, "rev-parse", "HEAD"), target)
        self.assertFalse((self.state / m.UPDATE_JOURNAL).exists())
        self.assertPrivateBytes()

    def test_recovery_replays_every_journal_boundary(self):
        target = self.version(dependency=True)
        boundaries = iter(("prepared", "engine", "source", "runtime", "integration", "receipt"))
        current = next(boundaries)
        journal = m.update_journal

        def checkpoint(paths, plan, phase):
            nonlocal current
            journal(paths, plan, phase)
            if phase == current:
                current = next(boundaries, None)
                raise m.MaintenanceError("interrupted at " + phase)

        with patch.object(m, "update_journal", side_effect=checkpoint):
            self.assertEqual(self.update("apply", self.base, target)[0], 1)
            while current is not None:
                self.assertEqual(self.update("resume-update")[0], 1)
            self.assertEqual(self.update("resume-update")[1]["status"], "updated")
        self.assertPrivateBytes()


    def test_resume_after_receipt_replacement_before_journal_removal(self):
        target = self.version()
        atomic_json = m.atomic_json

        def crash_after_publication(path, data):
            atomic_json(path, data)
            if path == self.receipt and data["source_revision"] == target:
                raise m.MaintenanceError("interrupted after commit")

        with patch.object(m, "atomic_json", side_effect=crash_after_publication):
            self.assertEqual(self.update("apply", self.base, target)[0], 1)
        self.assertEqual(m.private_json(self.receipt)["source_revision"], target)
        self.assertTrue((self.state / m.UPDATE_JOURNAL).exists())
        self.assertEqual(self.update("resume-update")[1]["status"], "updated")
        self.assertPrivateBytes()

    def test_installed_launcher_holds_shared_lease_across_exec_and_uninstalls_after_update(self):
        import select

        target = self.version()
        self.assertEqual(self.update("apply", self.base, target)[1]["status"], "updated")
        executable = self.paths["environment"] / "bin" / APP
        executable.parent.mkdir(mode=0o700)
        executable.write_text('#!/bin/sh\nprintf "%s\\n" "$*"\nread last || :\n')
        executable.chmod(0o755)
        # The launch verification shim substitutes only Python/native checks;
        # the real receipt, command resolution, lease and execve path run.
        code = """
import argparse, importlib.util, sys
spec = importlib.util.spec_from_file_location('installed', sys.argv[1]); engine = importlib.util.module_from_spec(spec)
spec.loader.exec_module(engine); engine.verify_environment = lambda *a: None
engine.run_environment(argparse.Namespace(project=None, operation='run', arguments=sys.argv[2:]))
"""
        engine = self.paths["maintenance"] / ENGINE
        with subprocess.Popen(["/usr/bin/python3", "-I", "-c", code, str(engine), APP, "fixture"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=self.temp) as process:
            try:
                self.assertTrue(select.select([process.stdout], [], [], 5)[0])
                self.assertEqual(process.stdout.readline(), b"fixture\n")
                with self.assertRaises(m.MaintenanceError), m.lock(self.state):
                    self.fail("launch lost its lease at execve")
                with m.lock(self.state, shared=True):
                    self.assertEqual(self.update("check")[1]["status"], "current")
            finally:
                process.stdin.close()
            self.assertEqual(process.wait(timeout=5), 0)
        with patch.object(m, "approve"), redirect_stdout(io.StringIO()):
            self.assertEqual(m.uninstall(argparse.Namespace(dry_run=False, purge=False,
                                                            cleanup_packages=False, cleanup_pi=False)), 0)
        self.assertFalse(self.paths["command"].exists())
        self.assertPrivateBytes()


if __name__ == "__main__":
    unittest.main()
