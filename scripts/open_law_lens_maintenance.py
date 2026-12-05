#!/usr/bin/env python3
"""Open Law Lens source maintenance. Stdlib only; never imports the GUI or reads documents.

Every destructive path is derived independently, then compared to a private receipt.
No package cleanup is inferred from dependency names or run with autoremove.
"""
from __future__ import annotations

import argparse
import contextlib
import ctypes
import fcntl
import hashlib
import json
import os
import platform
import re
import select
import shlex
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

SCHEMA = 2
MARKER_SCHEMA = 1  # Ownership markers predate the bundle journal and remain valid.
INSTALL_STAGES = 8
INSTALL_SUCCESS = "Open Law Lens is installed. Open it from your applications menu."
REPOSITORY = "https://github.com/jessemcg/open-law-lens"
UV_VERSION = "0.11.8"
# Only for schema-1 repair/migration; fresh installs never select this pin.
LEGACY_COMPUTER_USE_VERSION = "0.7.18"
LEGACY_COMPUTER_USE_HASHES = {
    "x86_64": (
        "1c0706e668ed9f1b2115e457be18f18af8d95f5094a5d405b7f158e91756229c",
        "7d001c5256872abe3034253cfa20b950468268d50933260c1ecb83e17ae2578d",
        "0ce48732e9d75c355e432d861324cb482112b5f1ab437f21e873e8bf8d629d79"),
    "aarch64": (
        "b19f7533f9854cff796acd42b9b1c723e6b7efbdd8c521bc19efe974e57ab569",
        "90182338cf207be533e18b5ed889380be09bce2d7cf8ce3845158106ca8362a5",
        "94b923c45e72a7b27c0e272852e4547a3f86c0560b4bdbd1bfae4a875b103b3e"),
}
COMPUTER_USE_FILES = {"computer_use": "computer-use-linux",
                      "computer_use_cosmic": "computer-use-linux-cosmic",
                      "computer_use_indicator": "computer-use-linux-indicator"}
MAX_NATIVE_BYTES = 64 * 1024 * 1024
APP_ID = "com.mcglaw.OpenLawLens"
MARKER = ".open-law-lens-install.json"
PACKAGES = {
    "apt": ("git", "curl", "ca-certificates", "python3", "build-essential", "pkg-config",
            "python3-dev", "libgirepository-2.0-dev", "libcairo2-dev", "libffi-dev", "gir1.2-gtk-4.0",
            "gir1.2-adw-1", "gir1.2-gdkpixbuf-2.0", "gir1.2-vte-3.91", "libvte-2.91-gtk4-0",
            "desktop-file-utils", "hicolor-icon-theme", "xdg-utils", "pandoc", "poppler-utils", "wl-clipboard", "xclip"),
    "dnf": ("git", "curl", "ca-certificates", "python3", "gcc", "pkgconf-pkg-config",
            "python3-devel", "glib2-devel", "gobject-introspection-devel", "cairo-devel", "cairo-gobject-devel", "libffi-devel",
            "gtk4", "libadwaita", "gdk-pixbuf2", "vte291-gtk4", "desktop-file-utils",
            "hicolor-icon-theme", "xdg-utils", "pandoc-cli", "poppler-utils", "wl-clipboard", "xclip"),
}


class MaintenanceError(RuntimeError):
    pass


def styled_terminal(stream) -> bool:
    return (stream.isatty() and os.environ.get("TERM", "dumb") != "dumb"
            and "NO_COLOR" not in os.environ)


def terminal_symbols(stream) -> bool:
    try:
        "✓✗→●!━─".encode(stream.encoding or "ascii")
        return True
    except (UnicodeError, LookupError):
        return False


def status_text(kind: str, message: str, stream) -> str:
    """Append-only styling: no cursor tricks, hidden output or fake time estimates."""
    if not styled_terminal(stream):
        return f"[{kind}] {message}"
    colors = {"CHECK": "36", "OK": "32", "ACTION": "34", "WAIT": "33",
              "WARN": "33", "FAIL": "31", "INFO": "36"}
    symbols = {"CHECK": "●", "OK": "✓", "ACTION": "→", "WAIT": "→",
               "WARN": "!", "FAIL": "✗", "INFO": "●"}
    unicode = terminal_symbols(stream)
    label = f"{symbols.get(kind, '●')} {kind}" if unicode else kind
    text = f"\033[1;{colors.get(kind, '36')}m{label}\033[0m  {message}"
    stage = re.match(rf"(\d+)/{INSTALL_STAGES}\s", message) if kind == "CHECK" else None
    complete = kind == "OK" and message == INSTALL_SUCCESS
    if stage or complete:
        # Filled cells mean stages passed, not elapsed time or download percentage.
        done = INSTALL_STAGES if complete else max(0, min(INSTALL_STAGES - 1, int(stage.group(1)) - 1))
        filled, empty = ("━", "─") if unicode else ("#", "-")
        bar = filled * done + empty * (INSTALL_STAGES - done)
        text = f"\n\033[36m[{bar}]\033[0m {done}/{INSTALL_STAGES} stages passed\n{text}"
    return text


def say(kind: str, message: str) -> None:
    print(status_text(kind, message, sys.stdout), flush=True)


def welcome() -> None:
    if styled_terminal(sys.stdout):
        print("\n\033[1;36mOpen Law Lens\033[0m  \033[1mLet's get you set up.\033[0m\n"
              "We'll install Open Law Lens first. Optional browser recovery and Pi setup come afterward.\n",
              flush=True)


def approve(message: str, exact: str = "yes") -> None:
    try:
        # Text update mode requires seeking; terminals are not seekable.
        with open("/dev/tty", "r") as reader, open("/dev/tty", "w") as writer:
            prompt = f"Type {exact!r} to continue: " if exact else "Press Enter to continue, or Ctrl+C to cancel: "
            writer.write(status_text("WAIT", message, writer) + "\n" + prompt); writer.flush()
            line = reader.readline()
            if not line:
                raise MaintenanceError("Canceled; previous changes were not rolled back")
            value = line.strip()
    except OSError as exc:
        raise MaintenanceError("No controlling terminal; explicit approval required") from exc
    if value != exact:
        raise MaintenanceError("Canceled; previous changes were not rolled back")


def execute(command: list[str], *, env: dict | None = None, cwd: Path | None = None,
            capture: bool = False, check: bool = True, announce: bool = True) -> subprocess.CompletedProcess:
    if announce:
        say("ACTION" if not capture else "CHECK", shlex.join(str(c) for c in command))
    if command and Path(command[0]).name in {"apt-cache", "apt-get", "dnf", "dpkg-query", "rpm"}:
        env = dict(os.environ if env is None else env, LC_ALL="C")
    result = subprocess.run(command, env=env, cwd=cwd, capture_output=capture, text=True,
                            check=False, timeout=120 if capture else None)
    if check and result.returncode:
        raise MaintenanceError(f"Command failed ({result.returncode}): {shlex.join(command)}")
    return result


def safe_path(path: Path, *, home: Path | None = None) -> Path:
    """Do not canonicalize away a malicious symlink. Inspect every existing ancestor."""
    path = Path(os.path.abspath(path.expanduser()))
    if path == Path(path.anchor) or path == Path.home() or any(c in str(path) for c in "\n\r\0"):
        raise MaintenanceError(f"Unsafe destination: {path}")
    for part in reversed((path, *path.parents)):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode):
            raise MaintenanceError(f"Symlinked ownership path: {part}")
        if part == path and info.st_uid != os.getuid():
            raise MaintenanceError(f"Foreign ownership: {part}")
        if part == path and not stat.S_ISDIR(info.st_mode) and (
                not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
            raise MaintenanceError(f"Nonregular or hardlinked ownership path: {part}")
        if part != path and not stat.S_ISDIR(info.st_mode):
            raise MaintenanceError(f"Non-directory ancestor: {part}")
        if info.st_uid not in (0, os.getuid()) or (info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX):
            raise MaintenanceError(f"Untrusted writable ancestor: {part}")
    if home is not None and home not in path.parents:
        raise MaintenanceError(f"Ownership root must be machine-local below HOME: {path}")
    return path


def atomic_json(path: Path, data: dict) -> None:
    safe_path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".open-law-lens-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w") as out:
            json.dump(data, out, indent=2, sort_keys=True); out.write("\n"); out.flush(); os.fsync(out.fileno())
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def private_json(path: Path) -> dict:
    safe_path(path)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_nlink != 1:
        raise MaintenanceError(f"Nonprivate or nonregular receipt: {path}")
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise MaintenanceError(f"Malformed ownership record: {path}") from exc
    if not isinstance(data, dict):
        raise MaintenanceError("Ownership record is not an object")
    return data


def layout(source: Path, *, home: Path | None = None, environ: dict | None = None) -> dict[str, Path]:
    env = os.environ if environ is None else environ
    home = (home or Path.home()).absolute()
    data = Path(env.get("XDG_DATA_HOME", str(home / ".local/share")))
    state = Path(env.get("XDG_STATE_HOME", str(home / ".local/state")))
    config = Path(env.get("XDG_CONFIG_HOME", str(home / ".config")))
    cache = Path(env.get("XDG_CACHE_HOME", str(home / ".cache")))
    paths = {"source": source, "environment": home / ".local/share/uv/project-envs/OpenLawLens",
             "python": home / ".local/share/uv/project-python/OpenLawLens", "tools": home / ".local/share/open-law-lens/tools",
             "config": config / "open-law-lens", "state": state / "open-law-lens/installer", "maintenance": data / "open-law-lens/installer",
             "cache": cache / "open-law-lens/installer", "command": home / ".local/bin/open-law-lens",
             "uninstall_command": home / ".local/bin/open-law-lens-uninstall",
             "desktop": data / f"applications/{APP_ID}.desktop",
             "svg": data / f"icons/hicolor/scalable/apps/{APP_ID}.svg",
             "symbolic": data / f"icons/hicolor/scalable/apps/{APP_ID}-symbolic.svg",
             "png": data / f"icons/hicolor/512x512/apps/{APP_ID}.png"}
    result = {key: safe_path(value, home=None if key == "source" else home) for key, value in paths.items()}
    if len(set(result.values())) != len(result):
        raise MaintenanceError("Overlapping destinations")
    for key, path in result.items():
        for other, candidate in result.items():
            if key != other and path in candidate.parents:
                raise MaintenanceError(f"Nested destinations: {key}, {other}")
    # Broad source roots must never be recursively purgeable (e.g. ~/.local).
    for root in (data, state, config, cache, home / ".local", home / "Dropbox"):
        if result["source"] == root or result["source"] in root.parents:
            raise MaintenanceError("Source destination contains an ownership or document root")
    if home / "Dropbox" in result["environment"].parents:
        raise MaintenanceError("Runtime cannot be synchronized")
    return result


def detect_platform(release: dict[str, str] | None = None, arch: str | None = None,
                    immutable: bool | None = None) -> str:
    if release is None:
        release = platform.freedesktop_os_release()
    if immutable is None:
        immutable = Path("/run/ostree-booted").exists() or Path("/sysroot/ostree").exists()
    identities = {release.get("ID", ""), release.get("VARIANT_ID", ""), *release.get("ID_LIKE", "").split()}
    if immutable or identities.intersection({"bazzite", "silverblue", "kinoite", "coreos"}):
        raise MaintenanceError("Immutable/rpm-ostree provisioning is unsupported; no layering or reboot")
    if (arch or platform.machine()) not in {"x86_64", "aarch64"}:
        raise MaintenanceError("Only x86_64 and aarch64 are supported")
    if "ubuntu" in identities:
        version = release.get("UBUNTU_VERSION_ID", release.get("VERSION_ID", ""))
        if version not in {"24.04", "26.04"}:
            codename = release.get("UBUNTU_CODENAME", "")
            if release.get("ID") == "ubuntu" or codename not in {"noble", "resolute"}:
                raise MaintenanceError("Ubuntu base must be 24.04 or 26.04")
        return "apt"
    if "fedora" in identities:
        version = release.get("FEDORA_VERSION_ID", release.get("VERSION_ID", ""))
        if version not in {"43", "44"}:
            raise MaintenanceError("Fedora base must be 43 or 44")
        return "dnf"
    raise MaintenanceError("Unsupported distribution/base; requires mutable Ubuntu or Fedora")


