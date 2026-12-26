"""One ephemeral capability exchange per Law launch. No GTK or Pi imports."""
from __future__ import annotations

import json
import os
import secrets
import select
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .agent import CaseTextSource
from .authority_qa import AuthoritySource
from .paths import runtime_root
from .prior_briefs import PriorBriefLibrary
from .source_artifacts import export_source_artifacts
from .task_prerequisites import MESSAGES, Reason

MODES = {'law-question': 'general', 'this-authority': 'authority', 'prior-briefs': 'brief'}
AUTHORITY_REQUIRED = 'Open a case, statute, rule, case statement, report, brief or saved answer to ask about it.'
RETRY = 'Pi lost the connection while opening a Law source. See Terminal and try again.'
ROUTER_ERROR = 'Skill Selection failed. Check its model in Settings and try again.'
INVALID_CHOICE = 'Skill Selection did not return one supported skill. Try again.'
STARTUP = 'Law could not start. Check Pi and the Lens installation, then try again.'
START_SECONDS, ROUTE_SECONDS, PREPARE_SECONDS = 30, 60, 300
FRAME_LIMIT = 65536


@dataclass(frozen=True, repr=False)
class Binding:
    mode: str
    context: str
    execution: dict[str, str] = field(default_factory=dict)
    sources: tuple[CaseTextSource, ...] = ()
    snapshot: PriorBriefLibrary | None = None


class Unavailable(Exception):
    """Only fixed, user-facing messages may cross the worker boundary."""


def parse_selection(output: bytes) -> str:
    """Accept only a completed assistant response, never deltas, thoughts or user text."""
    try:
        replies = []
        for line in output.splitlines():
            event = json.loads(line)
            if event.get('type') == 'message_end' and event['message'].get('role') == 'assistant':
                replies.append(event['message'])
        if len(replies) != 1 or replies[0].get('stopReason') != 'stop':
            raise Unavailable(ROUTER_ERROR)
        blocks = replies[0]['content']
        if any(block['type'] not in ('text', 'thinking') for block in blocks):
            raise Unavailable(INVALID_CHOICE)
        choice = ''.join(block['text'] for block in blocks if block['type'] == 'text').strip()
        if choice not in MODES:
            raise Unavailable(INVALID_CHOICE)
        return choice
    except (KeyError, TypeError, AttributeError, ValueError) as exc:
        raise Unavailable(ROUTER_ERROR) from exc


def select_skill(wrapper: Path, env: dict[str, str], cancelled: Callable[[], bool]) -> str:
    """Run one isolated, tool-free Pi request; never pass its transcript to the answerer."""
    if cancelled():
        raise Unavailable(ROUTER_ERROR)
    deadline = time.monotonic() + ROUTE_SECONDS
    with subprocess.Popen(['bash', str(wrapper)], env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True) as proc:
        try:
            while not cancelled():
                if time.monotonic() >= deadline:
                    raise Unavailable('Skill Selection timed out. Please try again.')
                try:
                    output, _ = proc.communicate(timeout=.15)
                except subprocess.TimeoutExpired:
                    continue
                if proc.returncode or cancelled():
                    raise Unavailable(ROUTER_ERROR)
                return parse_selection(output)
            raise Unavailable(ROUTER_ERROR)
        finally:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


@dataclass(frozen=True, repr=False)
class Sources:
    authority: AuthoritySource | None
    briefs: PriorBriefLibrary
    library: Path
    token: str

    def prepare(self, skill: str, workspace: Path, cancelled: threading.Event) -> Binding:
        def check() -> None:
            if cancelled.is_set():
                raise Unavailable(RETRY)

        check()
        mode = MODES[skill]
        if mode == 'general':
            if not self.token.strip():
                raise Unavailable(MESSAGES[Reason.TOKEN])
            return Binding(mode, 'Research governing law. No current-case facts selected.',
                           {'token': self.token, 'library': str(self.library.absolute())})
        if mode == 'authority':
            if self.authority is None:
                raise Unavailable(AUTHORITY_REQUIRED)
            export = export_source_artifacts(self.authority.artifact(), workspace / 'authority', workspace=workspace)
            context = f"Authority manifest: {export['manifest_path']}\nAuthority metadata: {export['metadata_path']}"
            return Binding(mode, context)
        try:
            if self.briefs.sync(cancelled=cancelled.is_set).errors:
                raise Unavailable('Unable to index prior briefs. Check the Prior Briefs Folder and pandoc.')
            check()
            path = self.briefs.backup(workspace / 'prior_briefs.sqlite3')
            path.chmod(0o600)
            check()
            snapshot = PriorBriefLibrary(workspace / 'prior-brief-sources', path)
            sources = tuple(CaseTextSource('', '', brief.title, brief.document_date, brief.source_path,
                                           brief.text, authority_type='prior_brief', prior_brief_id=brief.brief_id)
                            for brief in snapshot.list_briefs())
        except Unavailable:
            raise
        except Exception:
            raise Unavailable('Unable to open prior briefs. Check the Prior Briefs Folder and pandoc.') from None
        if not sources:
            raise Unavailable('The Prior Brief Library is empty. Check the Prior Briefs Folder in Settings.')
        return Binding(mode, f'Indexed brief count: {len(sources)}. Use only the mounted snapshot; no case facts.',
                       sources=sources, snapshot=snapshot)


