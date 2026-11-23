"""Isolated GNOME policy, native report readback, and redacted CLI diagnostics."""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from open_law_lens import browser_recovery_setup as setup
from open_law_lens.cli import main
from open_law_lens.computer_use_mcp import doctor_readiness


def report(*reasons):
    return {"status": "unavailable" if reasons else "ready", "reason_codes": list(reasons),
            "missing_packages": [], "next_steps": [], "runtime": {"source": "lens", "version": "0.7.60"}}


class SetupTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name)
        self.extension = self.home / "gnome-shell/extensions" / setup.EXTENSION_ID
        self.other = self.extension.parent / "unrelated-extension"
        self.other.mkdir(parents=True)
        self.other_file = self.other / "custom.js"
        self.other_file.write_text("Leave this alone")
        self.settings = {
            ("get", "disable-user-extensions"): "false",
            ("get", "enabled-extensions"): "['unrelated-extension']",
            ("get", "disabled-extensions"): "@as []",
            ("get", "toolkit-accessibility"): "true",
            ("writable", "enabled-extensions"): "true",
            ("writable", "disabled-extensions"): "true",
            ("writable", "toolkit-accessibility"): "true",
        }
        self.listing = "unrelated-extension"
        self.commands = []
        self.enterContext(patch.object(setup, "_extension_paths", return_value=(self.extension, {self.extension})))
        self.enterContext(patch.object(setup, "local_gnome_wayland", return_value=True))
        self.enterContext(patch.object(setup, "_setting", side_effect=lambda op, schema, key: self.settings.get((op, key))))
        self.enterContext(patch.object(setup, "bounded_command", side_effect=self.command))
        self.enterContext(patch("open_law_lens.computer_use_mcp.resolve_computer_use_command", return_value=["/fake/lens-correct-bin"]))

    def command(self, args, **_):
        self.commands.append(args)
        if args == ["gnome-extensions", "list"]:
            return self.listing
        if args == ["gnome-extensions", "enable", setup.EXTENSION_ID]:
            self.settings[("get", "enabled-extensions")] = repr(["unrelated-extension", setup.EXTENSION_ID])
            return ""
        return None

    def run_setup(self, first, final, native):
        with patch.object(setup, "check", side_effect=[first, final]) as check, patch.object(setup, "native_report", side_effect=native) as invoked:
            value = setup.setup(confirmed=True)
        self.assertEqual(self.other_file.read_text(), "Leave this alone")
        return value, check, invoked

    def test_already_working_skips_all_setup(self):
        value, check, invoked = self.run_setup(report(), {}, AssertionError("not needed"))
        self.assertEqual(value['status'], 'ready')
        check.assert_called_once(); invoked.assert_not_called()
        self.assertFalse(self.commands)

    def test_accessibility_readback_required_even_when_native_exits_zero(self):
        self.settings[("get", "toolkit-accessibility")] = "false"
        value, check, invoked = self.run_setup(report("accessibility_unavailable"), report("accessibility_unavailable"),
                                               [{"accessibility_command": {"ok": True}, "message": "private title"}])
        self.assertEqual(value['status'], 'enable_failed')
        self.assertNotIn('private title', repr(value))
        invoked.assert_called_once_with('/fake/lens-correct-bin', 'setup')
        self.assertEqual(check.call_count, 2)

    def test_accessibility_then_targeting_distinguishes_verified_logout(self):
        self.settings[("get", "toolkit-accessibility")] = "false"
        def native(binary, arg):
            self.assertEqual(binary, '/fake/lens-correct-bin')
            if arg == 'setup':
                self.settings[("get", "toolkit-accessibility")] = "true"
                return {"accessibility_command": {"ok": True}, "requires_target_app_restart": True}
            self.settings[("get", "enabled-extensions")] = repr(["unrelated-extension", setup.EXTENSION_ID])
            return {"enable_command": {"ok": True}, "requires_shell_reload": True, "windows": ["PRIVATE_TITLE"]}
        first = report("accessibility_unavailable", "gnome_targeting_unavailable")
        value, check, invoked = self.run_setup(first, report(), native)
        self.assertEqual(value['status'], 'logout_required')
        self.assertIn('Sign out', value['next_steps'][0]); self.assertIn('Restart', value['next_steps'][-1])
        self.assertNotIn('PRIVATE_TITLE', repr(value)); self.assertEqual(check.call_count, 2)
        self.assertEqual([call.args[1] for call in invoked.call_args_list], ['setup', 'setup-window-targeting'])

    def test_exit_zero_enable_refused_is_not_a_logout_request(self):
        value, _, invoked = self.run_setup(report('gnome_targeting_unavailable'), report('gnome_targeting_unavailable'),
            [{"enable_command": {"ok": False, "detail": "private D-Bus details"}, "requires_shell_reload": True}])
        self.assertEqual(value['status'], 'enable_failed')
        self.assertNotIn('private D-Bus', repr(value)); self.assertNotIn('Sign out', repr(value))
        invoked.assert_called_once_with('/fake/lens-correct-bin', 'setup-window-targeting')

    def test_targeting_success_still_requires_keyboard_and_browser(self):
        def native(*_):
            self.settings[("get", "enabled-extensions")] = repr(["unrelated-extension", setup.EXTENSION_ID])
            return {"enable_command": {"ok": True}, "requires_shell_reload": False}
        value, _, _ = self.run_setup(report('gnome_targeting_unavailable', 'keyboard_unavailable', 'browser_unavailable'),
                                     report('keyboard_unavailable', 'browser_unavailable'), native)
        self.assertEqual(value['status'], 'unavailable')
        self.assertEqual(value['reason_codes'], ['keyboard_unavailable', 'browser_unavailable'])

    def test_global_disable_lock_and_custom_copy_are_not_overridden(self):
        for policy in ('global', 'locked', 'custom'):
            with self.subTest(policy=policy):
                self.settings[("get", "disable-user-extensions")] = 'true' if policy == 'global' else 'false'
                self.settings[("writable", "enabled-extensions")] = 'false' if policy == 'locked' else 'true'
                if policy == 'custom':
                    self.extension.mkdir(); (self.extension / 'extension.js').write_text('original')
                value, _, invoked = self.run_setup(report('gnome_targeting_unavailable'), report('gnome_targeting_unavailable'),
                                                    AssertionError('do not run setup-window-targeting'))
                invoked.assert_not_called()
                self.assertEqual(value['status'], 'existing_extension' if policy == 'custom' else 'enable_failed')
        self.assertEqual((self.extension / 'extension.js').read_text(), 'original')

    def test_registered_disabled_known_user_copy_is_enabled_without_rewrite(self):
        self.extension.mkdir()
        self.listing += '\n' + setup.EXTENSION_ID
        self.settings[("get", "disabled-extensions")] = repr([setup.EXTENSION_ID])
        with patch.object(setup, '_known_user_copy', return_value=True):
            value, _, invoked = self.run_setup(report('gnome_targeting_unavailable'), report(), AssertionError('would overwrite'))
        self.assertEqual(value['status'], 'ready')
        invoked.assert_not_called()
        self.assertEqual(self.commands[-1], ['gnome-extensions', 'enable', setup.EXTENSION_ID])

    def test_non_gnome_does_not_mutate_and_gives_guidance(self):
        with patch.object(setup, 'local_gnome_wayland', return_value=False):
            value, check, invoked = self.run_setup(report('keyboard_unavailable'), {}, AssertionError('no GNOME setup'))
        check.assert_called_once(); invoked.assert_not_called()
        self.assertIn('only for a local GNOME Wayland', repr(value))


