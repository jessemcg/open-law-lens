"""Explicit, consented GNOME setup. Diagnostics never open a browser or read clipboard data."""
from __future__ import annotations

import hashlib
import json
import os
import platform
import select
import shlex
import shutil
import signal
import stat
import subprocess
import time
from pathlib import Path

from .browser_readiness import CHECK_COMMAND, STEPS, desktop_session, local_prerequisites, runtime_prerequisites
from .computer_use_mcp import ComputerUseMCPClient, ComputerUseMCPError, computer_use_source

EXTENSION_ID = "computer-use-linux@avifenesh.dev"
EXTENSION_NAME = "Linux Computer Use Window Control"
PROMPT = "Set up Google Scholar browser recovery?"
CONSENT = ("This enables desktop accessibility and lets local software target windows. "
           f"GNOME Wayland recovery requires {EXTENSION_NAME} to be active. A sign-out may be needed; Lens will not sign you out.")
PACKAGE_COMPONENTS = {
    "apt": {"glib": "libglib2.0-bin", "a11y": "at-spi2-core", "portal": "xdg-desktop-portal",
            "gnome_portal": "xdg-desktop-portal-gnome", "clipboard": "wl-clipboard", "shell": "gnome-shell"},
    "dnf": {"glib": "glib2", "a11y": "at-spi2-core", "portal": "xdg-desktop-portal",
            "gnome_portal": "xdg-desktop-portal-gnome", "clipboard": "wl-clipboard", "shell": "gnome-shell"},
}
# These copies can be enabled with GNOME's CLI, not rewritten. A custom,
# separately installed or unknown copy always remains the owner's decision.
KNOWN_SCRIPT = "b52661237e94271f096193c77c5405d31c7156fb50d6073467c1cda1d8622bc9"
KNOWN_METADATA = {
    "cb1e16d31d107cecdc560978824d9c52e75a7b4ceac59a0666b4b48ee30b17ea",
    "36e1bc2840ea445a6d9836b306cb4179551c2e7cfefb2749e20e65fe08c9972d",
}


def bounded_command(args: list[str], *, limit: int = 512 * 1024, timeout: float = 40) -> str | None:
    try:
        process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, start_new_session=True,
                                   env=dict(os.environ, LC_ALL="C"))
    except OSError:
        return None
    deadline = time.monotonic() + timeout
    data = bytearray()
    assert process.stdout is not None
    fd = process.stdout.fileno()
    try:
        while (left := deadline - time.monotonic()) > 0:
            if not select.select([fd], [], [], left)[0]:
                return None
            chunk = os.read(fd, min(65536, limit - len(data) + 1))
            if not chunk:
                if process.wait(timeout=max(0, deadline - time.monotonic())) == 0:
                    return data.decode("utf-8").strip()
                return None
            data.extend(chunk)
            if len(data) > limit:
                return None
        return None
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return None
    finally:
        process.stdout.close()
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()


def native_report(binary: str, argument: str) -> dict:
    text = bounded_command([binary, argument])
    try:
        value = json.loads(text) if text is not None else None
    except (ValueError, RecursionError):
        value = None
    return value if isinstance(value, dict) else {}


def local_gnome_wayland() -> bool:
    if os.getuid() == 0 or desktop_session(os.environ) != "gnome_wayland":
        return False
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", ""))
    if not runtime.is_absolute():
        return False
    socket = runtime / os.environ["WAYLAND_DISPLAY"]
    try:
        info = socket.stat()
        return (socket.parent == runtime and stat.S_ISSOCK(info.st_mode)
                and info.st_uid == os.getuid() and runtime.stat().st_uid == os.getuid())
    except OSError:
        return False


def package_family() -> str:
    try:
        release = platform.freedesktop_os_release()
    except OSError:
        return ""
    ids = {release.get("ID", ""), *release.get("ID_LIKE", "").split()}
    variant = release.get("VARIANT_ID", "")
    if (Path("/run/ostree-booted").exists() or Path("/sysroot/ostree").exists()
            or ids.intersection({"bazzite", "silverblue", "kinoite", "coreos"})
            or variant in {"silverblue", "kinoite", "coreos"}):
        return ""
    if "ubuntu" in ids and (release.get("UBUNTU_VERSION_ID", release.get("VERSION_ID")) in {"24.04", "26.04"}
                             or (release.get("ID") != "ubuntu" and release.get("UBUNTU_CODENAME") in {"noble", "resolute"})):
        return "apt"
    if "fedora" in ids and release.get("FEDORA_VERSION_ID", release.get("VERSION_ID")) in {"43", "44"}:
        return "dnf"
    return ""


