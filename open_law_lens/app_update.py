"""One-shot public installer update action. No work on startup or dialog open."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import threading

from gi.repository import Adw, GLib, Gtk


SOURCE = Path(__file__).resolve().parents[1]
INSTALL_APP = "open-law-lens"
TITLE = "Open Law Lens"
STATE = "open-law-lens/installer"
ENGINE = "open_law_lens_maintenance.py"
FACT_NOTE = "\n\nA fact-pattern file selected for this session will not be restored."


def _read_receipt(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
            or info.st_mode & 0o077 or info.st_size > 1024 * 1024):
        raise ValueError("Unsafe receipt")
    with path.open("rb") as stream:
        data = json.load(stream)
    if not isinstance(data, dict):
        raise ValueError("Invalid receipt")
    return data


class UpdateBackend:
    def __init__(self):
        home = Path.home()
        self.state = Path(os.environ.get("XDG_STATE_HOME") or home / ".local/state") / STATE
        data = Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share")
        self.engine = data / INSTALL_APP / "installer" / ENGINE
        self.command = home / ".local/bin" / INSTALL_APP
        self.environment = home / ".local/share/uv/project-envs" / "OpenLawLens"

    def visibility(self):
        public_launch = os.environ.get("OPEN_LAW_LENS_PUBLIC_LEASE") == str(self.state / "maintenance.lock")
        marker = SOURCE / f".{INSTALL_APP}-install.json"
        if not public_launch and not marker.exists() and not marker.is_symlink():
            return "manual"
        try:
            self.verified()
        except (OSError, ValueError, TypeError, KeyError):
            return "unavailable"
        return "ready"

    def verified(self):
        receipt = _read_receipt(self.state / "receipt.json")
        paths = receipt["paths"]
        binding = _read_receipt(SOURCE / f".{INSTALL_APP}-install.json")
        runtime = _read_receipt(self.environment / f".{INSTALL_APP}-install.json")
        maintenance = _read_receipt(self.engine.parent / f".{INSTALL_APP}-install.json")
        if (receipt["phase"] != "complete" or paths["source"] != str(SOURCE) or Path(sys.prefix) != self.environment
                or paths["environment"] != str(self.environment) or paths["state"] != str(self.state)
                or paths["maintenance"] != str(self.engine.parent) or paths["command"] != str(self.command)
                or runtime != binding or maintenance != binding or binding["source"] != str(SOURCE)
                or not re.fullmatch(r"[a-f0-9]{32}", str(receipt["installation_id"]))
                or binding["installation_id"] != receipt["installation_id"]):
            raise ValueError("Unbound installation")
        for key, path in (("engine", self.engine), ("command", self.command)):
            if path.resolve() != path:
                raise ValueError("Linked maintenance path")
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                    or info.st_mode & 0o022 or not info.st_mode & 0o100 or info.st_size > 4 * 1024 * 1024):
                raise ValueError("Unowned installer command")
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != receipt["files"][key]:
                    raise ValueError("Installer command changed")

    def argv(self, operation, *args):
        self.verified()
        return ["/usr/bin/python3", "-I", str(self.engine), operation, "--project", str(SOURCE),
                "--prefix", sys.prefix, *args]

    @staticmethod
    def environment_for_worker():
        return {key: value for key, value in os.environ.items() if key in {
            "HOME", "USER", "LOGNAME", "LANG", "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY",
            "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
            "XDG_CACHE_HOME", "XDG_STATE_HOME", "PATH", "PI_CODING_AGENT_DIR",
            "OPEN_LAW_LENS_CONFIG", "OPEN_LAW_LENS_PI_SETTINGS", "OPEN_LAW_LENS_CACHE_DIR",
            "OPEN_LAW_LENS_LIBRARY_DB", "OPEN_LAW_LENS_PRIOR_BRIEFS_DB", "OPEN_LAW_LENS_PRIOR_BRIEFS_DIR"}}

    def check(self):
        result = subprocess.run(self.argv("check"), cwd=self.state, env=self.environment_for_worker(),
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=160, check=False)
        data = json.loads(result.stdout)
        if data.get("status") == "available" and not all(re.fullmatch(r"[0-9a-f]{40}", data[key]) for key in ("base", "target")):
            raise ValueError("Unexpected update response")
        return data

    def prepare(self, offer, channel):
        parent, child = channel
        try:
            command = self.argv("apply", offer["base"], offer["target"], "--socket", str(child.fileno()))
            worker = subprocess.Popen(command, cwd=self.state, env=self.environment_for_worker(),
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                      start_new_session=True, pass_fds=(child.fileno(),))
        finally:
            child.close()
        threading.Thread(target=worker.wait, daemon=True).start()
        with parent.makefile("rb") as output:
            return json.loads(output.readline(16384))


def add_update_row(window, add, main_window, blocked, *, backend=None):
    backend = backend if backend is not None else UpdateBackend()
    action = UpdateAction(window, main_window, blocked, backend, backend.visibility())
    add(action.row)
    return action


class UpdateAction:
    def __init__(self, window, main_window, blocked, backend, visibility):
        self.window = window
        self.main_window = main_window
        self.blocked = blocked
        self.backend = backend
        self.channel = None
        self.dialog = None
        self.busy = False
        self.closed = False
        self.row = Adw.ActionRow(title="App updates", subtitle="Check GitHub for a new version", use_markup=False)
        self.button = Gtk.Button(label="Update", valign=Gtk.Align.CENTER)
        self.button.add_css_class("flat")
        self.row.add_suffix(self.button)
        if visibility != "ready":
            self.button.set_sensitive(False)
            self.row.set_subtitle(
                "In-app updates require the GitHub installer."
                if visibility == "manual" else "Updates unavailable: this public installation could not be verified."
            )
            return
        self.button.connect("clicked", self.check)
        self.row.set_activatable_widget(self.button)
        window.connect("unrealize", self.on_closed)

    def alive(self):
        return not self.closed and self.window.get_visible()

    def on_closed(self, *_):
        self.closed = True
        if self.dialog is not None:
            self.dialog.destroy()
            self.dialog = None
        self.cancel_channel()

    def cancel_channel(self):
        if self.channel is not None:
            try:
                self.channel.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.channel.close()
            self.channel = None

    def status(self, message, *, busy=False):
        if self.alive():
            self.row.set_subtitle(message)
            self.busy = busy
            self.button.set_sensitive(not busy)

    def background(self, task, callback):
        def work():
            try:
                result = task()
            except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
                result = {"status": "error", "message": "Couldn’t verify or prepare the update. Check your connection and try again."}
            GLib.idle_add(callback, result)
        threading.Thread(target=work, daemon=True).start()

    def check(self, *_):
        if self.busy or not self.alive() or not self.button.get_sensitive():
            return
        self.status("Checking…", busy=True)
        self.background(self.backend.check, self.checked)

    def ready(self):
        if not self.alive():
            return False
        reason = self.blocked()
        if reason:
            self.status(reason)
            return False
        return True

    def checked(self, offer):
        if not self.alive():
            return False
        if offer.get("status") != "available":
            self.status(offer.get("message", "Couldn’t check for updates."))
        elif self.ready():
            self.status("An update is available.", busy=True)
            self.dialog = Adw.MessageDialog(transient_for=self.window, heading=f"Update {TITLE}?",
                                            body="The update will be prepared while the app stays open. "
                                                 "When it is ready, the app will close, update, and reopen." + FACT_NOTE)
            self.dialog.add_response("cancel", "Not now")
            self.dialog.add_response("update", "Update and restart")
            self.dialog.set_response_appearance("update", Adw.ResponseAppearance.SUGGESTED)
            self.dialog.set_default_response("cancel")
            self.dialog.set_close_response("cancel")
            self.dialog.connect("response", self.confirmed, offer)
            self.dialog.present()
        return False

    def confirmed(self, dialog, response, offer):
        self.dialog = None
        dialog.destroy()
        if response != "update":
            self.status("Update cancelled.")
        elif self.ready():
            self.status("Preparing the update…", busy=True)
            channel = socket.socketpair()
            self.channel = channel[0]
            # Fetch + locked build checks are bounded in the detached worker.
            self.channel.settimeout(1150)
            self.background(lambda: self.backend.prepare(offer, channel), self.prepared)

    def prepared(self, result):
        if not self.alive() or self.channel is None:
            return False
        if result.get("status") != "ready":
            self.cancel_channel()
            self.status(result.get("message", "Couldn’t prepare the update."))
            return False
        if not self.ready():
            self.cancel_channel()
            return False
        parent = self.main_window()
        application = self.window.get_application()
        if parent is None or application is None or not parent.get_visible():
            self.cancel_channel()
            self.status("The main window is no longer available. Check again after reopening it.")
            return False
        # Normal close handlers run, with no forced quit or discard. Keep the
        # socket alive across the synchronous Settings unrealize signal. Commit
        # only once the last app window has actually accepted closure.
        channel, self.channel = self.channel, None
        application.hold()
        try:
            parent.close()
            if not application.get_windows():
                channel.settimeout(1)
                channel.sendall(b"commit\n")
            else:
                if self.alive():
                    self.status("The app did not close. No update was applied.")
                else:
                    toast = Adw.MessageDialog(transient_for=parent, heading="The app did not close",
                                              body="No update was applied. Open Settings to try again.")
                    toast.add_response("ok", "OK")
                    toast.set_close_response("ok")
                    toast.present()
        except OSError:
            # An expired or dead worker can't update; reopen the original app
            # normally if its windows have already closed.
            if not application.get_windows():
                application.activate()
            else:
                self.status("The updater stopped. No update was applied.")
        finally:
            channel.close()
            application.release()
        return False


def settings_draft(window):
    session = getattr(window, "_session", None)
    return bool(session and (session.closed or session.dialog is not None or session.snapshot() != session.baseline))