class Packages:
    def __init__(self, family: str):
        self.family = family

    def snapshot(self) -> set[str]:
        cmd = (["dpkg-query", "-W", "-f=${binary:Package}\t${db:Status-Status}\n"] if self.family == "apt"
               else ["rpm", "-qa", "--qf", "%{NAME}\n"])
        output = execute(cmd, capture=True).stdout
        if self.family == "apt":
            return {line.split("\t")[0].split(":")[0] for line in output.splitlines() if line.endswith("\tinstalled")}
        return set(output.splitlines())

    def missing(self) -> list[str]:
        installed = self.snapshot()
        return [name for name in PACKAGES[self.family] if name not in installed]

    def preview(self, names: list[str], *, remove: bool = False) -> str:
        if self.family == "apt":
            for name in names:
                candidate = execute(["apt-cache", "policy", name], capture=True).stdout
                if not remove and ("Candidate: (none)" in candidate or "Candidate:" not in candidate):
                    raise MaintenanceError(f"Official repositories do not provide {name}. Enable required official components explicitly before reinstalling")
            command = ["apt-get", "--simulate", "remove" if remove else "install", *names]
        else:
            command = ["dnf", "--assumeno", "remove" if remove else "install", *names]
        result = execute(command, capture=True, check=False)
        print(result.stdout)
        if result.stderr:
            print(result.stderr, file=sys.stderr)
        if self.family == "apt" and result.returncode:
            raise MaintenanceError("Package preview failed (availability/lock); no packages changed")
        if self.family == "dnf" and (result.returncode not in (0, 1) or
                any(term in (result.stdout + result.stderr) for term in ("No match for argument", "Unable to find", "Failed to", "Error:"))):
            raise MaintenanceError("dnf transaction unavailable; no packages changed")
        removals = self.removals(result.stdout)
        if not remove and (removals or (self.family == "dnf" and re.search(r"Removing|Erasing", result.stdout + result.stderr))):
            raise MaintenanceError(f"Refusing dependency transaction that removes packages: {removals}")
        if remove and not removals.issubset(set(names)):
            raise MaintenanceError("Removal would affect unrelated packages; automated cleanup refused")
        return result.stdout

    def removals(self, output: str) -> set[str]:
        if self.family == "apt":
            return {m.group(1).split(":")[0] for m in re.finditer(r"^Remv (\S+)", output, re.M)}
        # dnf tables change across releases. Unknown tables fail closed for removals.
        removal_lines = re.search(r"(?:Removing:|Removing dependent packages:)(.*?)(?:Transaction Summary|$)", output, re.S)
        if removal_lines:
            return {line.split()[0] for line in removal_lines.group(1).splitlines()
                    if line.strip() and not line.endswith(":")}
        return set()

    def install(self, names: list[str]) -> None:
        if not names:
            say("OK", "Native packages already installed"); return
        self.preview(names)
        approve("Install the previewed native dependencies. sudo may ask separately.", "")
        execute(["sudo", "apt-get" if self.family == "apt" else "dnf", "install", *names])

    def cleanup(self, introduced: list[str]) -> None:
        names = sorted(set(introduced) & self.snapshot())
        if not names:
            return
        say("WARN", f"Shared native packages retained by default: {', '.join(names)}")
        approve("Preview optional removal of ONLY introduced packages? Decline to retain")
        preview = self.preview(names, remove=True)
        if not self.removals(preview):
            raise MaintenanceError("Cannot establish bounded removal set; clean up manually")
        approve("Remove the previewed introduced packages? They may now serve other apps")
        execute(["sudo", "apt-get" if self.family == "apt" else "dnf", "remove", *names])


def native_meets(library: str, minimum: str) -> bool:
    if library == "girepository-2.0":
        return execute(["pkg-config", f"--atleast-version={minimum}", library], capture=True, check=False).returncode == 0
    soname, prefix = {"gtk4": ("libgtk-4.so.1", "gtk"), "libadwaita-1": ("libadwaita-1.so.0", "adw")}[library]
    try:
        native = ctypes.CDLL(soname)
        version = tuple(getattr(native, f"{prefix}_get_{component}_version")() for component in ("major", "minor", "micro"))
        return version >= tuple(int(n) for n in minimum.split("."))
    except (OSError, AttributeError):
        return False


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fingerprint(source: Path) -> str:
    return hashlib.sha256(b"".join((source / name).read_bytes() for name in ("pyproject.toml", "uv.lock"))).hexdigest()


def python_environment(paths: dict[str, Path]) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("UV_") and key not in {"VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME", "PYTHONUSERBASE", "PYTHONSTARTUP", "CONDA_PREFIX"}}
    env.update(UV_PROJECT_ENVIRONMENT=str(paths["environment"]), UV_PYTHON_INSTALL_DIR=str(paths["python"]),
               UV_CACHE_DIR=str(paths["cache"] / "uv"), PYTHONDONTWRITEBYTECODE="1")
    return env


def marker(path: Path, installation: str, source: Path) -> None:
    atomic_json(path / MARKER, {"schema": MARKER_SCHEMA, "installation_id": installation, "source": str(source)})


def bound(path: Path, installation: str, source: Path) -> None:
    safe_path(path)
    if not path.is_dir() or path.stat().st_mode & 0o077:
        raise MaintenanceError(f"Nonprivate owned directory: {path}")
    value = private_json(path / MARKER)
    if value != {"schema": MARKER_SCHEMA, "installation_id": installation, "source": str(source)}:
        raise MaintenanceError(f"Resource belongs to another checkout/installation: {path}")


@contextlib.contextmanager
def lock(state: Path, *, shared: bool = False):
    safe_path(state); state.mkdir(mode=0o700, parents=True, exist_ok=True)
    if state.stat().st_mode & 0o077:
        raise MaintenanceError("Maintenance state directory must be private (0700)")
    target = state / "maintenance.lock"; safe_path(target)
    fd = os.open(target, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if (info.st_uid != os.getuid() or info.st_nlink != 1
                or not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077
                or info.st_size != 0):
            raise MaintenanceError("Unsafe lock file")
        try:
            fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise MaintenanceError("Another Open Law Lens maintenance operation is running") from exc
        yield fd
    finally:
        os.close(fd)


def validate_receipt(data: dict, paths: dict[str, Path]) -> None:
    if data.get("schema") not in {1, SCHEMA} or not re.fullmatch(r"[0-9a-f]{32}", str(data.get("installation_id", ""))):
        raise MaintenanceError("Unknown/malformed receipt version or identity")
    if data.get("phase") not in {"preflight", "native", "source", "environment", "desktop", "complete", "uninstalled"}:
        raise MaintenanceError("Unknown installation phase")
    if data.get("package_family") not in {"apt", "dnf"}:
        raise MaintenanceError("Malformed package family")
    if data.get("config_created", False):
        raise MaintenanceError("This installer never owns private application settings")
    if not isinstance(data.get("tool_versions", {}), dict) or not isinstance(data.get("config_created", False), bool):
        raise MaintenanceError("Malformed installation metadata")
    if "source_ref" in data and not re.fullmatch(r"main|[0-9a-f]{40}", str(data["source_ref"])):
        raise MaintenanceError("Malformed source ref")
    if data.get("paths") != {k: str(v) for k, v in paths.items()}:
        raise MaintenanceError("Receipt destinations disagree with independently derived paths")
    if not isinstance(data.get("files"), dict) or not isinstance(data.get("created"), list):
        raise MaintenanceError("Malformed resource ownership")
    previous = data.get("previous_files", {})
    if not isinstance(previous, dict) or any(key not in data["files"] or not re.fullmatch(r"[0-9a-f]{64}", str(value)) for key, value in previous.items()):
        raise MaintenanceError("Malformed pending file ownership")
    if len(data["created"]) != len(set(str(name) for name in data["created"])):
        raise MaintenanceError("Duplicate owned resources")
    if not all(isinstance(name, str) for name in data["created"]):
        raise MaintenanceError("Malformed created resources")
    allowed = set(paths) - {"source", "state", "config"}
    if not set(data["created"]).issubset(allowed | {"source"}):
        raise MaintenanceError("Unknown owned resource")
    for name, value in data["files"].items():
        if name not in {"command", "uninstall_command", "desktop", "svg", "symbolic", "png", "engine", *COMPUTER_USE_FILES} or not re.fullmatch(r"[0-9a-f]{64}", str(value)):
            raise MaintenanceError("Malformed file ownership")
    agent = data.get("pi_agent_dir", str(Path.home() / ".pi/agent"))
    if not isinstance(agent, str) or not Path(agent).is_absolute():
        raise MaintenanceError("Malformed Pi directory")
    validate_bundle_receipt(data)
    packages = data.get("introduced_packages", [])
    if not isinstance(packages, list) or any(not isinstance(p, str) or not re.fullmatch(r"[a-zA-Z0-9+_.-]+", p) for p in packages):
        raise MaintenanceError("Malformed package delta")


def receipt_paths(data: dict) -> dict[str, Path]:
    raw = data.get("paths", {})
    if not isinstance(raw, dict) or not isinstance(raw.get("source"), str):
        raise MaintenanceError("Malformed source path")
    paths = layout(Path(raw["source"]))
    validate_receipt(data, paths)
    return paths


def verify_environment(paths: dict[str, Path], installation: str | None = None) -> dict:
    source = paths["source"]; environment = paths["environment"]
    safe_path(source); safe_path(environment)
    binding = private_json(environment / MARKER)
    if binding.get("source") != str(source) or (installation and binding.get("installation_id") != installation):
        raise MaintenanceError("Environment is associated with another checkout")
    if installation:
        bound(environment, installation, source)
    contract = private_json(environment / "open-law-lens-env.json")
    if contract.get("fingerprint") != fingerprint(source):
        raise MaintenanceError("Dependencies changed; explicitly run scripts/open-law-lens-env sync")
    python = environment / "bin/python"
    # uv's interpreter symlinks are expected; ownership roots, not internal links, are forbidden.
    base = python.resolve(strict=True)
    if paths["python"] not in base.parents:
        raise MaintenanceError("Interpreter is outside Open Law Lens's private managed Python store")
    result = execute([str(python), "-I", "-c",
        "import sys; assert sys.version_info[:2] == (3,13); assert sys.prefix != sys.base_prefix"], capture=True, announce=False)
    if result.returncode:
        raise MaintenanceError("Invalid interpreter binding")
    execute([str(python), "-B", "-X", f"pycache_prefix={paths['cache'] / 'public-pycache'}",
             str(source / "scripts/standalone-runtime.py"), "--check"],
            env=desktop_environment(paths, {}), capture=True, announce=False)
    return contract


def locate_uv(paths: dict[str, Path], data: dict, save) -> str:
    candidate = shutil.which("uv")
    if candidate:
        result = execute([candidate, "--version"], capture=True, check=False)
        numbers = tuple(int(n) for n in re.findall(r"\d+", result.stdout)[:3])
        if result.returncode == 0 and numbers >= (0, 11, 8):
            data["tool_versions"]["uv"] = result.stdout.strip(); save(); return candidate
    private = paths["tools"] / "uv"
    if private.exists():
        return str(private)
    with tempfile.TemporaryDirectory(prefix="open-law-lens-uv-") as temp:
        script = Path(temp) / "install.sh"
        execute(["curl", "-fL", "--proto", "=https", "--tlsv1.2", f"https://astral.sh/uv/{UV_VERSION}/install.sh", "-o", str(script)])
        env = python_environment(paths); env["UV_UNMANAGED_INSTALL"] = str(paths["tools"])
        execute(["sh", str(script)], env=env)
    marker(paths["tools"], data["installation_id"], paths["source"])
    data["tool_versions"]["uv"] = UV_VERSION; save()
    return str(private)


def synchronize(paths: dict[str, Path], data: dict, save, *, dev: bool = False) -> None:
    for name in ("environment", "python", "tools", "cache"):
        path = paths[name]
        if path.exists():
            bound(path, data["installation_id"], paths["source"])
        else:
            # Ownership published BEFORE external commands, including interrupted provisioning.
            path.mkdir(mode=0o700, parents=True); marker(path, data["installation_id"], paths["source"])
        if name not in data["created"]:
            data["created"].append(name); save()
    if dev:
        raise MaintenanceError("This project has no dev dependency group")
    say("CHECK", "5/8 uv and managed Python")
    uv = locate_uv(paths, data, save)
    env = python_environment(paths)
    execute([uv, "python", "install", "--no-bin", "3.13"], env=env)
    command = [uv, "sync", "--project", str(paths["source"]), "--python", "3.13", "--managed-python",
               "--locked", "--no-default-groups"]
    if not (paths["environment"] / "bin/python").exists():
        execute([uv, "venv", "--allow-existing", "--python", "3.13", "--managed-python", str(paths["environment"])], env=env)
    say("CHECK", "6/8 Locked editable Python dependencies")
    execute(command, env=env)
    marker(paths["environment"], data["installation_id"], paths["source"])
    execute([str(paths["environment"] / "bin/python"), "-B",
             str(paths["source"] / "scripts/standalone-runtime.py"), "--record"],
            env=desktop_environment(paths, data))
    atomic_json(paths["environment"] / "open-law-lens-env.json", {"schema": 1, "source": str(paths["source"]),
                "fingerprint": fingerprint(paths["source"]), "dev": dev})
    data["dependency_fingerprint"] = fingerprint(paths["source"]); save()
    verify_environment(paths, data["installation_id"])


def shell_value(value: Path | str) -> str:
    return shlex.quote(str(value))


def desktop_value(value: Path | str) -> str:
    # Desktop Entry uses a first escaping pass before Exec's quoted-argument parser.
    text = "".join(("\\" * 4 if char == "\\" else "\\" * 2 + char if char in '\"`$'
                    else "%%" if char == "%" else char) for char in str(value))
    return '"' + text + '"'


def render(template: str, values: dict[str, str]) -> bytes:
    for name, value in values.items():
        template = template.replace("@" + name + "@", value)
    if re.search(r"@[A-Z_]+@", template):
        raise MaintenanceError("Unresolved template variable")
    return template.encode()


def owned_file(key: str, target: Path, content: bytes, data: dict, save, mode: int = 0o644) -> None:
    safe_path(target)
    if target.exists():
        expected = data["files"].get(key)
        previous = data.get("previous_files", {}).get(key)
        if not expected or digest(target) not in {expected, previous}:
            raise MaintenanceError(f"Collision/modified owned file: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    # Record intent/hash before publication so a crash after replacement is resumable.
    if target.exists():
        data.setdefault("previous_files", {})[key] = digest(target)
    data["files"][key] = hashlib.sha256(content).hexdigest(); save()
    fd, temporary = tempfile.mkstemp(prefix=".open-law-lens-", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content); stream.flush(); os.fsync(stream.fileno())
        os.chmod(temporary, mode); os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)


def asset_names(arch: str) -> dict[str, str]:
    if arch not in LEGACY_COMPUTER_USE_HASHES:
        raise MaintenanceError("No standalone Computer Use release for this architecture")
    return {key: f"{name}-{arch}-unknown-linux-gnu" for key, name in COMPUTER_USE_FILES.items()}


def legacy_computer_use_release(arch: str) -> dict:
    names = asset_names(arch)
    return {"tag": f"v{LEGACY_COMPUTER_USE_VERSION}", "arch": arch, "assets": {
        key: {"name": name, "sha256": sha}
        for (key, name), sha in zip(names.items(), LEGACY_COMPUTER_USE_HASHES[arch], strict=True)}}


def stable_tag(value) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"v(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}", value))


