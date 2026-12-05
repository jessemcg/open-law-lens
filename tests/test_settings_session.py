"""Native close-veto ownership, parent teardown, and accepted literal baseline."""
import time
import unittest
from types import SimpleNamespace
from open_law_lens.settings_session import SettingsSession, close_settings_before_parent
from gi.repository import Adw, GLib, Gtk


def drain():
    end = time.monotonic() + .1
    while time.monotonic() < end:
        while GLib.MainContext.default().pending():
            GLib.MainContext.default().iteration(False)
        time.sleep(.005)


class SettingsSessionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not Gtk.init_check():
            raise unittest.SkipTest("GTK display unavailable")
        Adw.init()
        cls.app = Adw.Application(application_id="org.synthetic.OpenLawLens.SettingsSessionTests")
        cls.app.register(None)

    def setUp(self):
        self.state = [" literal α\t{{placeholder}}\n"]
        self.w = Adw.ApplicationWindow(application=self.app)
        self.w._session = SettingsSession(self.w, lambda: tuple(self.state))
        self.w.connect("close-request", self.w._session.close_request)
        self.owner = SimpleNamespace(window=self.w)
        def accepted(_window):
            self.owner.window = None
            return False
        self.w.connect_after("close-request", accepted)
        pass
        self.w.present()
        drain()

    def tearDown(self):
        if self.w._session.dialog:
            self.w._session.dialog.response("keep")
        self.w.set_focus(None)
        drain()
        self.w.destroy()
        drain()

    def test_parent_close_veto_keeps_owner_until_clean_close(self):
        baseline = self.w._session.baseline
        self.state.append("unsaved")
        self.assertTrue(close_settings_before_parent(self.app))
        self.assertIs(self.owner.window, self.w)
        self.assertFalse(self.w._session.closed)
        dialog = self.w._session.dialog
        self.assertTrue(dialog.has_response("keep"))
        self.assertTrue(dialog.has_response("discard"))
        self.assertFalse(dialog.has_response("save"))
        dialog.response("keep")
        self.assertEqual(self.w._session.baseline, baseline)
        self.assertTrue(self.w.get_visible())
        self.w._session.accept()
        self.assertFalse(close_settings_before_parent(self.app))
        self.assertIsNone(self.owner.window)
        self.assertTrue(self.w._session.closed)

    def test_discard_never_saves_and_does_not_revert_previous_accept(self):
        self.state.append("saved revision")
        self.w._session.accept()
        accepted = self.w._session.baseline
        self.state.append("later unsaved change")
        self.w.close()
        self.assertIs(self.owner.window, self.w)
        self.w._session.dialog.response("discard")
        self.assertFalse(self.w.get_visible())
        self.assertIsNone(self.owner.window)
        self.assertEqual(self.w._session.baseline, accepted)

    def test_update_check_is_not_a_settings_save_and_respects_dirty_busy_and_cancel(self):
        from open_law_lens.app_update import add_update_row
        from unittest.mock import Mock

        self.w.present()
        backend = Mock()
        backend.visibility.return_value = "ready"
        block = Mock(return_value=None)
        action = add_update_row(self.w, lambda _row: None, lambda: None, block, backend=backend)
        backend.check.assert_not_called()
        scheduled = []
        action.background = lambda task, done: scheduled.append((task, done))
        action.check()
        action.check()
        self.assertEqual(len(scheduled), 1)
        self.assertEqual(action.row.get_subtitle(), "Checking…")
        task, complete = scheduled.pop()
        self.assertEqual(task, backend.check)
        complete({"status": "current", "message": "You’re up to date."})
        self.assertTrue(self.w.get_visible())
        self.assertTrue(action.button.get_sensitive())
        self.assertEqual(action.row.get_subtitle(), "You’re up to date.")
        block.assert_not_called()
        action.check()
        scheduled.pop()[1]({"status": "error", "message": "Offline."})
        self.assertEqual(action.row.get_subtitle(), "Offline.")
        self.assertTrue(self.w.get_visible())
        offer = {"status": "available", "base": "a" * 40, "target": "b" * 40}
        block.return_value = "Finish the draft."
        action.checked(offer)
        self.assertEqual(action.row.get_subtitle(), "Finish the draft.")
        self.assertIsNone(action.dialog)
        block.return_value = None
        action.checked(offer)
        dialog = action.dialog
        self.assertEqual(dialog.get_default_response(), "cancel")
        dialog.response("cancel")
        self.assertEqual(action.row.get_subtitle(), "Update cancelled.")
        self.assertTrue(self.w.get_visible())
        action.checked(offer)
        block.return_value = "Work started while confirming."
        action.dialog.response("update")
        self.assertEqual(action.row.get_subtitle(), "Work started while confirming.")
        backend.prepare.assert_not_called()
        action.check()
        action.on_closed()
        scheduled.pop()[1](offer)
        self.assertIsNone(action.dialog)

    def test_prepared_update_cannot_commit_when_parent_vetoes_close(self):
        import socket
        from unittest.mock import Mock
        from open_law_lens.app_update import add_update_row

        self.w.present()
        parent = Adw.ApplicationWindow(application=self.app)
        parent.connect("close-request", lambda *_: True)
        parent.present()
        self.addCleanup(parent.destroy)
        backend = Mock()
        backend.visibility.return_value = "ready"
        action = add_update_row(self.w, lambda _row: None, lambda: parent, lambda: None, backend=backend)
        action.channel, peer = socket.socketpair()
        self.addCleanup(peer.close)
        peer.settimeout(1)
        action.prepared({"status": "ready"})
        self.assertEqual(peer.recv(16), b"")
        self.assertTrue(parent.get_visible())
        self.assertTrue(self.w.get_visible())
        self.assertIn("No update was applied.", action.row.get_subtitle())