class CheckTests(unittest.TestCase):
    def test_redaction_and_strict_exit_status_without_credentials_or_clipboard(self):
        readiness = {key: True for key in ('can_register_mcp_tools', 'can_build_accessibility_tree',
                                           'can_query_windows', 'can_send_development_input')}
        readiness['can_focus_windows'] = False
        readiness['blockers'] = ['/private/path?secret=title']
        client = MagicMock(server_version='0.7.60')
        extension = {'ok': True}
        client.doctor.return_value = {'readiness': readiness, 'windowing': {
            'computer_use_linux_gnome_shell_extension': extension,
        }}
        client.list_windows.return_value = {'windows': [{'title': 'real private title'}]}
        constructor = MagicMock()
        constructor.return_value.__enter__.return_value = client
        env = {'XDG_CURRENT_DESKTOP':'ubuntu:GNOME', 'WAYLAND_DISPLAY':'wayland-12', 'XDG_SESSION_TYPE':'wayland', 'PI_SESSION_ID':'unrelated'}
        with patch.dict(os.environ, env, clear=True), patch.object(setup, 'local_prerequisites', return_value=()), \
             patch.object(setup, 'local_gnome_wayland', return_value=False), patch.object(setup, 'computer_use_source', return_value='override'), \
             patch.object(setup, 'ComputerUseMCPClient', constructor), patch.object(setup, 'native_report') as mutate:
            for focus, extension_active in ((False, True), (True, False), (True, True)):
                readiness['can_focus_windows'] = focus
                extension['ok'] = extension_active
                ready = focus and extension_active
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(main(['setup-browser-recovery', '--check', '--json']), 0 if ready else 1)
                self.assertNotIn('private', out.getvalue()); self.assertNotIn('secret', out.getvalue())
                value = json.loads(out.getvalue())
                self.assertEqual(value['runtime'], {'source': 'override', 'version': '0.7.60'})
                self.assertEqual(value['reason_codes'], [] if ready else ['gnome_targeting_unavailable'])
            mutate.assert_not_called(); client.press_key.assert_not_called(); client.activate_window.assert_not_called()

    def test_gnome_exact_focus_required_even_with_window_listing_and_keyboard(self):
        capabilities = doctor_readiness({'readiness': {
            'can_register_mcp_tools': True, 'can_build_accessibility_tree': True,
            'can_query_windows': True, 'can_focus_windows': False, 'can_send_development_input': True,
        }}, gnome_wayland=True)
        self.assertEqual(capabilities.blockers, ('gnome_targeting_unavailable',))

    def test_missing_packages_confirmed_by_apt_or_dnf_not_by_denied_permission(self):
        for family in ('apt', 'dnf'):
            installed = 'gnome-shell\tinstalled\nat-spi2-core\tinstalled' if family == 'apt' else 'gnome-shell\nat-spi2-core'
            with self.subTest(family=family), patch.object(setup, 'bounded_command', return_value=installed), patch.object(setup.shutil, 'which', return_value=None):
                missing = setup.missing_packages(family, ['accessibility_unavailable', 'gnome_targeting_unavailable', 'keyboard_unavailable', 'clipboard_unavailable'])
                self.assertEqual(set(missing), {'xdg-desktop-portal', 'xdg-desktop-portal-gnome', 'wl-clipboard', 'libglib2.0-bin' if family == 'apt' else 'glib2'})
            with patch.object(setup, 'bounded_command', return_value=None):
                self.assertEqual(setup.missing_packages(family, ['accessibility_unavailable', 'keyboard_unavailable']), [])

    def test_remote_and_x11_are_not_gnome_setup_sessions(self):
        base = {'XDG_CURRENT_DESKTOP': 'GNOME', 'WAYLAND_DISPLAY': 'wayland-1', 'XDG_SESSION_TYPE': 'wayland'}
        for env in (dict(base, SSH_CONNECTION='remote shell'), dict(base, XDG_SESSION_TYPE='x11', DISPLAY=':1'),
                    dict(base, XDG_CURRENT_DESKTOP='KDE'), {}):
            with patch.dict(os.environ, env, clear=True):
                self.assertFalse(setup.local_gnome_wayland())
