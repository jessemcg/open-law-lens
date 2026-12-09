"""First-party, bounded stdio MCP client for Linux Computer Use.

This module is the *only* desktop-control path used by deterministic Scholar
recovery. It speaks the MCP 2024-11-05 stdio protocol directly to the
`computer-use-linux` MCP server and intentionally does **not** import
`pi-mcp-adapter` or anything else that requires a model/provider request.

The client is deliberately narrow. It exposes seven tools and rejects
everything else, and it refuses every dangerous input shape so the recovery
state machine above it cannot accidentally screenshoot, click by coordinate,
type, scroll, drag, activate by broad app identity, run setup operations, or
press any key other than targeted ``Ctrl+A`` and ``Ctrl+C``. Focus restoration
is limited to an exact numeric window captured before Scholar opens.

Privacy invariants:

* No accessibility tree, clipboard content, or opinion text is ever logged.
* URLs are surfaced only as concise Scholar-identity diagnostics (host and, at
  most, the ``/scholar_case`` path prefix), never full query strings.
* stderr, response bytes, accessibility nodes, tree depth, call duration, page
  deadline, and whole-job duration are all bounded.
"""

from __future__ import annotations

import json
import os
import re
import select
import platform
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

MCP_PROTOCOL_VERSION = "2024-11-05"

# The only MCP tools this client may call. Names are the raw stdio server
# names (unprefixed), which are exactly the seven deterministic operations the
# recovery state machine needs.
ALLOWED_TOOLS: tuple[str, ...] = (
    "doctor",
    "list_windows",
    "focused_window",
    "get_app_state",
    "perform_action",
    "press_key",
    "activate_window",
)
# Focus return is best-effort so an older otherwise-capable server can still
# complete recovery without it.
REQUIRED_TOOL_NAMES: tuple[str, ...] = (
    "doctor",
    "list_windows",
    "get_app_state",
    "perform_action",
    "press_key",
)

# Policy-denied MCP tools. These must never be invoked, and their presence in a
# tools/list result does not change the allowlist.
FORBIDDEN_TOOLS: frozenset[str] = frozenset(
    {
        "screenshot",
        "click",
        "type_text",
        "scroll",
        "drag",
        "set_value",
        "move_window",
        "resize_window",
        "setup_accessibility",
        "setup_window_targeting",
        "list_apps",
    }
)

# The only key combinations permitted through press_key, always with an exact
# numeric window_id target.
ALLOWED_KEYS: frozenset[str] = frozenset({"Ctrl+A", "Ctrl+C"})

# Bounds applied to every request. These mirror the recovered values from the
# proven deterministic procedure and prevent context flooding.
DEFAULT_MAX_RESPONSE_BYTES = 4 * 1024 * 1024
DEFAULT_MAX_STDERR_BYTES = 64 * 1024
DEFAULT_INITIALIZE_SECONDS = 15.0
DEFAULT_CALL_SECONDS = 30.0
DEFAULT_PAGE_DEADLINE_SECONDS = 120.0
DEFAULT_JOB_DEADLINE_SECONDS = 300.0

# The native runtime scopes to a window, not its selected browser tab. Keep
# the usual snapshot small; allow one larger read when the native raw count
# shows the initial node cap was actually reached. Keep the same wire budget.
INITIAL_ACCESSIBILITY_NODES = 2000
DEFAULT_MAX_ACCESSIBILITY_NODES = 4000
SNAPSHOT_DEADLINE_SECONDS = 22.0
# Firefox's active Scholar page can reach at least depth 18. Even when its
# link is shallower, a truncated snapshot cannot establish a unique match.
DEFAULT_MAX_TREE_DEPTH = 32

_JSONRPC_VERSION = "2.0"


class ComputerUseMCPError(RuntimeError):
    """Base error for the deterministic Computer Use MCP client."""


class ComputerUsePolicyError(ComputerUseMCPError):
    """A request was denied by the client's deterministic policy."""


class ComputerUseInspectionError(ComputerUseMCPError):
    """An exact-window snapshot could not be verified as complete."""


class _SnapshotOwnerMismatch(ComputerUseMCPError):
    """Native pre-action rejection; the semantic action has not run."""

    def __init__(self, owner: int, target: int) -> None:
        super().__init__("Computer Use rejected the action because the snapshot and window have different process owners.")
        self.owner, self.target = owner, target


def _same_flatpak_proxy(owner: int, target: int, proc: Path = Path('/proc')) -> bool:
    """Require this user's D-Bus proxy and window process in one Flatpak instance."""
    if owner == target or min(owner, target) <= 0:
        return False
    proxy, window = proc / str(owner), proc / str(target)
    try:
        if any(p.stat().st_uid != os.getuid() for p in (proxy, window)):
            return False
        group = (proxy / 'cgroup').read_bytes().strip()
        return ((proxy / 'comm').read_bytes().strip() == b'xdg-dbus-proxy'
                and re.fullmatch(rb'0::/[^\n]*/app-flatpak-[\w.\\-]+-[0-9]+\.scope', group) is not None
                and group == (window / 'cgroup').read_bytes().strip())
    except OSError:
        return False