def sha256_value(value) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9a-f]{64}", value))


def validate_release(release: dict) -> None:
    if not isinstance(release, dict) or set(release) != {"tag", "arch", "assets"} or not stable_tag(release["tag"]):
        raise MaintenanceError("Malformed Computer Use release manifest")
    if release["arch"] != platform.machine():
        raise MaintenanceError("Computer Use release belongs to a different architecture")
    names = asset_names(release["arch"])
    assets = release["assets"]
    if not isinstance(assets, dict) or set(assets) != set(names):
        raise MaintenanceError("Incomplete Computer Use release manifest")
    for key, name in names.items():
        asset = assets[key]
        if (not isinstance(asset, dict) or set(asset) != {"name", "sha256", "size"} and
                not (release["tag"] == f"v{LEGACY_COMPUTER_USE_VERSION}" and set(asset) == {"name", "sha256"})
                or asset["name"] != name or not sha256_value(asset["sha256"])
                or ("size" in asset and (type(asset["size"]) is not int or not 20 <= asset["size"] <= MAX_NATIVE_BYTES))):
            raise MaintenanceError("Invalid Computer Use release asset")


def release_hashes(release: dict) -> dict:
    return {key: asset["sha256"] for key, asset in release["assets"].items()}


def valid_slot(name) -> bool:
    return isinstance(name, str) and bool(re.fullmatch(r"computer-use\.slot-[0-9a-f]{32}", name))


def validate_bundle_receipt(data: dict) -> None:
    keys = {"computer_use_release", "computer_use_selected", "computer_use_predecessor", "computer_use_journal",
            "computer_use_history", "computer_use_legacy_owned"}
    if data["schema"] == 1:
        if keys.intersection(data):
            raise MaintenanceError("Unexpected bundle metadata in legacy receipt")
        return
    history = data.get("computer_use_history", {})
    if not isinstance(history, dict) or any(
        not stable_tag(tag) or not isinstance(hashes, dict) or set(hashes) != set(COMPUTER_USE_FILES)
        or not all(sha256_value(sha) for sha in hashes.values()) for tag, hashes in history.items()
    ):
        raise MaintenanceError("Malformed Computer Use release history")

    def known(release):
        validate_release(release)
        if history.get(release["tag"]) != release_hashes(release):
            raise MaintenanceError("Computer Use manifest disagrees with recorded release bytes")

    for key in ("computer_use_release", "computer_use_selected"):
        if key in data:
            known(data[key])
    active = data.get("computer_use_release")
    tracked = {k: v for k, v in data["files"].items() if k in COMPUTER_USE_FILES}
    if tracked != (release_hashes(active) if active else {}):
        raise MaintenanceError("Computer Use release disagrees with receipt-owned files")
    if "computer_use_legacy_owned" in data:
        owned = data["computer_use_legacy_owned"]
        legacy = release_hashes(legacy_computer_use_release(platform.machine()))
        if active or not isinstance(owned, dict) or any(legacy.get(k) != v or k not in legacy for k, v in owned.items()):
            raise MaintenanceError("Malformed partial legacy Computer Use ownership")
    previous = data.get("computer_use_predecessor")
    if previous is not None:
        if (not active or not isinstance(previous, dict) or set(previous) != {"slot", "release"}
                or not valid_slot(previous["slot"])):
            raise MaintenanceError("Malformed Computer Use predecessor")
        known(previous["release"])
    journal = data.get("computer_use_journal")
    if journal is not None:
        if (not isinstance(journal, dict) or set(journal) != {"slot", "release", "before", "kind"}
                or not valid_slot(journal["slot"]) or journal["kind"] not in {"install", "update", "rollback"}):
            raise MaintenanceError("Malformed Computer Use switch journal")
        known(journal["release"])
        before = journal["before"]
        wanted = release_hashes(active) if active else data.get("computer_use_legacy_owned", {})
        if before is not None and (not isinstance(before, dict) or any(k not in wanted or wanted[k] != v for k, v in before.items())):
            raise MaintenanceError("Malformed Computer Use switch baseline")
        if journal["kind"] == "rollback":
            if not previous or previous["slot"] != journal["slot"] or previous["release"] != journal["release"] or before != wanted:
                raise MaintenanceError("Rollback journal does not name the verified predecessor")
        elif previous and previous["slot"] == journal["slot"]:
            raise MaintenanceError("Computer Use switch overlaps its predecessor")
        elif journal["kind"] == "update" and active and before != wanted:
            raise MaintenanceError("Computer Use update has no complete baseline")


def owned_target(key: str, paths: dict[str, Path]) -> Path:
    if key in COMPUTER_USE_FILES:
        return paths["tools"] / "computer-use" / COMPUTER_USE_FILES[key]
    return paths["maintenance"] / "open_law_lens_maintenance.py" if key == "engine" else paths[key]


def asset_hash(path: Path) -> str:
    info = safe_path(path).stat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_NATIVE_BYTES:
        raise MaintenanceError(f"Unsafe Computer Use file: {path.name}")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def active_bundle(paths: dict) -> Path:
    return paths["tools"] / "computer-use"


def bundle_contents(directory: Path) -> dict | None:
    safe_path(directory)
    if not directory.exists():
        return None
    if not directory.is_dir() or directory.stat().st_mode & 0o077:
        raise MaintenanceError(f"Computer Use bundle is not a private directory: {directory}")
    names = {name: key for key, name in COMPUTER_USE_FILES.items()}
    hashes = {}
    for file in directory.iterdir():
        if file.name not in names:
            raise MaintenanceError(f"Unowned content in Computer Use bundle: {file}")
        hashes[names[file.name]] = asset_hash(file)
    return hashes


def assert_bundle_contents(directory: Path, expected: dict, *, allow_missing: bool = False,
                           allow_mode_repair: bool = False) -> dict | None:
    actual = bundle_contents(directory)
    if actual is None and allow_missing:
        return None
    if actual is None or any(expected.get(key) != sha for key, sha in actual.items()) or (not allow_missing and actual != expected):
        raise MaintenanceError(f"Collision or modified/missing owned Computer Use bundle: {directory}")
    if not allow_mode_repair and any(not os.access(directory / COMPUTER_USE_FILES[key], os.X_OK) for key in actual):
        raise MaintenanceError(f"Computer Use bundle is not executable; repair it first: {directory}")
    return actual


def remove_bundle(directory: Path, expected: dict) -> None:
    contents = assert_bundle_contents(directory, expected, allow_missing=True, allow_mode_repair=True)
    if contents is not None:
        for key in contents:
            (directory / COMPUTER_USE_FILES[key]).unlink()
        directory.rmdir()
        sync_directory(directory.parent)


def reconcile_bundle(paths: dict, data: dict, save, *, dry_run: bool = False) -> None:
    journal = data.get("computer_use_journal")
    if not journal:
        return
    bound(paths["tools"], data["installation_id"], paths["source"])
    active = active_bundle(paths)
    slot = paths["tools"] / journal["slot"]
    before, release = journal["before"], journal["release"]
    after = release_hashes(release)
    found, staged = bundle_contents(active), bundle_contents(slot)
    previous = data.get("computer_use_predecessor")
    if found == before and (staged == after or (journal["kind"] != "rollback" and
            (staged is None or all(after.get(key) == sha for key, sha in staged.items())))):
        if dry_run:
            raise MaintenanceError("Pending Computer Use switch; run maintenance without --dry-run to reconcile")
        if journal["kind"] != "rollback":
            remove_bundle(slot, after)
        data.pop("computer_use_journal")
        save()
        return
    if found != after:
        raise MaintenanceError("Computer Use switch does not match the recorded old or new hashes; nothing changed")
    assert_bundle_contents(active, after)
    retained = journal["kind"] in {"update", "rollback"} and "computer_use_release" in data
    if retained:
        assert_bundle_contents(slot, before)
    elif before is None:
        if staged is not None:
            raise MaintenanceError("Unexpected files in Computer Use switch slot; nothing changed")
    else:
        assert_bundle_contents(slot, before, allow_missing=True, allow_mode_repair=True)
    if dry_run:
        raise MaintenanceError("Pending Computer Use switch; run maintenance without --dry-run to reconcile")
    if journal["kind"] == "update" and previous:
        remove_bundle(paths["tools"] / previous["slot"], release_hashes(previous["release"]))
        data.pop("computer_use_predecessor", None)
    if retained:
        data["computer_use_predecessor"] = {"slot": slot.name, "release": data["computer_use_release"]}
    elif staged is not None:
        remove_bundle(slot, before)
    data["computer_use_release"] = release
    data["files"].update(after)
    data["tool_versions"]["computer_use_linux"] = release["tag"][1:]
    data["computer_use_arch"] = release["arch"]
    data.pop("computer_use_selected", None)
    data.pop("computer_use_legacy_owned", None)
    data.pop("computer_use_journal")
    save()


def desktop_environment(paths: dict[str, Path], data: dict) -> dict[str, str]:
    # Keep explicit data/Pi overrides, not another app's interpreter identity.
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("UV_") and key not in {
               "VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH", "PYTHONUSERBASE", "CONDA_PREFIX"}}
    env.update(OPEN_LAW_LENS_STORAGE="standalone", PYTHONDONTWRITEBYTECODE="1",
               OPEN_LAW_LENS_ENVIRONMENT=str(paths["environment"]),
               OPEN_LAW_LENS_CLI_BIN=str(paths["environment"] / "bin/open-law-lens"))
    env.setdefault("PI_RUN_METRICS_ENABLED", "0")
    env.setdefault("PI_CODING_AGENT_DIR", data.get("pi_agent_dir", str(Path.home() / ".pi/agent")))
    return env


def integration_files(paths, data, payload):
    source = paths["source"]; templates = payload / "scripts/desktop"
    result = {}
    values = {"ENGINE": shell_value(paths["maintenance"] / "open_law_lens_maintenance.py"),
              "ENVIRONMENT": shell_value(paths["environment"]), "SOURCE": shell_value(source),
              "PI_AGENT_DIR": shell_value(data.get("pi_agent_dir", str(Path.home() / ".pi/agent"))),
              "COMMAND_EXEC": desktop_value(paths["command"]), "ICON": str(paths["svg"]).replace("\\", "\\\\")}
    for key, name, mode in (("command", "open-law-lens.sh.in", 0o755), ("uninstall_command", "open-law-lens-uninstall.sh.in", 0o755),
                            ("desktop", "../open-law-lens.desktop.in", 0o644)):
        result[key] = (render((templates / name).read_text(), values), mode)
    for key, asset in (("svg", "open-law-lens-icon.svg"), ("symbolic", "open-law-lens-icon-symbolic.svg"), ("png", "open-law-lens-icon.png")):
        result[key] = ((payload / asset).read_bytes(), 0o644)
    return result


