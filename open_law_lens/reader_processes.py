"""Window-owned reader lanes. Only background callers may wait for results."""
from concurrent.futures import CancelledError, Future
from dataclasses import dataclass, field
from multiprocessing import Pipe
import subprocess
import sys
import threading
import time
from typing import Callable

from .reader_jobs import Annotation, Decorations, DisplayText, Extraction

CUTOFF = 16_384
START_TIMEOUT = 5.0
JOB_TIMEOUT = 30.0
SUPERSEDED_GRACE = .1


@dataclass
class _Work:
    job: Extraction | Annotation
    current: Callable[[], bool]
    result: Future = field(default_factory=Future)


class _Lane:
    def __init__(self):
        self.condition = threading.Condition()
        self.pending: _Work | None = None
        self.thread: threading.Thread | None = None
        self.closed = False
        self.process = self.channel = None
        self.failures = self.serial = 0

    def submit(self, work: _Work):
        with self.condition:
            if self.closed or not work.current():
                raise CancelledError
            if self.pending:
                self.pending.result.cancel()
            self.pending = work
            if not self.thread:
                self.thread = threading.Thread(target=self._supervise, daemon=True)
                self.thread.start()
            self.condition.notify()
        return work.result.result()

    def close(self):
        with self.condition:
            if self.closed:
                return
            self.closed = True
            if self.pending:
                self.pending.result.cancel()
                self.pending = None
            self.condition.notify()
        if self.thread:
            # Keep Python alive through bounded child cleanup, never join on GTK.
            threading.Thread(target=self.thread.join, args=(2,), daemon=False).start()

    def _supervise(self):
        try:
            while True:
                with self.condition:
                    self.condition.wait_for(lambda: self.closed or self.pending)
                    if self.closed:
                        return
                    work, self.pending = self.pending, None
                self._complete(work)
                del work  # An idle supervisor must not retain the last opinion or its window.
        finally:
            self._retire()

    def _complete(self, work: _Work) -> None:
        try:
            if not work.current() or self.closed:
                raise CancelledError
            result = self._execute(work)
            if not work.current() or self.closed:
                raise CancelledError
            work.result.set_result(result)
        except Exception as exc:
            work.result.set_exception(exc)

    def _launch(self):
        self.channel, child = Pipe()
        with child:
            fd = child.fileno()
            self.process = subprocess.Popen(
                [sys.executable, '-I', '-B', '-m', 'open_law_lens.reader_worker', str(fd)],
                pass_fds=(fd,), cwd='/', env={'LANG': 'C.UTF-8'},
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )

    def _retire(self):
        process, channel = self.process, self.channel
        self.process = self.channel = None
        if process:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(.3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(.5)
        if channel:
            channel.close()

    def _exchange(self, work, starting):
        # A partial frame or a stopped reader can block recv *or send* past a
        # poll timeout. Keep the supervisor independent of both operations.
        channel = self.channel
        self.serial += 1
        serial = self.serial
        reply = Future()
        ready = threading.Event()

        def transfer():
            try:
                if starting and channel.recv() != 'ready':
                    raise OSError('Reader startup failed')
                if self.closed or not work.current():
                    reply.set_exception(CancelledError())
                    return
                ready.set()
                channel.send((serial, work.job))
                number, result = channel.recv()
                if number != serial:
                    raise OSError('Mismatched reader reply')
                reply.set_result(result)
            except Exception:
                reply.set_exception(OSError('Reader transport failed'))

        beginning = time.monotonic()
        threading.Thread(target=transfer, daemon=True).start()
        deadline = retire_at = None
        while not reply.done():
            now = time.monotonic()
            if self.closed:
                raise CancelledError
            # Also release the update guard when switching to a short read,
            # replay or empty display that won't submit another large job.
            if not work.current():
                retire_at = retire_at or now + SUPERSEDED_GRACE
                if now >= retire_at:
                    raise CancelledError
            if ready.is_set():
                deadline = deadline or now + JOB_TIMEOUT
                if now >= deadline:
                    raise TimeoutError('Reader operation timed out')
            elif now - beginning >= START_TIMEOUT:
                raise OSError('Reader startup timed out')
            try:
                return reply.result(.01)
            except TimeoutError:
                continue
        return reply.result()

    def _execute(self, work):
        starting = self.process is None
        try:
            if starting:
                self._launch()
            result = self._exchange(work, starting)
        except (CancelledError, TimeoutError):
            self._retire()
            raise
        except (OSError, ValueError, subprocess.SubprocessError):
            self._retire()
            self.failures += 1
            if self.closed or not work.current():
                raise CancelledError
            return work.job.run()
        self.failures = 0
        if result is None:
            raise ValueError('Reader preparation failed')
        return result


class ReaderProcesses:
    def __init__(self, *, enabled: bool = True):
        self.enabled = enabled
        self.extraction = _Lane()
        self.annotations = _Lane()

    def run(self, job: Extraction | Annotation, current: Callable[[], bool]) -> DisplayText | Decorations:
        lane = self.extraction if isinstance(job, Extraction) else self.annotations
        if lane.closed or not current():
            raise CancelledError
        large = len(job.text) >= CUTOFF or isinstance(job, Annotation) and '___' in job.text
        if self.enabled and large and lane.failures < 2:
            result = lane.submit(_Work(job, current))
        else:
            result = job.run()
        if lane.closed or not current():
            raise CancelledError
        if isinstance(job, Annotation):
            if not isinstance(result, Decorations):
                raise ValueError('Invalid annotations')
            result.validate(len(job.text))
        elif not isinstance(result, DisplayText):
            raise ValueError('Invalid display')
        return result

    def close(self) -> None:
        self.extraction.close()
        self.annotations.close()