@dataclass(frozen=True)
class _ActionSnapshot:
    identifier: str | None
    window: int
    indices: set[int]
    window_pid: int | None
    jump_links: set[int]


class ComputerUseTimeout(ComputerUseMCPError):
    """A bounded MCP operation exceeded its deadline."""


@dataclass(frozen=True)
class ComputerUseCapabilities:
    """Summarized readiness from ``doctor``."""

    ready: bool
    blockers: tuple[str, ...]
    can_register_mcp_tools: bool = False
    can_build_accessibility_tree: bool = False
    can_query_windows: bool = False
    can_send_development_input: bool = False
    can_focus_windows: bool = False


def is_gnome_wayland(environment: Mapping[str, Any]) -> bool:
    desktop = str(environment.get("XDG_CURRENT_DESKTOP") or environment.get("XDG_SESSION_DESKTOP") or "")
    return bool(any("gnome" in name.casefold().split("-") for name in desktop.split(":"))
                and (environment.get("XDG_SESSION_TYPE") == "wayland"
                     or (not environment.get("XDG_SESSION_TYPE") and environment.get("WAYLAND_DISPLAY"))))


def _home_path(environment: Mapping[str, str]) -> Path:
    home = str(environment.get("HOME") or "").strip()
    if home:
        return Path(home).expanduser()
    return Path.home()


def pi_computer_use_path(env: Mapping[str, str]) -> Path:
    """Resolve only the general Pi npm package's native Linux executable."""
    agent = Path(env.get("PI_CODING_AGENT_DIR") or _home_path(env) / ".pi/agent").expanduser()
    arch = {"x86_64": "x64", "aarch64": "arm64"}.get(platform.machine())
    if not agent.is_absolute() or not arch:
        raise ComputerUseMCPError("Unsupported Pi agent directory or Linux architecture.")
    return agent / "npm/node_modules/@agent-sh/computer-use-linux/npm/bin" / f"computer-use-linux-linux-{arch}"


def _recovery_declined(env: Mapping[str, str]) -> bool:
    if env.get("OPEN_LAW_LENS_STORAGE") != "standalone":
        return False
    state = Path(env.get("XDG_STATE_HOME") or _home_path(env) / ".local/state")
    try:
        receipt = json.loads((state / "open-law-lens/installer/receipt.json").read_bytes())
        return receipt.get("optional_setup", {}).get("browser_recovery") == "skipped"
    except FileNotFoundError:
        return False
    except (OSError, ValueError, AttributeError):
        return True


def _validate_executable(candidate: Path) -> None:
    if not candidate.is_file():
        raise ComputerUseMCPError(f"Computer Use executable is not a file: {candidate}")
    if not os.access(candidate, os.X_OK):
        raise ComputerUseMCPError(f"Computer Use is not executable: {candidate}")
    with candidate.open("rb") as stream:
        header = stream.read(512)
    if not header.startswith(b"\x7fELF"):
        raise ComputerUseMCPError("Pi's Linux Computer Use package must provide a native ELF executable.")


def computer_use_source(environment: Mapping[str, str]) -> str:
    if _recovery_declined(environment):
        return "disabled"
    try:
        return "pi" if pi_computer_use_path(environment).is_file() else "missing"
    except ComputerUseMCPError:
        return "missing"


def resolve_computer_use_command(
    environment: Mapping[str, str] | None = None,
) -> list[str]:
    """Never launch a private copy, PATH binary, wrapper or executable override."""
    env = os.environ if environment is None else environment
    if _recovery_declined(env):
        raise ComputerUseMCPError("Recovery was declined. Run install.sh --repair to enable it.")
    candidate = pi_computer_use_path(env)
    _validate_executable(candidate)
    return [str(candidate)]