def integration(paths: dict[str, Path], data: dict, save) -> None:
    for key, (content, mode) in integration_files(paths, data, paths["source"]).items():
        owned_file(key, paths[key], content, data, save, mode)
    execute(["desktop-file-validate", str(paths["desktop"])])
    refresh_caches(paths)


def refresh_caches(paths: dict[str, Path], *, quiet=False) -> None:
    for command in (["update-desktop-database", str(paths["desktop"].parent)],
                    ["gtk-update-icon-cache", "--force", "--ignore-theme-index", str(paths["svg"].parents[2])]):
        if shutil.which(command[0]):
            if quiet:
                with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                    subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
            else:
                execute(command, check=False)


def active_processes(paths: dict[str, Path]) -> list[int]:
    active = []
    for directory in Path("/proc").glob("[0-9]*"):
        pid = int(directory.name)
        if pid == os.getpid():
            continue
        try:
            if directory.stat().st_uid != os.getuid():
                continue
            cmd = (directory / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
            env = (directory / "environ").read_bytes().split(b"\0")
            is_app = ((str(paths["environment"]) in cmd and "open-law-lens" in cmd)
                      or os.fsencode(owned_target("computer_use", paths)) == (directory / "cmdline").read_bytes().split(b"\0", 1)[0]) or any(
                entry in {f"OPEN_LAW_LENS_ENVIRONMENT={paths['environment']}".encode(),
                          f"OPEN_LAW_LENS_CLI_BIN={paths['environment'] / 'bin/open-law-lens'}".encode()}
                for entry in env)
            if is_app:
                active.append(pid)
        except (OSError, ValueError):
            continue
    return active


def source_changes(source: Path) -> list[str]:
    if not (source / ".git").is_dir():
        return ["Missing or unfamiliar Git checkout"]
    status = execute(["git", "-C", str(source), "status", "--porcelain", "--untracked-files=all", "--ignored"], capture=True).stdout
    changes = [line for line in status.splitlines() if line[3:] != MARKER]
    branches = execute(["git", "-C", str(source), "for-each-ref", "--format=%(refname)", "refs/heads"], capture=True).stdout.splitlines()
    changes.extend(f"Local branch: {branch}" for branch in branches if branch != "refs/heads/open-law-lens-install")
    commits = execute(["git", "-C", str(source), "rev-list", "--branches", "--not", "--remotes"], capture=True).stdout.strip()
    if commits:
        changes.append("Local commits not represented by remote refs")
    return changes


def guard_source_purge(path: Path) -> None:
    """Never interpret research/session/legal-document content as editable source."""
    protected = {"library", "cache", "research", "prior_briefs", "agent-workspaces", "pi-sessions",
                 "saved-answers", "saved_answers", "text_pages", "text_record", "source_map.json",
                 "case_name.txt", "config.json", "auth.json", ".run-metrics", ".venv"}
    for directory, subdirs, names in os.walk(path, followlinks=False):
        subdirs[:] = [name for name in subdirs if name != ".git"]
        if protected.intersection(subdirs) or protected.intersection(names) or any(
                Path(name).suffix.lower() in {".pdf", ".odt", ".doc", ".docx", ".sqlite", ".sqlite3", ".jsonl"}
                for name in names):
            raise MaintenanceError(f"Application runtime or legal-document content; never purge: {directory}")


def remove_tree(path: Path) -> None:
    safe_path(path)
    if path.exists():
        protected = {"text_pages", "text_record", "saved-answers", "case_name.txt", "source_map.json"}
        for directory, subdirs, names in os.walk(path, followlinks=False):
            if protected.intersection(subdirs) or protected.intersection(names):
                raise MaintenanceError(f"User record/document layout detected; never purge: {directory}")
        # Python rmtree is fd-relative/symlink-attack-resistant on supported Linux.
        if not shutil.rmtree.avoids_symlink_attacks:
            raise MaintenanceError("Safe recursive deletion unavailable")
        shutil.rmtree(path)


def uninstall(args) -> int:
    state = safe_path(Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state"))) / "open-law-lens/installer")
    if not (state / "receipt.json").exists():
        raise MaintenanceError("No Open Law Lens receipt; nothing removed")
    with lock(state):
        pending_update(state)
        receipt = state / "receipt.json"
        data = private_json(receipt); paths = receipt_paths(data)
        running = active_processes(paths)
        if running:
            raise MaintenanceError(f"Close Open Law Lens and embedded sessions first (PIDs {running}); no process killed")
        trees = [name for name in ("environment", "python", "tools", "cache") if name in data["created"]]
        for name in trees:
            if paths[name].exists():
                bound(paths[name], data["installation_id"], paths["source"])
        reconcile_bundle(paths, data, lambda: atomic_json(receipt, data), dry_run=args.dry_run)
        bundle_owned = {key: data["files"][key] for key in COMPUTER_USE_FILES if key in data["files"]}
        if data["schema"] == 1:
            legacy = release_hashes(legacy_computer_use_release(platform.machine()))
            bundle_owned = {key: sha for key, sha in legacy.items() if sha in {
                bundle_owned.get(key), data.get("previous_files", {}).get(key)}}
        bundle_owned.update(data.get("computer_use_legacy_owned", {}))
        assert_bundle_contents(active_bundle(paths), bundle_owned, allow_missing=True, allow_mode_repair=True)
        previous = data.get("computer_use_predecessor")
        if previous:
            assert_bundle_contents(paths["tools"] / previous["slot"], release_hashes(previous["release"]),
                                   allow_missing=True, allow_mode_repair=True)
        if paths["tools"].exists():
            slots = {p.name for p in paths["tools"].glob("computer-use.slot-*")}
            if slots - ({previous["slot"]} if previous else set()):
                raise MaintenanceError("Unowned Computer Use slot found; inspect it before uninstalling")
        files = {key: owned_target(key, paths) for key in data["files"] if key not in COMPUTER_USE_FILES}
        for key, path in files.items():
            safe_path(path)
            if path.exists() and digest(path) not in {data["files"][key], data.get("previous_files", {}).get(key)}:
                raise MaintenanceError(f"Owned file changed; refusing removal: {path}")
        for name in trees:
            say("ACTION", f"Remove owned tree: {paths[name]}")
        for key, path in files.items():
            if key != "engine" or args.purge:
                say("ACTION", f"Remove owned file: {path}")
        for name, owned in (("source", "source" in data["created"]), ("config", False),
                            ("maintenance", (paths["maintenance"] / MARKER).exists()), ("state", True)):
            if paths[name].exists():
                remove = args.purge and owned
                say("ACTION" if remove else "OK", f"{'Remove' if remove else 'Retain'}: {paths[name]}")
        changes = None
        if args.purge and "source" in data["created"] and paths["source"].exists():
            bound(paths["source"], data["installation_id"], paths["source"])
            changes = source_changes(paths["source"])
            say("WARN", f"Source changes (including ignored additions): {changes}")
            guard_source_purge(paths["source"])
        if args.purge:
            for name, allowed in (("maintenance", {MARKER, "open_law_lens_maintenance.py"}),
                                  ("state", {"receipt.json", "maintenance.log", "maintenance.lock"})):
                if paths[name].exists() and any(p.name not in allowed for p in paths[name].iterdir()):
                    raise MaintenanceError(f"Unowned maintenance content: {paths[name]}")
        if args.cleanup_packages:
            packages = Packages(data["package_family"])
            names = sorted(set(data.get("introduced_packages", [])) & packages.snapshot())
            if names:
                packages.preview(names, remove=True)
            else:
                say("OK", "No introduced native packages remain to remove")
        else:
            say("WARN", f"Retain shared native dependencies: {data.get('introduced_packages', [])}")
        say("OK", "Case bundles, bookmarks, source records, saved answers and Pi credentials are never removed")
        say("OK", "Pi, Node, supporting packages, credentials and sessions are retained")
        if args.dry_run:
            return 0
        approve("Uninstall Open Law Lens and delete the listed files, including any listed checkout changes?"
                if args.purge else "Remove Open Law Lens and retain its checkout and settings?", "")
        for key, path in files.items():
            if key != "engine":
                path.unlink(missing_ok=True)
        for name in trees:
            remove_tree(paths[name])
        data["phase"] = "uninstalled"; atomic_json(state / "receipt.json", data)
        refresh_caches(paths)
        if args.purge:
            if "source" in data["created"] and paths["source"].exists():
                bound(paths["source"], data["installation_id"], paths["source"])
                if source_changes(paths["source"]) != changes:
                    raise MaintenanceError("Checkout changed since the preview; source retained. Rerun uninstall.")
                guard_source_purge(paths["source"])
                remove_tree(paths["source"])
            if paths["config"].exists():
                say("OK", "Settings retained; installer does not own them")
            if args.cleanup_packages:
                Packages(data["package_family"]).cleanup(data.get("introduced_packages", []))
            if (paths["maintenance"] / MARKER).exists():
                bound(paths["maintenance"], data["installation_id"], paths["source"])
                remove_tree(paths["maintenance"])
            remove_tree(paths["state"])
        say("OK", "Open Law Lens removal finished; retained shared dependencies/documents were not touched")
    return 0


def browser_setup_offer() -> bool:
    with open("/dev/tty", "r") as reader, open("/dev/tty", "w") as writer:
        writer.write("Set up Google Scholar browser recovery? Type yes to continue, or press Enter to skip: ")
        writer.flush()
        return reader.readline().strip() == "yes"


def browser_setup_helper(paths: dict, env: dict, code: str, *, capture: bool = True) -> subprocess.CompletedProcess:
    return execute([str(paths["environment"] / "bin/python"), "-I", "-B", "-c", code],
                   env=env, capture=capture, announce=False, check=False)


def offer_browser_recovery(paths: dict, data: dict, save, env: dict) -> None:
    assert data["phase"] == "complete"
    command = shlex.join([str(paths["command"]), "setup-browser-recovery"])
    say("INFO", f"Check browser recovery later: {command} --check. To change your opt-in, rerun install.sh --repair.")
    # An installer fed by a pipe can still have a controlling tty.
    try:
        with open("/dev/tty", "r") as tty:
            if not tty.isatty():
                return
    except OSError:
        return
    module = "from open_law_lens.browser_recovery_setup import "
    probe = browser_setup_helper(paths, env, module + "local_gnome_wayland; raise SystemExit(not local_gnome_wayland())")
    say("INFO", "Enable Google Scholar recovery using the general Pi package @agent-sh/computer-use-linux. "
                "If missing, it will be installed globally for your Pi user, not privately for Lens. "
                "Skipping disables automated recovery. Setup enables desktop accessibility and lets local software target windows. "
                "GNOME Wayland recovery requires Linux Computer Use Window Control to be active. "
                "A sign-out may be needed; Lens will not sign you out.")
    outcomes = data.setdefault("optional_setup", {})
    if not browser_setup_offer():
        outcomes["browser_recovery"] = "skipped"; save()
        return
    pi = discover_pi(paths, env)
    if not pi:
        raise MaintenanceError("Install Pi before enabling Google Scholar recovery.")
    outcomes["browser_recovery"] = "requested"; save()
    present = browser_setup_helper(paths, env, "import os; from open_law_lens.computer_use_mcp import pi_computer_use_path; "
                                   "raise SystemExit(not pi_computer_use_path(os.environ).is_file())")
    if present.returncode:
        execute([*pi, "install", "npm:@agent-sh/computer-use-linux"], env=env, cwd=paths["state"])
    if probe.returncode:
        say("INFO", f"Pi package selected. Check recovery in your local desktop session: {command} --check")
        return
    result = browser_setup_helper(paths, env, "import json; " + module + "check; print(json.dumps(check()))")
    if result.returncode:
        raise MaintenanceError("Browser recovery check could not run")
    report = json.loads(result.stdout)
    family = data["package_family"]
    allowed = {"at-spi2-core", "xdg-desktop-portal", "xdg-desktop-portal-gnome", "wl-clipboard", "gnome-shell",
               "libglib2.0-bin" if family == "apt" else "glib2"}
    needed = report.get("missing_packages")
    if needed:
        if report["package_family"] != family or not isinstance(needed, list) or not set(needed) <= allowed:
            raise MaintenanceError("Unrecognized browser recovery package list")
        packages = Packages(family)
        before = packages.snapshot()
        names = sorted(set(needed) - before)
        if names:
            packages.preview(names)
            approve("Install only the previewed missing browser recovery packages? sudo may ask separately.")
            try:
                execute(["sudo", "apt-get" if family == "apt" else "dnf", "install", *names])
            finally:
                data["introduced_packages"] = sorted(set(data.get("introduced_packages", [])) | (packages.snapshot() - before)); save()
    setup = browser_setup_helper(paths, env, module + "setup, print_report; "
                                 "r=setup(confirmed=True); print_report(r); raise SystemExit(r['status']!='ready')", capture=False)
    outcomes["browser_recovery"] = "ready" if setup.returncode == 0 else "not_ready"; save()


def continue_pi_install(label: str = "Pi") -> bool:
    """EOF/interrupt ends optional work; skip declines just this offer."""
    with open("/dev/tty", "r") as reader, open("/dev/tty", "w") as writer:
        ending = "finish" if label == "Pi" else "decline"
        writer.write(f"Press Enter to install {label}, or type skip to {ending}: ")
        writer.flush()
        answer = reader.readline()
        if not answer:
            raise MaintenanceError("Optional setup ended (EOF)")
        return not answer.strip()


def install_optional_pi(env: dict[str, str]) -> None:
    """Run the official installer only after Open Law Lens has finished; no GUI handoff."""
    with tempfile.TemporaryDirectory(prefix="open-law-lens-optional-pi-") as directory:
        script = Path(directory) / "install.sh"
        execute(["curl", "--fail", "--location", "--proto", "=https", "--tlsv1.2",
                 "https://pi.dev/install.sh", "--output", str(script)], env=env, announce=False)
        with open("/dev/tty", "r+b", buffering=0) as tty:
            subprocess.run(["sh", str(script)], cwd=directory, env=env,
                           stdin=tty, stdout=tty, stderr=tty, check=True)


def discover_pi(paths: dict[str, Path], env: dict[str, str]) -> list[str]:
    # Same app-owned selection as RPC/GUI; no credential or model probe.
    code = ("import json,os,shutil; from open_law_lens.pi_runtime import pi_command; "
            "c=pi_command(); print(json.dumps(c if os.access(c[-1],os.X_OK) "
            "or shutil.which(c[-1]) else []))")
    result = execute([str(paths["environment"] / "bin/python"), "-I", "-B", "-c", code],
                     env=env, capture=True, announce=False)
    command = json.loads(result.stdout)
    if not isinstance(command, list) or not all(isinstance(c, str) and c for c in command):
        raise MaintenanceError("Cannot discover Pi launcher")
    return command


def offer_pi_install(paths: dict[str, Path], data: dict, save, env: dict[str, str]) -> None:
    assert data["phase"] == "complete"
    outcomes = data.setdefault("optional_setup", {})
    try:
        command = discover_pi(paths, env)
        if command:
            say("OK", "Pi is already installed; retained without updating.")
            outcomes["pi"] = "existing"; save()
        else:
            say("INFO", "For AI features, install Pi next. This is optional.")
            if not continue_pi_install():
                outcomes["pi"] = "skipped"; save()
                say("OK", "Pi skipped. You can install it later.")
                return
            outcomes["pi"] = "started"; save()
            install_optional_pi(env)
            command = discover_pi(paths, env)  # No new shell/PATH reload needed.
            outcomes["pi"] = "installed" if command else "not discovered"; save()
            if not command:
                raise MaintenanceError("Pi launcher was not discovered after installation")
    except (Exception, KeyboardInterrupt):
        outcomes["stopped"] = True; save()
        raise
    finally:
        print("Next: use /login in Pi, then choose an available model in Open Law Lens Settings.", flush=True)


def fresh_destinations(paths: dict[str, Path]) -> None:
    for name in ("source", "environment", "python", "tools", "cache", "maintenance",
                 "command", "uninstall_command", "desktop", "svg", "symbolic", "png"):
        if paths[name].exists():
            raise MaintenanceError(f"Unowned destination already exists: {paths[name]}")
    if paths["state"].exists():
        for path in paths["state"].iterdir():
            safe_path(path)
            if path.name != "maintenance.lock" or not path.is_file() or path.stat().st_size or path.stat().st_mode & 0o077:
                raise MaintenanceError("Unowned nonempty maintenance state; refusing takeover")


def install(args) -> int:
    if os.getuid() == 0:
        raise MaintenanceError("Run as the desktop user, not root; sudo is only for approved native transactions")
    welcome()
    say("CHECK", "1/8 Platform, permissions and destinations")
    family = detect_platform()
    source = Path(args.source_dir or Path.home() / "OpenLawLens")
    existing_receipt = safe_path(Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state")))
                                 / "open-law-lens/installer/receipt.json")
    if not args.source_dir and existing_receipt.exists():
        source = receipt_paths(private_json(existing_receipt))["source"]
    paths = layout(source)
    receipt = paths["state"] / "receipt.json"
    say("CHECK", "2/8 Proposed changes (no Open Law Lens binary package, no sibling projects)")
    for name, path in paths.items():
        print(f"  {name}: {path}")
    print("  Optional Scholar recovery uses the general Pi Linux Computer Use package; no Lens binary is installed.")
    pending_update(paths["state"])
    if args.dry_run:
        if receipt.exists():
            data = private_json(receipt); validate_receipt(data, paths)
        else:
            fresh_destinations(paths)
        Packages(family).preview(Packages(family).missing())
        say("OK", "Dry-run only; Pi is optional and not required to install Open Law Lens")
        return 0
    if not receipt.exists():
        fresh_destinations(paths)
    with lock(paths["state"]):
        pending_update(paths["state"])
        if receipt.exists():
            data = private_json(receipt); validate_receipt(data, paths)
            if not args.repair:
                engine = shlex.quote(str(paths["maintenance"] / "open_law_lens_maintenance.py"))
                raise MaintenanceError(f"Previous installation found. For a fresh install, run /usr/bin/python3 -I {engine} uninstall --purge and then run Install again.")
        else:
            # A canceled first approval leaves only our empty lock. Reuse its
            # inode under the lock; unlinking it could split concurrency.
            fresh_destinations(paths)
            approve("Continue with these paths. Dependency installation has a separate confirmation. Pi is optional.", "")
            ref = os.environ.get("OPEN_LAW_LENS_INSTALL_REF") or "main"
            if not re.fullmatch(r"main|[0-9a-f]{40}", ref):
                raise MaintenanceError("Source ref must be main or a full commit")
            data = {"schema": SCHEMA, "installation_id": uuid.uuid4().hex, "phase": "preflight",
                    "paths": {key: str(value) for key, value in paths.items()}, "source_ref": ref,
                    "created": [], "files": {}, "tool_versions": {}, "package_family": family,
                    "introduced_packages": os.environ.get("OPEN_LAW_LENS_BOOTSTRAP_PACKAGES", "").split(), "config_created": False,
                    "pi_agent_dir": str(Path(os.environ.get("PI_CODING_AGENT_DIR") or Path.home() / ".pi/agent").expanduser().absolute())}
        def save():
            atomic_json(receipt, data)
        def stage(name: str):
            data["phase"] = name; save()
            log = paths["state"] / "maintenance.log"
            safe_path(log)
            fd = os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w") as stream:
                info = os.fstat(stream.fileno())
                if info.st_mode & 0o077 or info.st_nlink != 1:
                    raise MaintenanceError("Unsafe maintenance log")
                stream.write(f"{int(time.time())} phase={name}\n")
        if data.get("computer_use_journal"):
            if active_processes(paths):
                raise MaintenanceError("Close Open Law Lens and embedded sessions before reconciling Computer Use")
            reconcile_bundle(paths, data, save)
        save()
        try:
            # Durable maintenance precedes packages/source so early failures are removable.
            if not paths["maintenance"].exists():
                paths["maintenance"].mkdir(parents=True, mode=0o700)
                marker(paths["maintenance"], data["installation_id"], paths["source"])
            bound(paths["maintenance"], data["installation_id"], paths["source"])
            if "maintenance" not in data["created"]:
                data["created"].append("maintenance"); save()
            owned_file("engine", paths["maintenance"] / "open_law_lens_maintenance.py", Path(__file__).read_bytes(), data, save, 0o755)
            partial_uninstall = ("#!/bin/sh\n# Installed maintenance works even when the source is missing.\n"
                                 f"exec /usr/bin/python3 -I {shell_value(paths['maintenance'] / 'open_law_lens_maintenance.py')} uninstall \"$@\"\n")
            owned_file("uninstall_command", paths["uninstall_command"], partial_uninstall.encode(), data, save, 0o755)
            say("CHECK", "3/8 Native dependencies")
            stage("native")
            packages = Packages(family)
            before = set(data.get("packages_before", packages.snapshot()))
            data["packages_before"] = sorted(before); save()
            try:
                needed = set(packages.missing())
                abi_packages = {"apt": {"girepository-2.0": "libgirepository-2.0-dev", "gtk4": "gir1.2-gtk-4.0", "libadwaita-1": "gir1.2-adw-1"},
                                "dnf": {"girepository-2.0": "glib2-devel", "gtk4": "gtk4", "libadwaita-1": "libadwaita"}}
                if shutil.which("pkg-config"):
                    for library, minimum in (("girepository-2.0", "2.80"), ("gtk4", "4.10"), ("libadwaita-1", "1.4")):
                        if not native_meets(library, minimum):
                            needed.add(abi_packages[family][library])
                packages.install(sorted(needed))
            finally:
                data["introduced_packages"] = sorted(set(data.get("introduced_packages", [])) | (packages.snapshot() - before)); save()
            # Explicit ABI checks catch installed-but-insufficient native libraries.
            for library, minimum in (("girepository-2.0", "2.80"), ("gtk4", "4.10"), ("libadwaita-1", "1.4")):
                if not native_meets(library, minimum):
                    raise MaintenanceError(f"Native {library} requires {minimum}+. No blanket upgrade; correct official repositories before reinstalling")
            say("CHECK", "4/8 Editable Git source")
            stage("source")
            if paths["source"].exists():
                bound(paths["source"], data["installation_id"], paths["source"])
                if not (paths["source"] / ".git").exists():
                    raise MaintenanceError("Incomplete source destination; inspect before retry; no reset/clean")
            else:
                paths["source"].parent.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(prefix=".open-law-lens-clone-", dir=paths["source"].parent) as temp:
                    clone = Path(temp) / "source"
                    execute(["git", "clone", REPOSITORY, str(clone)])
                    execute(["git", "-C", str(clone), "switch", "--create", "open-law-lens-install",
                             "origin/main" if data["source_ref"] == "main" else data["source_ref"]])
                    marker(clone, data["installation_id"], paths["source"])
                    if "source" not in data["created"]:
                        data["created"].append("source"); save()
                    os.rename(clone, paths["source"])
            revision = execute(["git", "-C", str(paths["source"]), "rev-parse", "HEAD"], capture=True).stdout.strip()
            data["source_revision"] = revision; save(); say("OK", f"Actual source commit: {revision}")
            for asset in ("uv.lock", "scripts/open_law_lens_maintenance.py", ".pi/SYSTEM.md"):
                if not (paths["source"] / asset).is_file():
                    raise MaintenanceError(f"Installation revision lacks {asset}")
            # Source-independent maintenance was already installed before cloning.
            values = {"ENGINE": shell_value(paths["maintenance"] / "open_law_lens_maintenance.py")}
            owned_file("uninstall_command", paths["uninstall_command"], render(
                (paths["source"] / "scripts/desktop/open-law-lens-uninstall.sh.in").read_text(), values), data, save, 0o755)
            stage("environment")
            try:
                verify_environment(paths, data["installation_id"])
            except (MaintenanceError, OSError, ValueError, subprocess.SubprocessError):
                synchronize(paths, data, save)
            else:
                say("CHECK", "5/8 uv and managed Python (existing)")
                say("CHECK", "6/8 Locked editable Python dependencies (current)")
            env = desktop_environment(paths, data)
            python = str(paths["environment"] / "bin/python")
            execute([python, "-B", str(paths["source"] / "scripts/standalone-runtime.py"), "--check"], env=env)
            version = execute([python, "--version"], env=env, capture=True)
            data["tool_versions"]["python"] = version.stdout.strip(); save()
            say("CHECK", "7/8 Desktop entry, existing icons and commands")
            stage("desktop"); integration(paths, data, save)
            say("CHECK", "8/8 Final Open Law Lens checks (no Pi or AI account required)")
            verify_environment(paths, data["installation_id"])
            execute(["/bin/sh", "-n", str(paths["command"])], env=env, capture=True)
            execute([str(paths["environment"] / "bin/open-law-lens"), "--help"], env=env, capture=True)
            data.setdefault("optional_setup", {}).setdefault("browser_recovery", "skipped")
            stage("complete")
            say("OK", INSTALL_SUCCESS)
        except (Exception, KeyboardInterrupt):
            say("FAIL", f"Incomplete at {data['phase']}; owned changes retained, credentials not rolled back")
            print(f"Before reinstalling: /usr/bin/python3 -I {shlex.quote(str(paths['maintenance'] / 'open_law_lens_maintenance.py'))} uninstall --purge\n"
                  f"Receipt: {receipt}")
            raise
        # Open Law Lens is already complete. Optional third-party work must never change
        # that result or require resuming the Open Law Lens install.
        try:
            offer_pi_install(paths, data, save, env)
            if data.get("optional_setup", {}).get("pi") in {"installed", "existing"}:
                offer_browser_recovery(paths, data, save, env)
        except (Exception, KeyboardInterrupt) as exc:
            say("WARN", f"Optional Pi/browser recovery setup stopped: {exc}. Open Law Lens remains installed.")
    return 0


def run_environment(args) -> int:
    state = update_state()
    pending_update(state)
    if args.operation == "sync" and "--dev" in args.arguments:
        args.dev = True
        args.arguments.remove("--dev")
    with lock(state, shared=args.operation != "sync") as lease:
        pending_update(state)
        receipt = state / "receipt.json"
        data = private_json(receipt); paths = receipt_paths(data)
        if args.project and safe_path(Path(args.project)) != paths["source"]:
            raise MaintenanceError("Helper checkout differs from receipt-bound source")
        if data["phase"] != "complete":
            raise MaintenanceError("Installation is incomplete or removed; uninstall and install again")
        if data.get("computer_use_journal"):
            if args.operation != "sync" or active_processes(paths):
                raise MaintenanceError("Finish pending Computer Use maintenance before launching")
            reconcile_bundle(paths, data, lambda: atomic_json(receipt, data))
        if args.operation == "sync":
            if active_processes(paths):
                raise MaintenanceError("Close the app and child processes before syncing")
            synchronize(paths, data, lambda: atomic_json(receipt, data), dev=args.dev)
            return 0
        verify_environment(paths, data["installation_id"])
        if args.operation == "check":
            say("OK", "Environment bound, dependency contract current; no provisioning")
            return 0
        return exec_environment(args, paths, data, lease)


def exec_environment(args, paths, data, lease) -> int:
    command = list(args.arguments)
    if command and command[0] == "--":
        command.pop(0)
    if not command:
        command = ["open-law-lens"]
    name = command[0]
    if Path(name).name != name or not (paths["environment"] / "bin" / name).is_file():
        raise MaintenanceError("Run selects an installed environment command by name")
    executable = paths["environment"] / "bin" / name
    if not os.access(executable, os.X_OK):
        raise MaintenanceError("Selected environment command is not executable")
    env = desktop_environment(paths, data)
    env.update(UV_PROJECT_ENVIRONMENT=str(paths["environment"]),
               UV_PYTHON_INSTALL_DIR=str(paths["python"]), UV_CACHE_DIR=str(paths["cache"] / "uv"),
               UV_NO_SYNC="1", UV_PYTHON_DOWNLOADS="never", UV_OFFLINE="1")
    os.umask(0o077)
    os.chdir(paths["source"])
    env["OPEN_LAW_LENS_PUBLIC_LEASE"] = str(paths["state"] / "maintenance.lock")
    # Avoid timestamp-based bytecode from the pre-update checkout or runtime.
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONPYCACHEPREFIX=str(paths["cache"] / "public-pycache"))
    os.set_inheritable(lease, True)
    os.execve(executable, [str(executable), *command[1:]], env)
    return 0


# Public editable updates. This section uses only the system Python standard
# library; the downloaded bootstrap and installed engine are standalone files.
UPDATE_BRANCH = "open-law-lens-install"
UPDATE_ENGINE = "open_law_lens_maintenance.py"
UPDATE_FILES = frozenset({"command", "uninstall_command", "desktop", "svg", "symbolic", "png", "engine"})
UPDATE_REF = "refs/heads/main"
UPDATE_JOURNAL = "update.json"
UPDATE_ERRORS = (MaintenanceError, OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError)


def update_state() -> Path:
    return safe_path(Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "open-law-lens/installer")


def pending_update(state: Path) -> None:
    journal = state / UPDATE_JOURNAL
    if journal.exists() or journal.is_symlink():
        raise MaintenanceError("An update was interrupted. Close the app and run --resume-update from the installer.")


def update_hash(path: Path, *, executable: bool = False) -> str:
    safe_path(path)
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
            or info.st_mode & 0o022 or (executable and not info.st_mode & 0o100)):
        raise MaintenanceError("An installer-owned file was replaced or has unsafe permissions.")
    return digest(path)


