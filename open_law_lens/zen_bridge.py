"""Local Zen Companion transport. No document, key or URL logging.

The GUI advertises a lease; the caller holding RecoveryLock serves one job
at a time independently (including from an embedded or standalone CLI).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import stat
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from zipfile import ZipFile, ZipInfo

ZEN_APP = 'app.zen_browser.zen'
LEASE = 37843
JOB = 37844
LIMIT = 12 * 1024 * 1024


class Unavailable(Exception):
    pass


def directory() -> Path:
    state = Path(os.environ.get('XDG_STATE_HOME', ''))
    return (state if state.is_absolute() else Path.home() / '.local/state') / 'open-law-lens-zen'


def enabled() -> bool:
    try:
        (directory() / 'enabled').lstat()
    except FileNotFoundError:
        return False
    except OSError:
        pass  # Let the private key check report an inaccessible pairing.
    return True


def _private(root: Path) -> None:
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise Unavailable('Unsafe pairing directory')


def _key() -> bytes:
    root = directory()
    _private(root)
    fd = os.open(root / 'pair.key', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as f:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_nlink != 1):
            raise Unavailable('Unsafe pairing file')
        key = f.read(65)
    if not re.fullmatch(b'[0-9a-f]{64}', key):
        raise Unavailable('Invalid pairing')
    return key


def _mac(key: bytes, data: bytes) -> str:
    return hmac.new(key, data, hashlib.sha256).hexdigest()


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:
        # Static landing page only. The launch marker stays in the URL fragment.
        if self.path != '/start':
            return self.send_error(404)
        body = b'<title>Open Law Lens - Research</title>Connecting to Zen Companion...'
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Security-Policy', "default-src 'none'")
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        server = self.server
        length = self.headers.get('Content-Length', '')
        origin = self.headers.get('Origin', '')
        if (self.headers.get('Host') != f'127.0.0.1:{server.server_port}'
                or not re.fullmatch(r'moz-extension://[a-f0-9-]+', origin)
                or self.headers.get('Content-Type') != 'application/json'
                or self.headers.get('Transfer-Encoding') or not re.fullmatch('[0-9]{1,8}', length)
                or int(length) > LIMIT or self.path not in ('/hello', '/take', '/reply')):
            return self.send_error(403)
        raw = self.rfile.read(int(length))
        if len(raw) != int(length):
            return self.send_error(400)
        try:
            payload = server.exchange(self.path, raw, self.headers.get('X-Lens', ''))
        except (ValueError, TypeError, RecursionError):
            return self.send_error(403)
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class _Server(HTTPServer):
    # Single consumer. A dispatch is consumed even when the connection breaks.
    timeout = 0.1
    allow_reuse_address = True

    def __init__(self, port: int, key: bytes):
        self.key = key
        self.challenge = ''
        self.command = None
        self.result = None
        self.ticket = ''
        self.launch_marker = ''
        self.deadline = float('inf')
        super().__init__(('127.0.0.1', port), _Handler)

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(2)
        return sock, address

    def finish_request(self, request, client_address) -> None:
        # A socket inactivity timeout alone would allow an indefinitely slow peer.
        def expire():
            try:
                request.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        timer = threading.Timer(max(0, min(3, self.deadline - time.monotonic())), expire)
        timer.daemon = True
        timer.start()
        try:
            super().finish_request(request, client_address)
        finally:
            timer.cancel()

    def handle_error(self, request, client_address) -> None:
        pass  # Broken connections are not permission to replay a navigation.

    def exchange(self, path: str, raw: bytes, signature: str) -> bytes:
        if time.monotonic() >= self.deadline:
            raise ValueError
        if path == '/hello':
            if not re.fullmatch(b'[0-9a-f]{64}', raw):
                raise ValueError
            nonce = raw.decode('ascii')
            self.challenge = secrets.token_hex(32)
            data = {'challenge': self.challenge}
        else:
            if not hmac.compare_digest(signature, _mac(self.key, path.encode() + b':' + raw)):
                raise ValueError
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise ValueError
            nonce = body.get('nonce')
            if not isinstance(nonce, str) or not re.fullmatch('[0-9a-f]{64}', nonce):
                raise ValueError
            if path == '/take' and self.challenge and body.get('challenge') == self.challenge:
                self.challenge = ''
                if self.server_port == LEASE:
                    data = {'op': 'warm'}
                elif self.command is not None and time.monotonic() < self.deadline:
                    self.ticket = secrets.token_hex(32)
                    data = dict(self.command, ticket=self.ticket)
                    self.command = None
                else:
                    data = {'op': 'idle'}
            elif (path == '/reply' and self.ticket and body.get('ticket') == self.ticket
                  and isinstance(body.get('result'), dict)):
                self.ticket = ''
                self.result = body['result']
                data = {'op': 'ack'}
            else:
                raise ValueError
        if self.launch_marker and (data.get('op') == 'warm' or 'ticket' in data):
            data['launch'] = self.launch_marker
            self.launch_marker = ''
        text = json.dumps(data, separators=(',', ':'))
        mac = _mac(self.key, f'response:{nonce}:{text}'.encode())
        return json.dumps({'data': text, 'mac': mac}).encode()


def _launch_if_stopped(server: _Server) -> None:
    # Only launch the opted-in Flatpak. Never send a URL to the default handler.
    if not shutil.which('flatpak'):
        return
    try:
        ps = subprocess.run(['flatpak', 'ps', '--columns=application'], timeout=2,
                            capture_output=True, text=True, check=True)
        if ZEN_APP not in ps.stdout.split():
            marker = secrets.token_hex(24)
            url = f'http://127.0.0.1:{server.server_port}/start#{marker}'
            # Zen's blank window is unsynced: keep the disposable marker
            # separate from the user's restored workspace and pinned tabs.
            subprocess.Popen(['flatpak', 'run', ZEN_APP, '--blank-window', url],
                             start_new_session=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            server.launch_marker = marker
    except (OSError, subprocess.SubprocessError):
        pass


def start_lease() -> threading.Event:
    stop = threading.Event()

    def advertise():
        try:
            with _Server(LEASE, _key()) as server:
                if not stop.is_set():
                    _launch_if_stopped(server)
                while not stop.is_set():
                    server.handle_request()
        except (OSError, Unavailable):
            return  # Optional; individual requests report readiness failures.

    if enabled():
        threading.Thread(target=advertise, daemon=True, name='zen-lease').start()
    return stop


class Session:
    """One bounded transaction. The caller owns the process-wide recovery lock."""
    def __init__(self, timeout: float, cancelled=None):
        self.deadline = time.monotonic() + min(timeout, 120)
        self.cancelled = cancelled

    def __enter__(self):
        self.server = _Server(JOB, _key())
        self.server.deadline = self.deadline
        return self

    def __exit__(self, *args):
        self.server.server_close()

    def request(self, op: str, **fields) -> dict:
        server = self.server
        if self.cancelled and self.cancelled():
            raise InterruptedError
        server.result = None
        server.command = dict(fields, op=op)
        start = time.monotonic()
        launched = False
        while time.monotonic() < self.deadline:
            if self.cancelled and self.cancelled():
                raise InterruptedError
            if server.result is not None:
                return server.result
            if server.command is not None and time.monotonic() - start > 3 and not launched:
                launched = True
                if op != 'ping':
                    _launch_if_stopped(server)
            if server.command is not None and time.monotonic() - start > 12:
                raise Unavailable
            server.handle_request()
        raise TimeoutError


def setup(action: str, destination: str | None) -> int:
    root = directory()
    try:
        if action == 'build':
            source = Path(__file__).parent / 'zen'
            path = Path(destination or 'open-law-lens-zen.xpi').absolute()
            if path.suffix.lower() != '.xpi':
                print('Choose a new .xpi file for local installation in Zen.')
                return 1
            with ZipFile(path, 'x') as archive:
                for name in ('manifest.json', 'background.js', 'extract.js', 'options.html',
                             'options.js', 'parked.html', 'parked.js'):
                    # Reproducible across checkout mtimes and umasks, including the GitHub XPI.
                    entry = ZipInfo(name)
                    entry.create_system = 3
                    entry.external_attr = 0o100644 << 16
                    archive.writestr(entry, (source / name).read_bytes())
            print('Unsigned Zen Companion package:', path)
            return 0
        if action == 'prepare':
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
            _private(root)
            try:
                fd = os.open(root / 'pair.key', os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                pass
            else:
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(secrets.token_hex(32).encode())
            _key()
            print('Choose this private file in Zen Companion preferences:', root / 'pair.key')
            return 0
        _private(root)
        if action == 'disable':
            (root / 'enabled').unlink(missing_ok=True)
            print('Companion disabled. Restart Lens. Remove the add-on separately in Zen.')
            return 0
        with Session(8) as session:
            if session.request('ping') != {'version': 1}:
                raise Unavailable
        if action == 'enable' and not enabled():
            (root / 'enabled').touch(mode=0o600, exist_ok=False)
        print('Zen Companion connected;', 'enabled' if enabled() else 'not enabled')
        return 0
    except (OSError, Unavailable):
        print('Zen Companion unavailable. Check the pairing, private files, output path and browser.')
        return 1