def missing_packages(family: str, reasons: list[str]) -> list[str]:
    packages = PACKAGE_COMPONENTS.get(family, {})
    needed = set()
    if "accessibility_unavailable" in reasons:
        needed.add("a11y")
    if "keyboard_unavailable" in reasons:
        needed.update(("portal", "gnome_portal"))
    if "clipboard_unavailable" in reasons and not shutil.which("wl-paste"):
        needed.add("clipboard")
    if "gnome_targeting_unavailable" in reasons and not shutil.which("gnome-extensions"):
        needed.add("shell")
    if needed or "gnome_targeting_unavailable" in reasons:
        if not all(shutil.which(tool) for tool in ("gsettings", "gdbus")):
            needed.add("glib")
    if not packages or not needed:
        return []
    # Enumerate installed packages once. A failed query is not evidence that a
    # package is absent, and policy/permission errors never become packages.
    if family == "apt":
        result = bounded_command(["dpkg-query", "-W", "-f=${binary:Package}\t${db:Status-Status}\n"], timeout=8)
        installed = {line.split("\t", 1)[0].split(":", 1)[0]
                     for line in (result or "").splitlines() if line.endswith("\tinstalled")}
    else:
        result = bounded_command(["rpm", "-qa", "--qf", "%{NAME}\n"], timeout=8)
        installed = set((result or "").splitlines())
    return sorted({packages[key] for key in needed} - installed) if result else []


def check() -> dict:
    source = computer_use_source(os.environ)
    reasons = list(local_prerequisites(os.environ))
    version = ""
    if source in {"disabled", "missing"}:
        reasons.insert(0, f"runtime_{source}")
    elif "local_session_required" not in reasons:
        try:
            with ComputerUseMCPClient() as client:
                version = client.server_version
                reasons = [*runtime_prerequisites(client, os.environ), *reasons]
        except (ComputerUseMCPError, OSError, ValueError, RecursionError):
            reasons.insert(0, "runtime_incompatible")
    family = package_family() if local_gnome_wayland() else ""
    missing = missing_packages(family, reasons)
    guidance = [STEPS[reason] for reason in reasons]
    if missing:
        guidance.append("Install missing packages, then retry: " + shlex.join(
            ["sudo", "apt-get" if family == "apt" else "dnf", "install", *missing]))
    if not guidance:
        guidance.append("Local prerequisites are ready. Browser accessibility, portal consent, and a qualifying Scholar opinion are not guaranteed.")
    return {"status": "unavailable" if reasons else "ready", "session": desktop_session(os.environ),
            "runtime": {"source": source, "version": version or None}, "reason_codes": reasons,
            "package_family": family or None, "missing_packages": missing, "next_steps": guidance}


def _setting(op: str, schema: str, key: str) -> str | None:
    return bounded_command(["gsettings", op, schema, key], limit=65536, timeout=6)


def _mentions_extension(value: str | None) -> bool:
    return bool(value and (f"'{EXTENSION_ID}'" in value or f'"{EXTENSION_ID}"' in value))


def _extension_paths() -> tuple[Path, set[Path]]:
    default_user = Path.home() / ".local/share"
    data = Path(os.environ.get("XDG_DATA_HOME") or default_user)
    user = data if data.is_absolute() else default_user
    sites = {Path("/usr/share"), Path("/usr/local/share"), default_user, user}
    sites.update(Path(item) for item in os.environ.get("XDG_DATA_DIRS", "").split(":") if item.startswith("/"))
    return (user / "gnome-shell/extensions" / EXTENSION_ID,
            {path / "gnome-shell/extensions" / EXTENSION_ID for path in sites})


def _known_user_copy(path: Path) -> bool:
    try:
        metadata, script = path / "metadata.json", path / "extension.js"
        if any(p.is_symlink() for p in (path, *path.parents)) or set(path.iterdir()) != {metadata, script}:
            return False
        for file in (metadata, script):
            info = file.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_nlink != 1 or info.st_size > 1024 * 1024):
                return False
        return (path.stat().st_uid == os.getuid() and hashlib.sha256(script.read_bytes()).hexdigest() == KNOWN_SCRIPT
                and hashlib.sha256(metadata.read_bytes()).hexdigest() in KNOWN_METADATA)
    except OSError:
        return False