def update_owned(paths, key):
    target = paths["maintenance"] / UPDATE_ENGINE if key == "engine" else paths[key]
    return update_hash(target, executable=key in {"engine", "command", "uninstall_command"})


def update_receipt():
    data = private_json(update_state() / "receipt.json")
    paths = receipt_paths(data)
    if data["phase"] != "complete" or not UPDATE_FILES <= data["files"].keys():
        raise MaintenanceError("The public installation is incomplete. Finish installation before updating.")
    if data.get("computer_use_journal"):
        raise MaintenanceError("Finish pending Computer Use maintenance before updating.")
    if data.get("source_ref") != "main":
        raise MaintenanceError("This installation is pinned, not following official main.")
    if not re.fullmatch(r"[0-9a-f]{40}", data.get("source_revision", "")):
        raise MaintenanceError("The installation has no valid recorded revision.")
    for key in ("source", "environment", "python", "cache", "tools", "maintenance"):
        if key not in data["created"]:
            raise MaintenanceError("The receipt does not own the complete installation.")
        bound(paths[key], data["installation_id"], paths["source"])
    if paths["source"] in (paths["environment"], paths["state"]):
        raise MaintenanceError("The installation paths are not independent.")
    return paths, data


def update_binding(paths, args):
    if args.project is not None:
        if Path(args.project) != paths["source"] or Path(args.prefix or "") != paths["environment"]:
            raise MaintenanceError("The running app does not belong to the public installation.")
        if Path(__file__).resolve() != paths["maintenance"] / UPDATE_ENGINE:
            raise MaintenanceError("Run the installed maintenance engine.")


