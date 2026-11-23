"""Redacted, non-mutating prerequisites shared by Scholar, LegInfo and setup."""
from __future__ import annotations

import os
import shutil
from typing import Mapping

from .computer_use_mcp import ComputerUseMCPClient, ComputerUseMCPError, doctor_readiness, is_gnome_wayland
from .scholar_browser import ScholarBrowserError, resolve_default_https_handler

SETUP_COMMAND = "open-law-lens setup-browser-recovery"
CHECK_COMMAND = SETUP_COMMAND + " --check"
STEPS = {
    "runtime_disabled": "Automated recovery was declined. Run install.sh --repair from the installer checkout and enable Google Scholar recovery.",
    "runtime_missing": "Install the general Pi package: pi install npm:@agent-sh/computer-use-linux.",
    "runtime_incompatible": "Check or update the general Pi Linux Computer Use package, then run open-law-lens setup-browser-recovery --check.",
    "accessibility_unavailable": (f"Desktop accessibility is unavailable. On GNOME Wayland, run {SETUP_COMMAND} in a terminal. "
                                  "On other desktops, check AT-SPI in your session. Restart an already-open browser if its contents are inaccessible."),
    "gnome_targeting_unavailable": f"GNOME cannot focus the browser window. Run {SETUP_COMMAND} in a terminal.",
    "window_targeting_unavailable": "The desktop cannot list and focus exact windows. Check the supported window backend in your local desktop session.",
    "keyboard_unavailable": "Targeted keyboard input is unavailable. Check the desktop input backend (on GNOME Wayland, the Remote Desktop portal).",
    "browser_unavailable": "Choose a working default HTTPS browser in your desktop settings.",
    "clipboard_unavailable": "Install a regular clipboard reader: wl-clipboard (wl-paste) on Wayland, or xclip/xsel on X11.",
    "local_session_required": "Run this from a terminal in the local graphical desktop session, not from SSH or a headless shell.",
}


def desktop_session(environment: Mapping[str, str]) -> str:
    if any(environment.get(key) for key in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")):
        return "remote"
    if environment.get("WAYLAND_DISPLAY") and environment.get("XDG_SESSION_TYPE") != "x11":
        return "gnome_wayland" if is_gnome_wayland(environment) else "other_wayland"
    return "x11" if environment.get("DISPLAY") else "headless"


def clipboard_reader_available(environment: Mapping[str, str]) -> bool:
    session = desktop_session(environment)
    readers = (("wl-paste",) if session.endswith("wayland") else
               ("xclip", "xsel") if session == "x11" else ())
    return any(shutil.which(name, path=environment.get("PATH", os.defpath)) for name in readers)


def local_prerequisites(environment: Mapping[str, str]) -> tuple[str, ...]:
    blocked = []
    if desktop_session(environment) in {"headless", "remote"}:
        blocked.append("local_session_required")
    try:
        resolve_default_https_handler()
    except (ScholarBrowserError, OSError):
        blocked.append("browser_unavailable")
    if not clipboard_reader_available(environment):
        blocked.append("clipboard_unavailable")
    return tuple(blocked)


def runtime_prerequisites(client: ComputerUseMCPClient, environment: Mapping[str, str]) -> tuple[str, ...]:
    readiness = doctor_readiness(client.doctor(), gnome_wayland=is_gnome_wayland(environment))
    reasons = list(readiness.blockers)
    if readiness.can_query_windows and not window_listing_works(client):
        reason = "gnome_targeting_unavailable" if is_gnome_wayland(environment) else "window_targeting_unavailable"
        if reason not in reasons:
            reasons.append(reason)
    return tuple(reasons)


def window_listing_works(client: ComputerUseMCPClient) -> bool:
    try:
        listing = client.list_windows()
        return not listing.get("error") and isinstance(listing.get("windows"), list)
    except (ComputerUseMCPError, OSError):
        return False


def recovery_prerequisites(client: ComputerUseMCPClient) -> tuple[str, ...]:
    return runtime_prerequisites(client, os.environ) + local_prerequisites(os.environ)
