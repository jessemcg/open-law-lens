"""Private, per-workspace Scholar attempt accounting; no source or query data.

The caller holds the nonblocking desktop lock for the entire transaction. A
published claim without a final status means the process did not finish; it
stops this run rather than licensing a retry. The Library is authoritative and
must be checked before consulting this record.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import stat
from dataclasses import asdict, dataclass
from pathlib import Path

_FILE = ".official-recovery.json"
_MAX_BYTES = 128 * 1024
_MAX_ATTEMPTS = 128
EMBEDDED_TIMEOUT_SECONDS = 120


@dataclass(frozen=True)
class RecoveryStatus:
    attempted: bool
    outcome: str
    stage: str
    reason_code: str
    previous_attempt: bool = False

    def to_json(self) -> dict:
        status = asdict(self)
        if not self.previous_attempt:
            del status["previous_attempt"]
        return status


def recovery_aliases(citation: str, cluster_id: str) -> set[str]:
    # Only canonical, corroborated identities reach this boundary. Store hashes
    # rather than raw citation/search strings or names in the workspace.
    return {
        hashlib.sha256(f"{kind}:{value.casefold()}".encode()).hexdigest()
        for kind, value in (("citation", citation), ("cluster", cluster_id)) if value
    }


class RecoveryAttempts:
    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        self.fd: int
        self.entries: list[dict]
        self.claimed: dict | None = None

    def __enter__(self) -> RecoveryAttempts:
        if not self.workspace.is_absolute() or self.workspace.resolve() != self.workspace:
            raise OSError("Recovery workspace must be an absolute private directory.")
        self.fd = os.open(self.workspace, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(self.fd)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise OSError("Recovery workspace is not private.")
            self.entries = self._read()
            return self
        except BaseException:
            os.close(self.fd)
            raise

    def __exit__(self, *exc) -> None:
        os.close(self.fd)

    def _read(self) -> list[dict]:
        try:
            fd = os.open(_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.fd)
        except FileNotFoundError:
            return []
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > _MAX_BYTES):
                raise OSError("Recovery record is not private or exceeds its limit.")
            entries = json.loads(handle.read(_MAX_BYTES + 1))
        if not isinstance(entries, list) or len(entries) > _MAX_ATTEMPTS:
            raise ValueError("Invalid recovery record.")
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("aliases"), list):
                raise ValueError("Invalid recovery entry.")
            if not all(isinstance(alias, str) and len(alias) == 64 for alias in entry["aliases"]):
                raise ValueError("Invalid recovery aliases.")
            if type(entry.get("stop")) is not bool:
                raise ValueError("Invalid recovery stop state.")
            status = entry.get("status")
            if status is not None:
                RecoveryStatus(**status)
        return entries

    def _write(self) -> None:
        data = json.dumps(self.entries, separators=(",", ":")).encode()
        if len(data) > _MAX_BYTES:
            raise OSError("Recovery record exceeds its limit.")
        temporary = _FILE + "." + secrets.token_hex(8)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=self.fd)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, _FILE, src_dir_fd=self.fd, dst_dir_fd=self.fd)
        finally:
            try:
                os.unlink(temporary, dir_fd=self.fd)
            except FileNotFoundError:
                pass

    def claim(self, aliases: set[str]) -> RecoveryStatus | None:
        if not aliases:
            return RecoveryStatus(False, "skipped", "identity", "insufficient_identity")
        matched = [entry for entry in self.entries if aliases.intersection(entry["aliases"])]
        for entry in matched:
            if entry["status"] is None:
                return RecoveryStatus(False, "interrupted", "attempt_record", "previous_attempt_interrupted", True)
        if matched:
            # A newly corroborated alias should also suppress future attempts.
            for entry in matched:
                entry["aliases"] = sorted(aliases.union(entry["aliases"]))
            self._write()
            status = RecoveryStatus(**matched[-1]["status"])
            return RecoveryStatus(False, status.outcome, status.stage, status.reason_code, status.attempted)
        if any(entry["status"] is None or entry["stop"] for entry in self.entries):
            return RecoveryStatus(False, "unavailable", "attempt_record", "run_recovery_stopped")
        if len(self.entries) >= _MAX_ATTEMPTS:
            return RecoveryStatus(False, "unavailable", "attempt_record", "attempt_limit")
        self.claimed = {"aliases": sorted(aliases), "status": None, "stop": False}
        self.entries.append(self.claimed)
        self._write()
        return None

    def finish(self, status: RecoveryStatus, *, aliases: set[str], stop: bool) -> None:
        assert self.claimed is not None
        self.claimed["status"] = status.to_json()
        self.claimed["aliases"] = sorted(aliases.union(self.claimed["aliases"]))
        self.claimed["stop"] = stop
        self._write()