def _extension_setup(binary: str) -> tuple[str, str]:
    schema = "org.gnome.shell"
    global_disabled = _setting("get", schema, "disable-user-extensions")
    enabled = _setting("get", schema, "enabled-extensions")
    disabled = _setting("get", schema, "disabled-extensions")
    listed = bounded_command(["gnome-extensions", "list"], timeout=6)
    if (global_disabled != "false" or enabled is None or disabled is None or listed is None
            or _setting("writable", schema, "enabled-extensions") != "true"
            or (_mentions_extension(disabled) and _setting("writable", schema, "disabled-extensions") != "true")):
        return "enable_failed", f"GNOME could not enable {EXTENSION_NAME}; check user-extension policy and the local Shell session. No extension files were changed."

    user, candidates = _extension_paths()
    existing = {path for path in candidates if os.path.lexists(path)}
    registered = EXTENSION_ID in listed.splitlines()
    if existing or registered:
        if existing == {user} and _known_user_copy(user):
            if not registered and _mentions_extension(enabled) and not _mentions_extension(disabled):
                return "logout_required", "Sign out of GNOME and sign back in, then run " + CHECK_COMMAND + "."
            if registered and not (_mentions_extension(enabled) and not _mentions_extension(disabled)):
                if bounded_command(["gnome-extensions", "enable", EXTENSION_ID], timeout=8) is None:
                    return "enable_failed", f"GNOME refused to enable {EXTENSION_NAME}."
                if not _mentions_extension(_setting("get", schema, "enabled-extensions")):
                    return "enable_failed", f"GNOME did not keep {EXTENSION_NAME} enabled."
                return "verify", ""
        return "existing_extension", (f"An existing {EXTENSION_NAME} copy was left unchanged. "
                                      f"Ask its owner to check it with gnome-extensions info {EXTENSION_ID}.")
    if any(path.is_symlink() for path in user.parents):
        return "existing_extension", "The GNOME extension directory is redirected. Ask its owner to set up window control."

    result = native_report(binary, "setup-window-targeting")
    enable = result.get("enable_command")
    kept_enabled = _mentions_extension(_setting("get", schema, "enabled-extensions"))
    if (not isinstance(enable, dict) or enable.get("ok") is not True or not kept_enabled
            or _setting("get", schema, "disable-user-extensions") != "false"
            or _mentions_extension(_setting("get", schema, "disabled-extensions"))
            or type(result.get("requires_shell_reload")) is not bool):
        return "enable_failed", (f"GNOME did not verify enabling {EXTENSION_NAME}. Check Shell policy and extension state; "
                                 "Lens did not change global extension policy.")
    if result["requires_shell_reload"]:
        return "logout_required", "Sign out of GNOME and sign back in, then run " + CHECK_COMMAND + "."
    return "verify", ""


def setup(*, confirmed: bool = False) -> dict:
    report = check()
    if report["status"] == "ready" or not local_gnome_wayland():
        if report["status"] != "ready":
            report["next_steps"].append("Automatic setup is only for a local GNOME Wayland session. No desktop settings were changed.")
        return report
    reasons = report["reason_codes"]
    if report["missing_packages"] or any(reason.startswith("runtime_") for reason in reasons):
        return report
    if not {"accessibility_unavailable", "gnome_targeting_unavailable"}.intersection(reasons):
        return report
    if not confirmed:
        try:
            print(CONSENT, flush=True)
            with open("/dev/tty", "r") as reader, open("/dev/tty", "w") as writer:
                writer.write(f"{PROMPT} Type yes to continue, or press Enter to skip: ")
                writer.flush()
                confirmed = reader.readline().strip() == "yes"
        except (OSError, KeyboardInterrupt):
            confirmed = False
    if not confirmed:
        return dict(report, status="skipped", next_steps=["Browser recovery setup was skipped. No desktop settings were changed."])

    from .computer_use_mcp import resolve_computer_use_command
    try:
        binary = resolve_computer_use_command()[0]
    except (ComputerUseMCPError, OSError):
        return check()
    setup_status, guidance = "verify", ""
    restart_browser = False
    needs_accessibility = "accessibility_unavailable" in reasons
    needs_targeting = "gnome_targeting_unavailable" in reasons
    if needs_accessibility:
        schema, key = "org.gnome.desktop.interface", "toolkit-accessibility"
        if _setting("get", schema, key) != "true" and _setting("writable", schema, key) != "true":
            setup_status, guidance = "enable_failed", "GNOME desktop accessibility is locked or could not be read."
        else:
            result = native_report(binary, "setup")
            command = result.get("accessibility_command")
            if (not isinstance(command, dict) or command.get("ok") is not True
                    or _setting("get", schema, key) != "true"):
                setup_status, guidance = "enable_failed", "GNOME desktop accessibility was not verified after setup."
            restart_browser = result.get("requires_target_app_restart") is True
    if setup_status == "verify" and needs_targeting:
        setup_status, guidance = _extension_setup(binary)
    # Exit status zero from a native setup command is not evidence of success.
    fresh = check()
    if setup_status == "verify":
        if needs_accessibility and "accessibility_unavailable" in fresh["reason_codes"]:
            setup_status, guidance = "enable_failed", "AT-SPI is still unavailable after accessibility setup. Check the local session and its accessibility packages."
        elif needs_targeting and "gnome_targeting_unavailable" in fresh["reason_codes"]:
            setup_status, guidance = "enable_failed", f"GNOME is still not serving exact window control. Check gnome-extensions info {EXTENSION_ID}."
    if setup_status != "verify":
        fresh["status"] = setup_status
        # Keep independent blockers visible without telling the user to rerun
        # setup immediately when what is needed is a sign-out or policy review.
        superseded = {STEPS["accessibility_unavailable"], STEPS["gnome_targeting_unavailable"]}
        next_steps = [step for step in fresh["next_steps"] if step not in superseded] if fresh["reason_codes"] else []
        fresh["next_steps"] = [guidance, *next_steps]
    if restart_browser:
        fresh["next_steps"].append("Restart an already-open browser if its contents are inaccessible.")
    return fresh


def print_report(report: dict) -> None:
    print(f"Google Scholar browser recovery: {report['status'].replace('_', ' ')}.")
    for message in report["next_steps"]:
        print(message)