def update_git(cwd, *argv, limit=4 * 1024 * 1024, timeout=20, transport="file", code=0, lease=None,
               message="Git could not verify this checkout. No source changes were accepted."):
    # Ignore caller, user and system Git settings. Worktree-local settings are
    # independently allowlisted before running commands in the live checkout.
    env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "HOME": str(cwd),
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "/bin/false", "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_REPLACE_OBJECTS": "1", "GIT_ATTR_NOSYSTEM": "1",
           "GIT_CEILING_DIRECTORIES": str(cwd.parent)}
    command = ["/usr/bin/git", "-c", "core.hooksPath=/dev/null", "-c", "credential.helper=",
               "-c", "http.followRedirects=false", "-c", "core.attributesFile=/dev/null", "-c", "protocol.allow=never", "-c",
               f"protocol.{transport}.allow=always", *argv]
    deadline = time.monotonic() + timeout
    with subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, start_new_session=True,
                          pass_fds=() if lease is None else (lease,)) as process:
        result = bytearray()
        try:
            while True:
                left = deadline - time.monotonic()
                if left <= 0 or not select.select([process.stdout], [], [], left)[0]:
                    raise MaintenanceError(message)
                chunk = os.read(process.stdout.fileno(), 65536)
                if not chunk:
                    break
                result.extend(chunk)
                if len(result) > limit:
                    raise MaintenanceError(message)
            if process.wait(timeout=max(0, deadline - time.monotonic())) != code:
                raise MaintenanceError(message)
        except subprocess.TimeoutExpired:
            raise MaintenanceError(message) from None
        finally:
            if process.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
    return bytes(result)


def update_checkout(source: Path, revisions, *, stage=False):
    gitdir = source / ".git"
    if gitdir.is_symlink() or not gitdir.is_dir():
        raise MaintenanceError("This is not the installer’s Git checkout.")
    for name in ("MERGE_HEAD", "REBASE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_START", "rebase-merge",
                 "rebase-apply", "sequencer", "index.lock", "commondir", "config.worktree", "shallow",
                 "objects/info/alternates", "info/grafts", "info/attributes"):
        if os.path.lexists(gitdir / name):
            raise MaintenanceError("Finish the Git operation or remove unsupported checkout customization before updating.")
    for name in ("objects", "objects/pack", "refs", "refs/heads", "refs/remotes"):
        safe_path(gitdir / name)
    for name in ("HEAD", "index", "config"):
        update_hash(gitdir / name)
    fields = update_git(source, "config", "--local", "--no-includes", "--null", "--list", limit=16384)
    allowed = re.compile(rb"(?:core\.(?:repositoryformatversion|filemode|bare|logallrefupdates)|"
                         rb"remote\.origin\.(?:url|fetch)|branch\.[^.]+\.(?:remote|merge)|user\.(?:name|email))\Z")
    settings = {}
    for item in fields.rstrip(b"\0").split(b"\0"):
        key, sep, value = item.partition(b"\n")
        if not sep or not allowed.fullmatch(key) or key in settings:
            raise MaintenanceError("Custom Git configuration prevents a safe automatic update.")
        settings[key] = value
    if settings.get(b"core.filemode") != b"true" or settings.get(b"core.bare") != b"false":
        raise MaintenanceError("The checkout’s Git settings are not compatible with automatic updates.")
    if stage and any(not key.startswith(b"core.") for key in settings):
        raise MaintenanceError("The staged checkout was customized.")
    if not stage:
        origin = settings.get(b"remote.origin.url")
        if origin not in {REPOSITORY.encode(), (REPOSITORY.rstrip("/") + ".git").encode()}:
            raise MaintenanceError("The checkout does not use the official origin.")
        if update_git(source, "symbolic-ref", "-q", "HEAD", message="Restore the installer branch before updating.").strip() != f"refs/heads/{UPDATE_BRANCH}".encode():
            raise MaintenanceError("Switch back to the installer branch before updating.")
    head = update_git(source, "rev-parse", "HEAD", limit=128).decode("ascii").strip()
    if head not in revisions:
        raise MaintenanceError("The checkout is not at the recorded revision (local commits or an unexpected Git change).")
    if any(not entry.startswith(b"H ") for entry in update_git(source, "ls-files", "-v", "-z").split(b"\0") if entry):
        raise MaintenanceError("Git index flags prevent a reliable cleanliness check.")
    dirty = update_git(source, "status", "--porcelain=v1", "-z", "--untracked-files=normal", "--ignore-submodules=none")
    allowed_dirty = {b"", b"?? " + os.fsencode(MARKER)} if not stage else {b""}
    if set(dirty.split(b"\0")) - allowed_dirty:
        raise MaintenanceError("The checkout has staged, edited, or untracked files. Keep them and update manually.")
    return head


def update_tip(neutral: Path) -> str:
    result = update_git(neutral, "ls-remote", "--exit-code", "--refs", REPOSITORY, UPDATE_REF,
                        transport="https" if REPOSITORY.startswith("https://") else "file", limit=256,
                        message="Couldn’t check GitHub. Check your connection and try again.")
    tip, _, ref = result.partition(b"\t")
    if not re.fullmatch(rb"[0-9a-f]{40}", tip) or ref != UPDATE_REF.encode() + b"\n":
        raise MaintenanceError("GitHub did not return official main.")
    return tip.decode("ascii")


def update_tree(candidate, revision):
    entries = {}
    for entry in update_git(candidate, "ls-tree", "-r", "-z", revision).split(b"\0"):
        if not entry:
            continue
        metadata, name = entry.split(b"\t", 1)
        entries[os.fsdecode(name)] = metadata.split(b" ", 1)[0]
    return entries


def update_collisions(source, candidate, base, target):
    before, after = (update_tree(candidate, revision) for revision in (base, target))
    if any(MARKER in Path(name).parts or ".venv" in Path(name).parts or mode not in {b"100644", b"100755"}
           for name, mode in after.items()):
        raise MaintenanceError("The incoming revision contains unsupported links, modules, or installer paths.")
    for name in after.keys() - before.keys():
        parts = Path(name).parts
        for i in range(1, len(parts) + 1):
            relative = Path(*parts[:i]); live = source / relative
            if relative.as_posix() in before:
                break  # A tracked file being replaced; cleanliness was already checked.
            try:
                kind = live.lstat().st_mode
            except FileNotFoundError:
                break
            if i == len(parts) or not stat.S_ISDIR(kind):
                raise MaintenanceError("Incoming source would overwrite a local or ignored path. Preserve it and update manually.")