class ComputerUseMCPClient:
    """A single bounded stdio connection to the Computer Use MCP server."""

    def __init__(
        self,
        *,
        command: list[str] | None = None,
        environment: Mapping[str, str] | None = None,
        cwd: Path | None = None,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        max_stderr_bytes: int = DEFAULT_MAX_STDERR_BYTES,
        initialize_timeout: float = DEFAULT_INITIALIZE_SECONDS,
        call_timeout: float = DEFAULT_CALL_SECONDS,
        page_deadline: float = DEFAULT_PAGE_DEADLINE_SECONDS,
        job_deadline: float = DEFAULT_JOB_DEADLINE_SECONDS,
        max_nodes: int = DEFAULT_MAX_ACCESSIBILITY_NODES,
        max_depth: int = DEFAULT_MAX_TREE_DEPTH,
        cancelled: Callable[[], bool] | None = None,
    ) -> None:
        self.command = list(command) if command is not None else resolve_computer_use_command(environment)
        self.environment = os.environ if environment is None else environment
        self.cwd = cwd
        self.max_response_bytes = max_response_bytes
        self.max_stderr_bytes = max_stderr_bytes
        self.initialize_timeout = initialize_timeout
        self.call_timeout = call_timeout
        self.page_deadline = page_deadline
        self.job_deadline = job_deadline
        self.max_nodes = max_nodes
        self.max_depth = max_depth

        self.process: subprocess.Popen[str] | None = None
        self._response_bytes = 0
        self._stderr_bytes = 0
        self._next_id = 0
        self._lock = threading.Lock()
        self._cancelled = False
        self._cancelled_callback = cancelled
        self._read_buffer = bytearray()
        self._snapshot: _ActionSnapshot | None = None
        self._expanded_window_id: int | None = None
        self.server_version = ""
        self._closed = False
        self._stderr_reader: threading.Thread | None = None
        self._job_started_at = time.monotonic()
        self._initialized = False
        self._tools: dict[str, Any] = {}

    # -- process lifecycle --------------------------------------------------

    def start(self) -> None:
        """Launch the server, initialize, and verify the required tools exist."""
        if self.process is not None:
            raise ComputerUseMCPError("Computer Use MCP client already started.")
        self._check_cancelled()
        env = dict(self.environment)
        # Never ask the portal to persist a recovery grant.
        env.pop("COMPUTER_USE_LINUX_PERSIST_REMOTE_DESKTOP", None)
        try:
            self.process = subprocess.Popen(
                self.command + ["mcp"],
                cwd=str(self.cwd) if self.cwd else None,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                start_new_session=True,
            )
        except OSError as exc:
            raise ComputerUseMCPError(
                f"Unable to start Linux Computer Use: {exc}"
            ) from exc
        self._stderr_reader = threading.Thread(
            target=self._drain_stderr, daemon=True
        )
        self._stderr_reader.start()

        try:
            self._handshake()
            self._verify_tools()
            self.verify_tool_schema()
        except (Exception, KeyboardInterrupt):
            self.terminate()
            raise

    def _handshake(self) -> None:
        assert self.process is not None and self.process.stdout is not None
        assert self.process.stdin is not None
        initialize = {
            "jsonrpc": _JSONRPC_VERSION,
            "id": self._allocate_id(),
            "method": "initialize",
            "params": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "open-law-lens", "version": "1.0"},
            },
        }
        self._write(initialize)
        result = self._read_response(initialize["id"], timeout=self.initialize_timeout)
        if not isinstance(result, dict) or result.get("protocolVersion") not in {
            MCP_PROTOCOL_VERSION, "2025-03-26", "2025-06-18", "2025-11-25",
        }:
            raise ComputerUseMCPError("Computer Use returned an unsupported MCP protocol.")
        info = result.get("serverInfo")
        version = info.get("version") if isinstance(info, dict) else None
        if isinstance(version, str) and re.fullmatch(r"\d{1,6}(?:\.\d{1,6}){1,2}", version):
            self.server_version = version
        self._initialized = True
        self._write(
            {
                "jsonrpc": _JSONRPC_VERSION,
                "method": "notifications/initialized",
                "params": {},
            }
        )

    def _verify_tools(self) -> None:
        tools = self._list_tools()
        if any(not isinstance(tool, dict) for tool in tools):
            raise ComputerUseMCPError("Invalid Computer Use tool catalog.")
        names = {tool["name"] for tool in tools if isinstance(tool.get("name"), str)}
        if len(names) != len(tools):
            raise ComputerUseMCPError("Invalid Computer Use tool names.")
        missing = [name for name in REQUIRED_TOOL_NAMES if name not in names]
        if missing:
            raise ComputerUseMCPError(
                "Computer Use is missing required tools: " + ", ".join(missing)
            )
        self._tools = {str(tool["name"]): tool for tool in tools if "name" in tool}

    def _tool_properties(self, name: str) -> dict:
        schema = self._tools.get(name, {}).get("inputSchema")
        props = schema.get("properties") if isinstance(schema, dict) else None
        return props if isinstance(props, dict) else {}

    def verify_tool_schema(self) -> None:
        """Offline acceptance for a staged or newly selected native runtime."""
        expected = {
            "doctor": {}, "list_windows": {}, "focused_window": {},
            "get_app_state": {"window_id": "integer", "max_nodes": "integer",
                              "max_depth": "integer", "include_screenshot": "boolean"},
            "perform_action": {"element_index": "integer"},
            "press_key": {"window_id": "integer", "key": "string"},
            "activate_window": {"window_id": "integer"},
        }
        if "get_tree_page" in self._tools:
            expected["get_tree_page"] = {"snapshot_id": "string", "offset": "integer"}
            expected["perform_action"]["snapshot_id"] = "string"
            annotations = self._tools["get_tree_page"].get("annotations")
            if not isinstance(annotations, dict) or annotations.get("readOnlyHint") is not True:
                raise ComputerUseMCPError("Computer Use tree paging is not advertised as read-only.")
        if "window_id" in self._tool_properties("perform_action"):
            expected["perform_action"]["window_id"] = "integer"
        for name, args in expected.items():
            schema = self._tools.get(name, {}).get("inputSchema")
            if not isinstance(schema, dict) or schema.get("type") != "object":
                raise ComputerUseMCPError("Computer Use tool has no compatible input schema.")
            required = schema.get("required", [])
            props = self._tool_properties(name)
            if not isinstance(required, list) or any(not isinstance(key, str) or key not in args for key in required):
                raise ComputerUseMCPError("Computer Use tool requires unsupported input.")
            for key, kind in args.items():
                prop = props.get(key)
                value = prop.get("type") if isinstance(prop, dict) else None
                if value != kind and not (isinstance(value, list) and kind in value
                                          and all(item in (kind, "null") for item in value)):
                    raise ComputerUseMCPError("Computer Use tool argument is incompatible.")

    def _list_tools(self) -> list[dict[str, Any]]:
        request = {
            "jsonrpc": _JSONRPC_VERSION,
            "id": self._allocate_id(),
            "method": "tools/list",
            "params": {},
        }
        self._write(request)
        result = self._read_response(request["id"], timeout=self.initialize_timeout)
        if not isinstance(result, dict) or result.get("nextCursor"):
            raise ComputerUseMCPError("Computer Use returned an incomplete tool catalog.")
        tools = result.get("tools")
        if not isinstance(tools, list):
            raise ComputerUseMCPError("Computer Use returned an invalid tools/list.")
        return list(tools)

    def _allocate_id(self) -> int:
        with self._lock:
            self._next_id += 1
            return self._next_id

    # -- call policy --------------------------------------------------------

    def call_tool(
        self,
        name: str,
        arguments: Mapping[str, Any],
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Invoke one allowed tool and return its ``structuredContent``.

        Every request is policy-checked first: unknown tools, screenshots,
        coordinates, typing, scrolling, dragging, setup operations, broad
        app-identity targeting, and any key other than ``Ctrl+A``/``Ctrl+C``
        are rejected before a byte reaches the server.
        """
        self._require_running()
        if name not in ALLOWED_TOOLS:
            raise ComputerUsePolicyError(
                f"Tool {name!r} is not in the deterministic Computer Use allowlist."
            )
        clean = self._enforce_call_policy(name, arguments)
        if name == "get_app_state":
            return self._inspect_snapshot(clean, timeout, adaptive="max_nodes" not in arguments)
        if name == "perform_action":
            snapshot = self._snapshot
            self._snapshot = None
            if snapshot is None or clean["element_index"] not in snapshot.indices:
                raise ComputerUsePolicyError("Action requires an element from the latest complete snapshot.")
            if "snapshot_id" in self._tool_properties(name):
                clean["snapshot_id"] = snapshot.identifier
            if "window_id" in self._tool_properties(name):
                clean["window_id"] = snapshot.window
            try:
                return self._invoke(name, clean, timeout=timeout)
            except _SnapshotOwnerMismatch as exc:
                # Flatpak's AT-SPI bus owner can be its proxy, not the PID
                # Mutter reports. Keep the exact snapshot and element; bind
                # to the verified owner instead. Never retry ambiguous input.
                if not (clean.get('snapshot_id') and exc.target == snapshot.window_pid
                        and clean['element_index'] in snapshot.jump_links
                        and 'pid' in self._tool_properties(name)
                        and _same_flatpak_proxy(exc.owner, exc.target)):
                    raise
                return self._invoke(name, {'snapshot_id': snapshot.identifier,
                                           'element_index': clean['element_index'], 'pid': exc.owner}, timeout=timeout)
        elif name in {"press_key", "activate_window"}:
            self._snapshot = None
        return self._invoke(name, clean, timeout=timeout)

    def _invoke(self, name: str, clean: dict, *, timeout: float | None = None,
                byte_limit: int | None = None) -> dict[str, Any]:
        self._check_cancelled()
        if self._remaining_job_seconds() <= 0:
            raise ComputerUseTimeout("Computer Use job deadline exceeded.")
        effective_timeout = self.call_timeout if timeout is None else timeout
        effective_timeout = min(
            effective_timeout,
            self._remaining_job_seconds(),
            self.page_deadline,
        )
        request = {
            "jsonrpc": _JSONRPC_VERSION,
            "id": self._allocate_id(),
            "method": "tools/call",
            "params": {"name": name, "arguments": clean},
        }
        self._write(request)
        result = self._read_response(request["id"], timeout=effective_timeout, byte_limit=byte_limit)
        if not isinstance(result, dict):
            raise ComputerUseTimeout(f"Computer Use tool {name!r} timed out.")
        is_error = result.get("isError") is True
        if is_error:
            detail = result.get('structuredContent')
            if (name == 'perform_action' and clean.get('window_id') is not None
                    and isinstance(detail, dict) and detail.get('ok') is False and detail.get('action') == name):
                denied = re.fullmatch(
                    r'element_index ([0-9]+) comes from the latest get_app_state snapshot of pid ([0-9]{1,10}), '
                    r'not the target pid ([0-9]{1,10})\. Call get_app_state for the target app and use an index from that result\.',
                    str(detail.get('message', '')),
                )
                received = detail.get('received')
                if (denied and denied[1] == str(clean['element_index']) and isinstance(received, dict)
                        and all(received.get(key) == value for key, value in clean.items())):
                    raise _SnapshotOwnerMismatch(int(denied[2]), int(denied[3]))
            raise ComputerUseMCPError(
                f"Computer Use tool {name!r} failed."
            )
        structured = result.get("structuredContent")
        if isinstance(structured, dict):
            return structured
        # Fall back to the first text content block when structuredContent is
        # absent (some servers omit it); parse JSON when possible.
        content = result.get("content")
        if isinstance(content, list) and content:
            first = content[0]
            text = first.get("text") if isinstance(first, dict) else None
            if isinstance(text, str):
                try:
                    parsed = json.loads(text)
                except json.JSONDecodeError:
                    return {"_raw_text": text}
                if isinstance(parsed, dict):
                    return parsed
                return {"_raw": parsed}
        return {}

    def _inspect_snapshot(self, clean: dict, timeout: float | None, *, adaptive: bool) -> dict[str, Any]:
        self._snapshot = None
        deadline = time.monotonic() + min(
            self.call_timeout if timeout is None else timeout,
            SNAPSHOT_DEADLINE_SECONDS, self.page_deadline, self._remaining_job_seconds(),
        )
        invalid = ComputerUseInspectionError("The browser accessibility snapshot could not be inspected completely.")
        remaining_bytes = self.max_response_bytes

        def request(name: str, args: dict) -> dict:
            nonlocal remaining_bytes
            left = deadline - time.monotonic()
            if left <= 0 or remaining_bytes <= 0:
                raise ComputerUseInspectionError(f"Snapshot time or byte budget exhausted before {name}.")
            try:
                result = self._invoke(name, args, timeout=left, byte_limit=remaining_bytes)
            except ComputerUseTimeout as exc:
                raise ComputerUseInspectionError(f"Linux Computer Use timed out during {name}.") from exc
            except ComputerUseMCPError as exc:
                raise ComputerUseInspectionError(f"Linux Computer Use could not complete {name}.") from exc
            remaining_bytes -= self._response_bytes
            return result

        def integer(value: Any) -> bool:
            return type(value) is int

        try:
            result = request("get_app_state", clean)
            expanded = False
            context = result.get("window_context")
            raw_count = result.get("accessibility_tree_raw_count")
            if (adaptive and clean["max_nodes"] < self.max_nodes
                    and result.get("accessibility_tree_truncated") is True
                    and integer(raw_count) and raw_count == clean["max_nodes"]
                    and result.get("tree_scoped") is True
                    and isinstance(context, dict) and context.get("window_id") == clean["window_id"]):
                clean["max_nodes"] = self.max_nodes
                result = request("get_app_state", clean)
                expanded = True
            paging = "get_tree_page" in self._tools
            snapshot = result.get("snapshot_id")
            if (paging or "snapshot_id" in self._tool_properties("perform_action")
                    or snapshot is not None):
                if not isinstance(snapshot, str) or not snapshot or len(snapshot) > 256:
                    raise invalid
            context = result.get("window_context")
            if result.get("accessibility_tree_truncated") is True:
                raise ComputerUseInspectionError(
                    "Linux Computer Use could not finish inspecting the browser window "
                    f"(up to {clean['max_nodes']} nodes, depth {clean['max_depth']}). "
                    "Try with fewer tabs in the default browser window."
                )
            if (result.get("tree_scoped") is False
                    or (expanded and result.get("tree_scoped") is not True)
                    or ((paging or expanded) and (not isinstance(context, dict) or context.get("window_id") != clean["window_id"]))
                    or (isinstance(context, dict) and "window_id" in context and context["window_id"] != clean["window_id"])
                    or result.get("accessibility_tree_truncated", False) is not False):
                raise invalid
            initial = result.get("accessibility_tree")
            if not isinstance(initial, list):
                raise invalid
            nodes: list[dict] = []
            indices: set[int] = set()

            def add(page: list, limit: int) -> None:
                if len(nodes) + len(page) > limit:
                    raise invalid
                for node in page:
                    if not isinstance(node, dict):
                        raise invalid
                    index = node.get("index")
                    depth = node.get("depth", 0)
                    parent = node.get("parent_index")
                    if (not integer(index) or not 0 <= index < clean["max_nodes"] or index in indices
                            or (paging and index != len(indices))
                            or (parent is not None and (not integer(parent) or parent not in indices))
                            or not integer(depth) or not 0 <= depth <= clean["max_depth"]):
                        raise invalid
                    indices.add(index)
                nodes.extend(page)

            spill = result.pop("accessibility_tree_spill", None)
            if spill is None:
                # v0.7.60 reports failure to spill in the message, without
                # setting traversal truncation or returning a spill object.
                if (result.get("accessibility_tree_partial") is True
                        or "too large to return inline" in str(result.get("message", ""))):
                    raise invalid
                add(initial, clean["max_nodes"])
            else:
                invalid = ComputerUseInspectionError("Linux Computer Use did not return verifiable pages for the complete browser tree.")
                if not paging or not isinstance(spill, dict):
                    raise invalid
                total = spill.get("node_count")
                prefix = spill.get("inline_node_count")
                byte_count = spill.get("bytes")
                if (not integer(total) or not integer(prefix) or prefix != len(initial)
                        or not 0 <= prefix < total <= clean["max_nodes"]
                        or not integer(byte_count) or not 0 < byte_count <= self.max_response_bytes):
                    raise invalid
                add(initial, total)
                # Transport continuation only. Never consult the spill path.
                while len(nodes) < total:
                    offset = len(nodes)
                    page = request("get_tree_page", {"snapshot_id": snapshot, "offset": offset})
                    page_nodes = page.get("nodes")
                    if (page.get("snapshot_id") != snapshot or not integer(page.get("offset"))
                            or page["offset"] != offset or not integer(page.get("node_count"))
                            or page["node_count"] != total or not isinstance(page_nodes, list)
                            or not page_nodes or "next_offset" not in page):
                        raise invalid
                    add(page_nodes, total)
                    following = page["next_offset"]
                    if len(nodes) == total:
                        if following is not None:
                            raise invalid
                    elif not integer(following) or following != len(nodes):
                        raise invalid
            self._check_cancelled()
            if time.monotonic() >= deadline:
                raise invalid
            pid = context.get('pid') if (result.get('tree_scoped') is True and isinstance(context, dict)
                                         and context.get('window_id') == clean['window_id']) else None
            self._snapshot = _ActionSnapshot(snapshot, clean['window_id'], indices, pid if integer(pid) else None,
                                             {n['index'] for n in nodes if n.get('role') == 'link'
                                              and isinstance(n.get('actions'), list) and n['actions'][:1] == ['jump']})
            if expanded:
                self._expanded_window_id = clean["window_id"]
            result["accessibility_tree"] = nodes
            return result
        except ComputerUseMCPError as exc:
            if isinstance(exc, ComputerUseInspectionError):
                raise
            raise invalid from exc

    def _enforce_call_policy(
        self, name: str, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        clean = dict(arguments or {})
        if name == "get_app_state":
            return self._policy_get_app_state(clean)
        if name == "perform_action":
            return self._policy_perform_action(clean)
        if name == "press_key":
            return self._policy_press_key(clean)
        if name == "activate_window":
            return self._policy_activate_window(clean)
        if name in {"doctor", "list_windows", "focused_window"}:
            return {}
        # Unreachable due to allowlist, but defensive.
        raise ComputerUsePolicyError(f"Tool {name!r} is not allowed.")

    def _policy_get_app_state(self, clean: dict[str, Any]) -> dict[str, Any]:
        # Reject screenshots unconditionally.
        if clean.get("include_screenshot"):
            raise ComputerUsePolicyError("Screenshots are not allowed during Scholar recovery.")
        # Reject broad app-identity/selection targeting; only an exact numeric
        # window_id is permitted.
        denied_identity = [
            key
            for key in (
                "app_id",
                "app_name_or_bundle_identifier",
                "pid",
                "title",
                "wm_class",
                "tty",
                "terminal_command",
                "terminal_cwd",
                "terminal_pid",
            )
            if key in clean
        ]
        if denied_identity:
            raise ComputerUsePolicyError(
                "get_app_state must target an exact window_id; broad identity keys "
                "are not allowed: " + ", ".join(denied_identity)
            )
        window_id = clean.get("window_id")
        if type(window_id) is not int or not 0 < window_id < 2**53:
            raise ComputerUsePolicyError(
                "get_app_state requires an exact numeric window_id."
            )
        allowed = {"window_id", "max_nodes", "max_depth", "verbose"}
        for key in list(clean):
            if key not in allowed:
                raise ComputerUsePolicyError(
                    f"get_app_state argument {key!r} is not allowed."
                )
        default_nodes = (self.max_nodes if clean["window_id"] == self._expanded_window_id
                         else min(self.max_nodes, INITIAL_ACCESSIBILITY_NODES))
        max_nodes = clean.get("max_nodes", default_nodes)
        max_depth = clean.get("max_depth", self.max_depth)
        if type(max_nodes) is not int or max_nodes <= 0 or max_nodes > self.max_nodes:
            raise ComputerUsePolicyError(
                f"get_app_state max_nodes must be between 1 and {self.max_nodes}."
            )
        if type(max_depth) is not int or max_depth <= 0 or max_depth > self.max_depth:
            raise ComputerUsePolicyError(
                f"get_app_state max_depth must be between 1 and {self.max_depth}."
            )
        clean["window_id"] = window_id
        clean["max_nodes"] = max_nodes
        clean["max_depth"] = max_depth
        clean["include_screenshot"] = False
        return clean

    def _policy_perform_action(self, clean: dict[str, Any]) -> dict[str, Any]:
        # Only an exact semantic element_index may be acted upon; no identifier
        # or role/name/text/states selector, no explicit action override.
        if "action" in clean:
            raise ComputerUsePolicyError(
                "perform_action must use the element's default action."
            )
        denied = [
            key
            for key in ("element_identifier", "name", "role", "states", "text")
            if key in clean
        ]
        if denied:
            raise ComputerUsePolicyError(
                "perform_action accepts only element_index: " + ", ".join(denied)
            )
        element_index = clean.get("element_index")
        if set(clean) != {"element_index"} or type(element_index) is not int or element_index < 0:
            raise ComputerUsePolicyError(
                "perform_action requires an exact numeric element_index."
            )
        return {"element_index": element_index}

    def _policy_press_key(self, clean: dict[str, Any]) -> dict[str, Any]:
        key = str(clean.get("key") or "")
        normalized = key.strip()
        if normalized not in ALLOWED_KEYS:
            raise ComputerUsePolicyError(
                f"press_key only allows {sorted(ALLOWED_KEYS)} during Scholar recovery."
            )
        denied_identity = [
            k
            for k in (
                "app_id",
                "pid",
                "title",
                "wm_class",
                "tty",
                "terminal_command",
                "terminal_cwd",
                "terminal_pid",
            )
            if k in clean
        ]
        if denied_identity:
            raise ComputerUsePolicyError(
                "press_key must target an exact window_id; broad identity keys "
                "are not allowed: " + ", ".join(denied_identity)
            )
        window_id = clean.get("window_id")
        if type(window_id) is not int or not 0 < window_id < 2**53:
            raise ComputerUsePolicyError(
                "press_key requires an exact numeric window_id."
            )
        return {"key": normalized, "window_id": window_id}

    def _policy_activate_window(self, clean: dict[str, Any]) -> dict[str, Any]:
        if set(clean) != {"window_id"}:
            raise ComputerUsePolicyError(
                "activate_window requires only an exact numeric window_id."
            )
        window_id = clean.get("window_id")
        if type(window_id) is not int or not 0 < window_id < 2**53:
            raise ComputerUsePolicyError(
                "activate_window requires an exact numeric window_id."
            )
        return {"window_id": window_id}

    # -- stdio transport ----------------------------------------------------

    def _write(self, message: dict[str, Any]) -> None:
        assert self.process is not None and self.process.stdin is not None
        payload = json.dumps(message, ensure_ascii=True, separators=(",", ":"))
        try:
            self.process.stdin.write(payload + "\n")
            self.process.stdin.flush()
        except (OSError, ValueError) as exc:
            raise ComputerUseMCPError(
                "Unable to write to Linux Computer Use: " + str(exc)
            ) from exc

    def _read_response(self, expected_id: int, *, timeout: float,
                       byte_limit: int | None = None) -> dict[str, Any] | None:
        process = self.process
        if process is None or process.stdout is None:
            raise ComputerUseMCPError("Computer Use is not running.")
        fd = process.stdout.fileno()
        limit = self.max_response_bytes if byte_limit is None else byte_limit
        self._response_bytes = 0
        deadline = time.monotonic() + timeout
        while True:
            self._check_cancelled()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ComputerUseTimeout("Computer Use request timed out.")
            length = self._read_buffer.find(b"\n") + 1
            if not length:
                allowance = limit - self._response_bytes - len(self._read_buffer)
                if allowance <= 0:
                    self.terminate()
                    raise ComputerUseMCPError("Computer Use output exceeded the response byte limit.")
                try:
                    ready, _, _ = select.select([fd], [], [], min(remaining, 0.25))
                    if not ready:
                        continue
                    chunk = os.read(fd, min(65536, allowance))
                except (OSError, ValueError) as exc:
                    raise ComputerUseMCPError("Computer Use output stream closed unexpectedly.") from exc
                if not chunk:
                    return None
                self._read_buffer.extend(chunk)
                continue
            self._response_bytes += length
            if self._response_bytes > limit:
                self.terminate()
                raise ComputerUseMCPError("Computer Use output exceeded the response byte limit.")
            line = self._read_buffer[:length]
            del self._read_buffer[:length]
            if not line.strip():
                continue
            try:
                message = json.loads(line)
            except (ValueError, RecursionError) as exc:
                raise ComputerUseMCPError("Computer Use returned invalid JSON.") from exc
            if isinstance(message, dict) and message.get("id") == expected_id:
                if "error" in message or message.get("jsonrpc") != _JSONRPC_VERSION:
                    raise ComputerUseMCPError("Computer Use rejected a JSON-RPC request.")
                return message.get("result")
            # Ignore notifications and unrelated responses.

    def _drain_stderr(self) -> None:
        assert self.process is not None and self.process.stderr is not None
        try:
            while True:
                chunk = self.process.stderr.read(4096)
                if not chunk:
                    break
                self._stderr_bytes += len(chunk.encode("utf-8", errors="replace"))
                if self._stderr_bytes > self.max_stderr_bytes:
                    self.terminate()
                    break
        except (OSError, ValueError):
            pass

    def _check_cancelled(self) -> None:
        if self._cancelled or (self._cancelled_callback is not None and self._cancelled_callback()):
            raise ComputerUseMCPError("Computer Use client was cancelled.")

    def _require_running(self) -> None:
        if self.process is None or self.process.poll() is not None:
            raise ComputerUseMCPError("Computer Use client is not running.")
        if self._closed:
            raise ComputerUseMCPError("Computer Use client is closed.")

    def _remaining_job_seconds(self) -> float:
        return self.job_deadline - (time.monotonic() - self._job_started_at)

    # -- facade -------------------------------------------------------------

    def doctor(self) -> dict[str, Any]:
        return self.call_tool("doctor", {})

    def list_windows(self) -> dict[str, Any]:
        return self.call_tool("list_windows", {})

    def focused_window(self) -> dict[str, Any]:
        return self.call_tool("focused_window", {})

    def get_app_state(
        self,
        *,
        window_id: int,
        max_nodes: int | None = None,
        max_depth: int | None = None,
    ) -> dict[str, Any]:
        arguments: dict[str, Any] = {"window_id": window_id}
        if max_nodes is not None:
            arguments["max_nodes"] = max_nodes
        if max_depth is not None:
            arguments["max_depth"] = max_depth
        return self.call_tool("get_app_state", arguments)

    def perform_action(self, *, element_index: int) -> dict[str, Any]:
        return self.call_tool("perform_action", {"element_index": element_index})

    def press_key(self, *, key: str, window_id: int) -> dict[str, Any]:
        return self.call_tool("press_key", {"key": key, "window_id": window_id})

    def activate_window(self, *, window_id: int) -> dict[str, Any]:
        return self.call_tool("activate_window", {"window_id": window_id})

    # -- shutdown -----------------------------------------------------------

    def cancel(self) -> None:
        self._cancelled = True
        self.terminate()

    def close(self) -> None:
        """Shut down gracefully (EOF) and reap the child."""
        self._closed = True
        if self.process is not None and self.process.poll() is None:
            if self.process.stdin is not None and not self.process.stdin.closed:
                try:
                    self.process.stdin.close()
                except OSError:
                    pass
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.terminate()
                return
        self._close_process_streams(self.process)
        self.process = None
        self._set_exited()

    def terminate(self) -> None:
        process = self.process
        self.process = None
        if process is None or process.poll() is not None:
            self._close_process_streams(process)
            return
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
        except (OSError, ProcessLookupError):
            try:
                process.terminate()
            except OSError:
                pass
        try:
            process.wait(timeout=3)
        except Exception:
            try:
                os.killpg(os.getpgid(process.pid), signal.SIGKILL)
            except (OSError, ProcessLookupError):
                process.kill()
            try:
                process.wait(timeout=3)
            except Exception:
                pass
        self._close_process_streams(process)

    @staticmethod
    def _close_process_streams(process: subprocess.Popen[str] | None) -> None:
        if process is None:
            return
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream is not None and not stream.closed:
                try:
                    stream.close()
                except OSError:
                    pass

    def _set_exited(self) -> None:
        self._closed = True

    def __enter__(self) -> "ComputerUseMCPClient":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        # On an exception, force-terminate; otherwise close gracefully.
        if exc_type is not None:
            self.terminate()
        else:
            self.close()


def doctor_readiness(payload: dict[str, Any], *, gnome_wayland: bool = False) -> ComputerUseCapabilities:
    """Interpret only the capabilities Lens uses; never propagate upstream prose."""
    platform = payload.get("platform")
    if isinstance(platform, dict):
        gnome_wayland = gnome_wayland or is_gnome_wayland({
            "XDG_CURRENT_DESKTOP": platform.get("xdg_current_desktop"),
            "XDG_SESSION_DESKTOP": platform.get("desktop_session"),
            "XDG_SESSION_TYPE": platform.get("xdg_session_type"),
            "WAYLAND_DISPLAY": platform.get("wayland_display"),
        })
    readiness = payload.get("readiness")
    if not isinstance(readiness, dict):
        readiness = {}
    register, tree, windows, focus, keyboard = (
        readiness.get(key) is True for key in (
            "can_register_mcp_tools", "can_build_accessibility_tree", "can_query_windows",
            "can_focus_windows", "can_send_development_input",
        )
    )
    if gnome_wayland:
        # GNOME Shell Introspect may list windows, and another backend may
        # advertise focus, but neither establishes control of a native GNOME
        # Wayland browser window. Require the Window Control extension probe.
        windowing = payload.get("windowing")
        extension = windowing.get("computer_use_linux_gnome_shell_extension") if isinstance(windowing, dict) else None
        focus = focus and isinstance(extension, dict) and extension.get("ok") is True
    accessibility = payload.get("accessibility")
    setting = accessibility.get("toolkit_accessibility") if isinstance(accessibility, dict) else None
    if gnome_wayland and isinstance(setting, dict) and str(setting.get("detail", "")).strip() == "false":
        tree = False
    blockers = tuple(code for ok, code in (
        (register, "runtime_incompatible"),
        (not gnome_wayland or windows and focus, "gnome_targeting_unavailable"),
        (tree, "accessibility_unavailable"),
        (gnome_wayland or windows and focus, "window_targeting_unavailable"),
        (keyboard, "keyboard_unavailable"),
    ) if not ok)
    return ComputerUseCapabilities(not blockers, blockers, register, tree, windows, keyboard, focus)


def scholar_identity_diagnostic(url: str) -> str:
    """Return a concise, log-safe Scholar identity string (never query strings)."""
    from urllib.parse import urlparse

    parsed = urlparse(url or "")
    path = parsed.path or ""
    detail = path.split("/scholar_case")[0] if "/scholar_case" in path else ""
    if not parsed.hostname:
        return "(no Scholar host)"
    return "scholar.google.com" + ("/scholar_case" if "/scholar_case" in path else "/search")


__all__ = [
    "ALLOWED_KEYS",
    "ALLOWED_TOOLS",
    "ComputerUseCapabilities",
    "ComputerUseMCPClient",
    "ComputerUseMCPError",
    "ComputerUsePolicyError",
    "ComputerUseTimeout",
    "REQUIRED_TOOL_NAMES",
    "doctor_readiness",
    "resolve_computer_use_command",
    "scholar_identity_diagnostic",
]