def _receive(conn: socket.socket, nonce: str, seconds: float) -> dict:
    deadline = time.monotonic() + seconds
    data = bytearray()
    while len(data) < FRAME_LIMIT:
        conn.settimeout(max(0, deadline - time.monotonic()))
        chunk = conn.recv(4096)
        if not chunk:
            raise ConnectionError
        data.extend(chunk)
        if b'\n' in chunk:
            if len(data) > FRAME_LIMIT or not data.endswith(b'\n') or data.count(b'\n') != 1:
                break
            msg = json.loads(data)
            if (not isinstance(msg, dict) or type(msg.get('v')) is not int or msg['v'] != 1
                    or not secrets.compare_digest(nonce, msg.pop('nonce', ''))):
                break
            del msg['v']
            return msg
    raise ValueError


def _reply(conn: socket.socket, **fields) -> None:
    frame = json.dumps({'v': 1, **fields}).encode() + b'\n'
    if len(frame) > FRAME_LIMIT:
        raise ValueError
    conn.settimeout(2)
    conn.sendall(frame)


class LawSession:
    """The object identity, not the consumed model-check ticket, owns publication."""

    def __init__(self, workspace: Path, sources: Sources, skill: str):
        if skill not in MODES:
            raise ValueError(INVALID_CHOICE)
        self.skill = skill
        self.workspace = workspace
        self.sources = sources
        self.state = 'selecting'
        self.cancelled = threading.Event()
        self.nonce = secrets.token_hex(32)
        self.directory = Path(tempfile.mkdtemp(prefix='l.', dir=runtime_root(create=True)))
        self.directory.chmod(0o700)
        self.path = self.directory / 's'
        self.listener = socket.socket(socket.AF_UNIX)
        self.connection = None
        try:
            self.listener.bind(str(self.path))
            self.path.chmod(0o600)
            self.listener.listen(1)
        except OSError:
            self.close()
            raise

    def close(self) -> None:
        self.cancelled.set()
        if self.state != 'bound':
            self.state = 'failed'
        for sock in (self.listener, self.connection):
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                sock.close()
        self.path.unlink(missing_ok=True)
        try:
            self.directory.rmdir()
        except OSError:
            pass

    def start(self, dispatch: Callable, publish: Callable[[Binding], bool], failed: Callable[[str], None]) -> None:
        threading.Thread(target=self._serve, args=(dispatch, publish, failed), daemon=True).start()

    def _serve(self, dispatch, publish, failed) -> None:
        message = STARTUP
        try:
            self.listener.settimeout(START_SECONDS)
            conn, _ = self.listener.accept()
            self.connection = conn
            self.listener.close()
            if self.cancelled.is_set() or _receive(conn, self.nonce, 5) != {'type': 'ready'}:
                raise ValueError
            _reply(conn, ok=True)
            message = RETRY
            choice = _receive(conn, self.nonce, 5)
            if choice != {'type': 'select', 'skill': self.skill} or self.cancelled.is_set():
                raise ValueError
            self.state = 'preparing'
            self._activate(conn, self.skill, dispatch, publish)
            return
        except Unavailable as exc:
            message = str(exc)
        except TimeoutError:
            message = 'Law timed out opening a source. Check Pi and try again.'
        except Exception:
            pass  # Never relay arbitrary worker, transport or filesystem prose.
        finally:
            notify = self.state != 'bound' and not self.cancelled.is_set()
            self.close()
            self.sources = None  # Do not retain the unchosen reader, library or token.
            if notify:
                dispatch(failed, message)

    def _activate(self, conn, skill, dispatch, publish) -> None:
        deadline = time.monotonic() + PREPARE_SECONDS
        complete = threading.Event()
        result = []
        sources = self.sources

        def prepare() -> None:
            try:
                result.append(sources.prepare(skill, self.workspace, self.cancelled))
            except Unavailable as exc:
                result.append(exc)
            except Exception:
                result.append(Unavailable('Unable to prepare the selected source. Check the source and try again.'))
            finally:
                complete.set()
                # Never remove a session transcript or a replacement workspace.
                self.cancelled.wait()
                if self.state != 'bound':
                    shutil.rmtree(self.workspace / 'authority', ignore_errors=True)
                    (self.workspace / 'prior_briefs.sqlite3').unlink(missing_ok=True)

        def check() -> None:
            if self.cancelled.is_set() or select.select([conn], [], [], 0)[0]:
                raise ConnectionError
            if time.monotonic() >= deadline:
                raise TimeoutError

        threading.Thread(target=prepare, daemon=True).start()
        while not complete.wait(.1):
            check()
        check()
        if not result:
            raise Unavailable('Unable to prepare the selected source. Check the source and try again.')
        binding = result[0]
        if isinstance(binding, Unavailable):
            raise binding
        published = threading.Event()

        def apply() -> bool:
            try:
                check()
                if publish(binding):
                    self.state = 'bound'
            except (OSError, ValueError):
                pass
            finally:
                published.set()
            return False

        dispatch(apply)
        while not published.wait(.1):
            check()
        if self.state != 'bound':
            raise Unavailable('Settings changed. Submit the question again.')
        try:
            _reply(conn, ok=True, context=binding.context, execution=binding.execution)
        except Exception:
            self.state = 'failed'
            raise