def update_candidate(work, paths, base, target):
    candidate = work / "source"
    candidate.mkdir(mode=0o700)
    update_git(candidate, "init", "--quiet", "--template=")
    update_git(candidate, "fetch", "--quiet", "--no-tags", "--no-auto-maintenance", REPOSITORY,
               UPDATE_REF, timeout=100, transport="https" if REPOSITORY.startswith("https://") else "file",
               message="Couldn’t download official main. Check your connection and try again.")
    if update_git(candidate, "rev-parse", "FETCH_HEAD", limit=128).strip() != target.encode():
        raise MaintenanceError("Official main changed while checking. Check again before updating.")
    update_git(candidate, "merge-base", "--is-ancestor", base, target,
               message="Official main is not a fast-forward from the installed revision.")
    update_collisions(paths["source"], candidate, base, target)
    update_git(candidate, "checkout", "--quiet", "--detach", target)
    if not all((candidate / name).is_file() for name in ("pyproject.toml", "uv.lock", f"scripts/{UPDATE_ENGINE}")):
        raise MaintenanceError("The candidate is missing installer or dependency files.")
    return candidate


def update_old(paths, data):
    base = data["source_revision"]
    for key in UPDATE_FILES:
        if update_owned(paths, key) != data["files"][key]:
            raise MaintenanceError(f"The installed {key.replace('_', ' ')} was modified. No update was applied.")
    update_checkout(paths["source"], {base})
    contract = verify_environment(paths, data["installation_id"])
    if (contract.get("source") != str(paths["source"]) or contract.get("schema") != 1
            or not isinstance(contract.get("dev"), bool)
            or data.get("dependency_fingerprint") != contract["fingerprint"]):
        raise MaintenanceError("The installed dependency contract changed. No update was applied.")
    return contract


def update_probe(command, *, cwd, env, timeout=30, message, lease=None):
    try:
        subprocess.run([str(arg) for arg in command], cwd=cwd, env=env, check=True, timeout=timeout,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       pass_fds=() if lease is None else (lease,))
    except (OSError, subprocess.SubprocessError):
        raise MaintenanceError(message) from None


def update_uv(paths):
    for name in (paths["tools"] / "uv", shutil.which("uv"), Path.home() / ".local/bin/uv"):
        if not name or not os.access(name, os.X_OK):
            continue
        uv = Path(name).resolve()
        try:
            result = subprocess.run([str(uv), "--version"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, timeout=5, check=True)
        except (OSError, subprocess.SubprocessError):
            continue
        match = re.match(rb"uv (\d+)\.(\d+)\.(\d+)\b", result.stdout)
        if match and tuple(map(int, match.groups())) >= (0, 11, 8):
            return uv
    raise MaintenanceError("A compatible uv (0.11.8 or newer) is required. Install it explicitly and check again.")


def update_interpreter(paths):
    original = (paths["environment"] / "bin/python").resolve(strict=True)
    if paths["python"] not in original.parents:
        raise MaintenanceError("The bound managed Python was changed. Repair it before retrying.")
    return original


def update_sync(paths, source, environment, dev, *, offline, interpreter=None, lease=None):
    original = update_interpreter(paths) if interpreter is None else safe_path(Path(interpreter))
    if paths["python"] not in original.parents or not os.access(original, os.X_OK):
        raise MaintenanceError("The bound managed Python was changed. Repair it before retrying.")
    uv = update_uv(paths)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(source.parent), "LANG": "C.UTF-8",
           "UV_PROJECT_ENVIRONMENT": str(environment), "UV_CACHE_DIR": str(paths["cache"] / "uv"),
           "UV_PYTHON_INSTALL_DIR": str(paths["python"]), "UV_PYTHON_DOWNLOADS": "never"}
    command = [uv, "--no-config", "sync", "--project", source, "--python", original, "--managed-python",
               "--locked", "--no-default-groups"]
    if dev:
        command += ["--group", "dev"]
    if offline:
        command += ["--offline"]
        env["HOME"] = str(paths["state"])
    update_probe(command, cwd=source, env=env, timeout=900, lease=lease,
                 message="Locked dependency sync failed. Check uv, disk space and the documented native build prerequisites.")


def update_smoke(source, python, workspace, *, staged=False):
    # Do not inherit app paths, credentials, display or session bus. -B avoids
    # touching the live checkout during a check. Import the candidate explicitly
    # when reusing the existing editable runtime.
    home = workspace / "smoke-home"
    home.mkdir(mode=0o700, exist_ok=True)
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
           **{f"XDG_{kind}_HOME": str(home / kind.lower()) for kind in ("CONFIG", "CACHE", "DATA", "STATE")}}
    no_cache = [python, "-B", "-X", f"pycache_prefix={workspace / 'smoke-bytecode'}"]
    update_probe([*no_cache, "-c", "import runpy; runpy.run_path('scripts/standalone-runtime.py', run_name='__main__')",
                  "--validate" if staged else "--check"], cwd=source, env=env,
                 message="The candidate’s GTK/runtime check failed. Check the documented native prerequisites.")
    update_probe([*no_cache, *([] if staged else ["-I"]), "-c", "from open_law_lens import __file__ as package; "
                  "from pathlib import Path; assert Path(package).resolve().parent.parent == Path.cwd()"],
                 cwd=source, env=env, message="The runtime does not select the prepared source.")
    command = ([*no_cache, "-c", "from open_law_lens.cli import main; raise SystemExit(main())"] if staged
               else [*no_cache, python.with_name("open-law-lens")])
    update_probe([*command, "--help"], cwd=source, env=env, message="The app command failed its --help smoke test.")


def update_prepare(paths, data, work, base, target):
    contract = update_old(paths, data)
    if data["source_revision"] != base or not re.fullmatch(r"[0-9a-f]{40}", target) or base == target:
        raise MaintenanceError("The approved update no longer matches the installation. Check again.")
    candidate = update_candidate(work, paths, base, target)
    new_fingerprint = fingerprint(candidate)
    changed = new_fingerprint != contract["fingerprint"]
    runtime = work / "environment" if changed else paths["environment"]
    interpreter = str(update_interpreter(paths)) if changed else None
    if changed:
        update_sync(paths, candidate, runtime, contract["dev"], offline=False, interpreter=interpreter)
    update_smoke(candidate, runtime / "bin/python", work, staged=True)
    payload = update_payload(paths, data, candidate)
    desktop = work / "candidate.desktop"
    desktop.write_bytes(payload["desktop"][0])
    launcher = work / "candidate.sh"
    launcher.write_bytes(payload["command"][0])
    update_probe(["/bin/sh", "-n", launcher], cwd=work, env={"PATH": "/usr/bin:/bin"},
                 message="The candidate launcher is not valid.")
    update_probe(["/usr/bin/desktop-file-validate", desktop], cwd=work, env={"PATH": "/usr/bin:/bin"},
                 message="The candidate’s desktop entry is not valid.")
    return runtime, {"schema": 1, "installation_id": data["installation_id"], "base": base, "target": target,
                     "old_fingerprint": contract["fingerprint"], "fingerprint": new_fingerprint, "dev": contract["dev"],
                     "managed_python": interpreter,
                     "old_files": {key: data["files"][key] for key in UPDATE_FILES}, "phase": "prepared",
                     "files": {key: hashlib.sha256(value[0]).hexdigest() for key, value in payload.items()},
                     "work": work.name}


def update_payload(paths, data, candidate):
    files = integration_files(paths, data, candidate)
    files["engine"] = ((candidate / "scripts" / UPDATE_ENGINE).read_bytes(), 0o755)
    return files


def update_publish(target, content, mode):
    safe_path(target)
    fd, name = tempfile.mkstemp(dir=target.parent, prefix=".update-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content); stream.flush(); os.fchmod(stream.fileno(), mode); os.fsync(stream.fileno())
        os.replace(name, target)
        update_fsync(target.parent)
    finally:
        Path(name).unlink(missing_ok=True)


def update_fsync(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def update_journal(paths, plan, phase):
    plan["phase"] = phase
    atomic_json(paths["state"] / UPDATE_JOURNAL, plan)
    update_fsync(paths["state"])


def update_apply(paths, plan, lease, *, presenter_pid=None):
    pending_update(paths["state"])
    paths, data = update_receipt()
    if any(pid != presenter_pid for pid in active_processes(paths)):
        raise MaintenanceError("Close other app instances and their child processes before updating.")
    contract = update_old(paths, data)
    if (data["source_revision"] != plan["base"] or data["installation_id"] != plan["installation_id"]
            or contract["fingerprint"] != plan["old_fingerprint"] or contract["dev"] != plan["dev"]
            or (plan["managed_python"] is not None and str(update_interpreter(paths)) != plan["managed_python"])
            or any(data["files"][key] != plan["old_files"][key] for key in UPDATE_FILES)):
        raise MaintenanceError("The installation changed after preparation. Check again.")
    update_collisions(paths["source"], paths["state"] / plan["work"] / "source", plan["base"], plan["target"])
    update_journal(paths, plan, "prepared")
    update_continue(paths, data, plan, lease, presenter_pid=presenter_pid)


def update_continue(paths, data, plan, lease, *, presenter_pid=None):
    # This function runs only under the exclusive lease. Validate both sides of
    # each atomic publication so the same journal can resume after a crash.
    phase = plan["phase"]
    phases = ("prepared", "engine", "source", "runtime", "integration", "receipt")
    base, target = plan["base"], plan["target"]
    if (plan.get("schema") != 1 or phase not in phases or plan["installation_id"] != data["installation_id"]
            or not re.fullmatch(r"update-[a-z0-9_]+", plan["work"])
            or not all(re.fullmatch(r"[a-f0-9]{40}", rev) for rev in (base, target)) or base == target
            or not all(re.fullmatch(r"[a-f0-9]{64}", plan[key]) for key in ("old_fingerprint", "fingerprint"))
            or not isinstance(plan["dev"], bool) or any(set(plan[key]) != UPDATE_FILES for key in ("old_files", "files"))):
        raise MaintenanceError("Unrecognized update journal. No recovery changes made.")
    changed = plan["old_fingerprint"] != plan["fingerprint"]
    if changed:
        interpreter = Path(plan["managed_python"])
        if not interpreter.is_absolute() or paths["python"] not in interpreter.parents:
            raise MaintenanceError("The update journal does not select the bound managed Python.")
    work = safe_path(paths["state"] / plan["work"])
    candidate = safe_path(work / "source")
    update_checkout(candidate, {target}, stage=True)
    payload = update_payload(paths, data, candidate)
    if (fingerprint(candidate) != plan["fingerprint"]
            or {key: hashlib.sha256(value[0]).hexdigest() for key, value in payload.items()} != plan["files"]):
        raise MaintenanceError("The prepared update changed; recovery stopped.")
    index = phases.index(phase)
    old_meta = data["source_revision"] == base and data["dependency_fingerprint"] == plan["old_fingerprint"]
    new_meta = data["source_revision"] == target and data["dependency_fingerprint"] == plan["fingerprint"]
    if not old_meta and not (phase == "receipt" and new_meta):
        raise MaintenanceError("The installed receipt changed; recovery stopped.")
    for key in UPDATE_FILES:
        old, new = (plan[field][key] for field in ("old_files", "files"))
        if index == 5 or key == "engine" and index >= 2:
            acceptable = {new}
        elif index == 4 or key == "engine" and index == 1:
            acceptable = {old, new}
        else:
            acceptable = {old}
        if update_owned(paths, key) not in acceptable or data["files"][key] != (new if new_meta else old):
            raise MaintenanceError("An owned file was changed outside this update; recovery stopped.")
    head = update_checkout(paths["source"], {base, target} if index >= 2 else {base})
    if (index > 2 and head != target or fingerprint(paths["source"]) !=
            plan["old_fingerprint" if head == base else "fingerprint"]):
        raise MaintenanceError("The checkout changed outside this update; recovery stopped.")
    if any(pid != presenter_pid for pid in active_processes(paths)):
        raise MaintenanceError("Close other app instances and their child processes before updating.")
    contract_path = paths["environment"] / "open-law-lens-env.json"
    contract = private_json(contract_path)
    expected = {"schema": 1, "source": str(paths["source"]), "dev": plan["dev"]}
    fingerprints = (("fingerprint",) if index > 3 else ("old_fingerprint", "fingerprint") if index == 3
                    else ("old_fingerprint",))
    if contract not in [{**expected, "fingerprint": plan[key]} for key in fingerprints]:
        raise MaintenanceError("The installed runtime contract changed; recovery stopped.")
    if index <= 1:
        # Legacy launchers must see an update-aware engine before any source or
        # runtime mutation. The bytes are from the exact approved official tip.
        update_journal(paths, plan, "engine")
        content, mode = payload["engine"]
        if update_owned(paths, "engine") != plan["files"]["engine"]:
            update_publish(paths["maintenance"] / UPDATE_ENGINE, content, mode)
    if head == base:
        update_collisions(paths["source"], candidate, base, target)
        update_journal(paths, plan, "source")
        update_git(paths["source"], "fetch", "--quiet", "--no-write-fetch-head", "--no-tags",
                   "--no-auto-maintenance", str(candidate), target, timeout=90, lease=lease)
        update_git(paths["source"], "-c", "core.fsync=all", "merge", "--ff-only", "--no-overwrite-ignore",
                   "--no-autostash", target, lease=lease, message="Git refused the fast-forward. Preserve any local files before resuming.")
        update_checkout(paths["source"], {target})
    # Record the same verified upstream tip for Git/uninstall. Preserve any
    # preexisting origin/main that is already past, or not related to, target.
    remote_ref = "refs/remotes/origin/main"
    source = paths["source"]
    try:
        previous_tip = update_git(source, "show-ref", "--hash", "--verify", remote_ref, limit=128).decode().strip()
        update_git(source, "merge-base", "--is-ancestor", previous_tip, target)
    except MaintenanceError:
        pass
    else:
        if previous_tip != target:
            update_git(source, "update-ref", remote_ref, target, previous_tip, lease=lease)
    if index <= 3:
        update_journal(paths, plan, "runtime")
        if changed:
            update_sync(paths, paths["source"], paths["environment"], plan["dev"], offline=True,
                        interpreter=interpreter, lease=lease)
        if changed:
            update_probe([paths["environment"] / "bin/python", "-B", "-X", f"pycache_prefix={work / 'smoke-bytecode'}",
                          paths["source"] / "scripts/standalone-runtime.py",
                          "--record"], cwd=paths["source"], env=desktop_environment(paths, data), lease=lease,
                         message="Could not record the updated standalone runtime.")
        if changed:
            atomic_json(contract_path, {**expected, "fingerprint": plan["fingerprint"]})
    verify_environment(paths, data["installation_id"])
    update_smoke(paths["source"], paths["environment"] / "bin/python", work)
    if index < 5:
        update_journal(paths, plan, "integration")
    for key, (content, mode) in payload.items():
        if update_owned(paths, key) not in {plan["old_files"][key], plan["files"][key]}:
            raise MaintenanceError("An owned integration file changed; recovery stopped.")
        if update_owned(paths, key) != plan["files"][key]:
            update_publish(paths[key] if key != "engine" else paths["maintenance"] / UPDATE_ENGINE, content, mode)
    update_probe(["/bin/sh", "-n", paths["command"]], cwd=work, env={"PATH": "/usr/bin:/bin"},
                 message="The installed launcher did not pass validation.")
    refresh_caches(paths, quiet=True)
    update_journal(paths, plan, "receipt")
    data["files"].update(plan["files"])
    for key in UPDATE_FILES:
        data.get("previous_files", {}).pop(key, None)
    data.update(source_revision=target, dependency_fingerprint=plan["fingerprint"])
    atomic_json(paths["state"] / "receipt.json", data)
    update_fsync(paths["state"])
    (paths["state"] / UPDATE_JOURNAL).unlink()
    update_fsync(paths["state"])


def update_wire(stream, **data):
    stream.write(json.dumps(data, ensure_ascii=True).encode() + b"\n"); stream.flush()


def update_worker(args, paths, data, work, plan, runtime):
    # The foreground mode is used by the CLI/bootstrap. The detached GTK mode
    # has a socket from the registering app and refuses to update without commit.
    if args.socket is None:
        with lock(paths["state"]) as lease:
            update_apply(paths, plan, lease)
        return
    with socket.socket(fileno=os.dup(args.socket)) as channel:
        parent, uid, _ = struct.unpack("3i", channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if uid != os.getuid() or parent <= 1:
            raise MaintenanceError("Could not verify the requesting application.")
        # A pidfd ties shutdown to the exact requesting process, not a recycled PID.
        fd = os.pidfd_open(parent)
        try:
            channel.settimeout(25)
            channel.sendall(b'{"status":"ready"}\n')
            with channel.makefile("rb") as reader:
                token = reader.readline(16)
            if token != b"commit\n":
                return
            env = {key: value for key, value in desktop_environment(paths, data).items()
                   if key in {"HOME", "PATH", "LANG", "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR"}}
            with subprocess.Popen([str(runtime / "bin/python"), "-I", "-B", str(Path(__file__).resolve()),
                                   "update-presenter"], stdin=subprocess.PIPE, env=env, cwd=work) as presenter:
                try:
                    if not select.select([fd], [], [], 15)[0]:
                        raise MaintenanceError("The original app did not close. No update was applied.")
                    with lock(paths["state"]) as lease:
                        update_apply(paths, plan, lease, presenter_pid=presenter.pid)
                    with lock(paths["state"], shared=True):
                        paths, data = update_receipt()
                        if update_owned(paths, "command") != data["files"]["command"]:
                            raise MaintenanceError("The launcher changed after the update. Verify it before opening the app.")
                        subprocess.Popen([str(paths["command"]), "app"], cwd=Path.home(),
                                         env=desktop_environment(paths, data), stdin=subprocess.DEVNULL,
                                         start_new_session=True, close_fds=True)
                except UPDATE_ERRORS as exc:
                    recovery = paths["state"] / UPDATE_JOURNAL
                    message = str(exc) if isinstance(exc, MaintenanceError) else "Could not complete the update."
                    if recovery.exists():
                        message += "\n\nResume in a terminal:\n" + shlex.join(
                            ["/usr/bin/python3", "-I", str(paths["maintenance"] / UPDATE_ENGINE), "resume-update"])
                    else:
                        try:
                            with lock(paths["state"], shared=True):
                                pending_update(paths["state"])
                                owned_paths, receipt = update_receipt()
                                launchable = update_owned(owned_paths, "command") == receipt["files"]["command"]
                        except UPDATE_ERRORS:
                            launchable = False
                        if launchable:
                            message += "\n\nReopen the app from your applications menu to try again."
                    update_wire(presenter.stdin, message=message, success=False)
                else:
                    update_wire(presenter.stdin, message="Update complete. Reopening…", success=True)
                finally:
                    presenter.stdin.close()
        finally:
            os.close(fd)


def update_presenter():
    # Uses the prepared environment when the live environment will be resynced.
    import threading
    import gi
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gio, GLib, Gtk

    app = Gtk.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)

    def activate(_):
        window = Gtk.ApplicationWindow(application=app, title="Open Law Lens Update", default_width=460)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        for side in ("top", "bottom", "start", "end"):
            body.set_property("margin-" + side, 20)
        label = Gtk.Label(label="Installing the prepared update…", wrap=True, selectable=True)
        close = Gtk.Button(label="Close", visible=False)
        close.connect("clicked", lambda *_: app.quit())
        body.append(label); body.append(close); window.set_child(body)
        window.connect("close-request", lambda *_: not close.get_visible())

        def done(result):
            label.set_label(result["message"])
            close.set_visible(True)
            if result.get("success"):
                GLib.timeout_add(1500, lambda: (app.quit(), False)[1])
            return False

        def read_result():
            try:
                result = json.loads(sys.stdin.buffer.readline(16384))
            except (OSError, ValueError):
                result = {"message": "Update interrupted. If the app won’t open, run the installer with --resume-update."}
            GLib.idle_add(done, result)

        window.present()
        threading.Thread(target=read_result, daemon=True).start()

    app.connect("activate", activate)
    return app.run([])


def source_update(args):
    if args.action == "update-presenter":
        return update_presenter()
    state = update_state()
    work = None
    try:
        if args.action == "resume-update":
            if not os.path.lexists(state / UPDATE_JOURNAL):
                raise MaintenanceError("There is no interrupted update to resume.")
            with lock(state) as lease:
                paths, data = update_receipt()
                plan = private_json(state / UPDATE_JOURNAL)
                update_continue(paths, data, plan, lease)
                work = state / plan["work"]
            print(json.dumps({"status": "updated", "message": "Update complete. Reopen the app normally."}))
            return 0
        pending_update(state)
        paths, data = update_receipt()
        update_binding(paths, args)
        base = data["source_revision"]
        if args.action in {"check", "bootstrap-update"}:
            with lock(state, shared=True), tempfile.TemporaryDirectory(prefix="check-", dir=state) as neutral:
                pending_update(state)
                paths, data = update_receipt()
                update_old(paths, data)
                base = data["source_revision"]
                target = update_tip(Path(neutral))
                if target == base:
                    print(json.dumps({"status": "current", "message": "You’re up to date."}))
                    return 0
                if args.action == "check":
                    candidate = update_candidate(Path(neutral), paths, base, target)
                    update_payload(paths, data, candidate)
                    if fingerprint(candidate) != data["dependency_fingerprint"]:
                        update_uv(paths)
                    print(json.dumps({"status": "available", "base": base, "target": target}))
                    return 0
        else:
            base, target = args.base, args.target
        work = Path(tempfile.mkdtemp(prefix="update-", dir=state))
        with lock(state, shared=True):
            pending_update(state)
            paths, data = update_receipt()
            update_binding(paths, args)
            if args.action == "bootstrap-update" and active_processes(paths):
                raise MaintenanceError("Close the app and its child processes before running --update.")
            runtime, plan = update_prepare(paths, data, work, base, target)
        update_worker(args, paths, data, work, plan, runtime)
        if args.socket is None:
            print(json.dumps({"status": "updated", "message": "Update complete. Reopen the app normally."}))
        return 0
    except UPDATE_ERRORS as exc:
        message = str(exc) if isinstance(exc, MaintenanceError) else "Could not verify or prepare the update. No settings were changed."
        if (state / UPDATE_JOURNAL).exists():
            message += " Use --resume-update to continue the interrupted update."
        result = {"status": "error", "message": message}
        if getattr(args, "socket", None) is not None:
            try:
                os.write(args.socket, json.dumps(result).encode() + b"\n")
            except OSError:
                pass
        else:
            print(json.dumps(result))
        return 1
    finally:
        if work and not (state / UPDATE_JOURNAL).exists():
            shutil.rmtree(work, ignore_errors=True)


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    sub = result.add_subparsers(dest="action", required=True)
    install_parser = sub.add_parser("install", allow_abbrev=False)
    for name in ("source-dir", "payload-root"):
        install_parser.add_argument("--" + name)
    for name in ("dry-run", "repair"):
        install_parser.add_argument("--" + name, action="store_true")
    route = install_parser.add_mutually_exclusive_group()
    route.add_argument("--update", action="store_true")
    route.add_argument("--resume-update", action="store_true")
    removal = sub.add_parser("uninstall")
    for name in ("dry-run", "purge", "cleanup-packages"):
        removal.add_argument("--" + name, action="store_true")
    helper = sub.add_parser("env")
    helper.add_argument("--project")
    helper.add_argument("operation", choices=("check", "sync", "run"))
    helper.add_argument("--dev", action="store_true", help=argparse.SUPPRESS)
    helper.add_argument("arguments", nargs=argparse.REMAINDER)
    for action in ("check", "apply", "resume-update", "update-presenter"):
        update = sub.add_parser(action)
        if action in {"check", "apply"}:
            update.add_argument("--project")
            update.add_argument("--prefix")
        if action == "apply":
            update.add_argument("base")
            update.add_argument("target")
            update.add_argument("--socket", type=int)
    return result


def main(argv=None) -> int:
    os.umask(0o077)
    args = parser().parse_args(argv)
    try:
        if args.action == "install":
            if args.update or args.resume_update:
                if os.getuid() == 0 or args.repair or args.dry_run:
                    raise MaintenanceError("Update requires the desktop user and cannot be combined with repair or dry-run options.")
                if args.source_dir and safe_path(Path(args.source_dir)) != update_receipt()[0]["source"]:
                    raise MaintenanceError("Source directory differs from the recorded public installation.")
                return source_update(argparse.Namespace(action="resume-update" if args.resume_update else "bootstrap-update",
                                                       project=None, prefix=None, socket=None))
            return install(args)
        if args.action in {"check", "apply", "resume-update", "update-presenter"}:
            if os.getuid() == 0:
                raise MaintenanceError("Run update maintenance as the desktop user, not root.")
            return source_update(args)
        if args.action == "uninstall":
            if args.cleanup_packages and not args.purge:
                raise MaintenanceError("Shared dependency cleanup requires --purge and its separate confirmations")
            if os.getuid() == 0:
                raise MaintenanceError("Run uninstall as the desktop user")
            return uninstall(args)
        if os.getuid() == 0:
            raise MaintenanceError("Run the environment helper as the desktop user, not root")
        return run_environment(args)
    except (MaintenanceError, OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        say("FAIL", str(exc)); return 1


if __name__ == "__main__":
    raise SystemExit(main())
