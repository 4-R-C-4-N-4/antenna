"""Append-only, hash-chained JSONL storage; the only module that writes files.

Spec sections 14 and 21.6.
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from antenna.canonical import (
    SCHEMA_VERSION,
    ZERO_HASH,
    CanonicalError,
    canonical,
    parse_line,
    record_hash,
)
from antenna.clock import Clock, utc_iso


class StoreError(RuntimeError):
    pass


class LockBusy(StoreError):
    pass


class DataLock:
    """Non-blocking exclusive lock on a sidecar file, held for a command."""

    def __init__(self, path: Path):
        self.path = path
        self._fh = None

    def acquire(self) -> "DataLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+b")
        try:
            if sys.platform == "win32":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            fh.close()
            raise LockBusy("another antenna process is using the data dir") from exc
        self._fh = fh
        return self

    def release(self) -> None:
        if self._fh is None:
            return
        try:
            if sys.platform == "win32":
                import msvcrt

                self._fh.seek(0)
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally:
            self._fh.close()
            self._fh = None

    def __enter__(self) -> "DataLock":
        return self.acquire()

    def __exit__(self, *exc) -> None:
        self.release()


@dataclass
class LogState:
    """Result of reading a chain file. Parsing problems are collected, not raised."""

    path: Path
    exists: bool
    lines: list[bytes] = field(default_factory=list)  # complete lines, without "\n"
    records: list[dict | None] = field(default_factory=list)  # None where unparseable
    torn: bytes | None = None  # bytes after the last newline, if any
    parse_errors: list[str] = field(default_factory=list)
    retained_length: int = 0  # byte length up to and including the last newline

    @property
    def good_records(self) -> list[dict]:
        return [r for r in self.records if r is not None]


def read_log(path: Path) -> LogState:
    if not path.exists():
        return LogState(path=path, exists=False)
    data = path.read_bytes()
    state = LogState(path=path, exists=True)
    last_nl = data.rfind(b"\n")
    if last_nl == -1:
        complete, torn = b"", data
    else:
        complete, torn = data[: last_nl + 1], data[last_nl + 1 :]
    state.retained_length = len(complete)
    state.torn = torn if torn else None
    if complete:
        for i, line in enumerate(complete[:-1].split(b"\n")):
            state.lines.append(line)
            try:
                state.records.append(parse_line(line))
            except CanonicalError as exc:
                state.records.append(None)
                state.parse_errors.append(f"line {i}: {exc}")
    return state


def chain_errors(state: LogState, session: str | None = None) -> list[str]:
    """Structural chain checks: canonical lines, seq, prev_hash, hash, session."""
    errors = list(state.parse_errors)
    prev = ZERO_HASH
    for i, rec in enumerate(state.records):
        if rec is None:
            return errors  # cannot continue the chain past an unparseable line
        if rec.get("v") not in (1, 2):
            errors.append(f"seq {i}: unsupported schema version {rec.get('v')!r}")
        if rec.get("seq") != i:
            errors.append(f"line {i}: seq {rec.get('seq')!r} != {i}")
        if rec.get("prev_hash") != prev:
            errors.append(f"seq {i}: prev_hash mismatch")
        if rec.get("hash") != record_hash(rec):
            errors.append(f"seq {i}: hash mismatch")
        if session is not None and rec.get("session") != session:
            errors.append(f"seq {i}: session {rec.get('session')!r} != {session!r}")
        prev = rec.get("hash", "")
    if state.torn is not None:
        errors.append(f"torn tail ({len(state.torn)} bytes after the last newline)")
    return errors


def _write_checked(fh, data: bytes) -> int:
    return fh.write(data)


def mkdirs_durable(path: Path) -> None:
    """Create a directory and any missing parents, fsyncing each new entry's parent."""
    missing = []
    p = path
    while not p.exists():
        missing.append(p)
        if p.parent == p:
            break
        p = p.parent
    for d in reversed(missing):
        d.mkdir(exist_ok=True)
        _fsync_dir_strict(d.parent)


def _fsync_dir_strict(path: Path) -> None:
    if sys.platform == "win32":
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _fsync_dir(path: Path) -> None:
    if sys.platform == "win32":
        return
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


class ChainLog:
    """Appender for one chain file. Loads and validates the head on open."""

    def __init__(self, path: Path, session: str, clock: Clock, *, version: int = SCHEMA_VERSION):
        self.path = path
        self.session = session
        self.clock = clock
        state = read_log(path)
        errs = chain_errors(state, session if session != "*" else "*")
        if errs:
            raise StoreError(f"{path.name}: cannot append to a damaged log: {errs[0]}")
        self.records: list[dict] = state.good_records
        self.version = self.records[0]["v"] if self.records else version
        self.state = state

    @property
    def next_seq(self) -> int:
        return len(self.records)

    @property
    def head(self) -> dict:
        if not self.records:
            return {"seq": -1, "hash": ZERO_HASH}
        last = self.records[-1]
        return {"seq": last["seq"], "hash": last["hash"]}

    def append(self, rtype: str, **fields) -> dict:
        rec = {
            "v": self.version,
            "type": rtype,
            "session": self.session,
            "seq": self.next_seq,
            "prev_hash": self.records[-1]["hash"] if self.records else ZERO_HASH,
            "at": utc_iso(self.clock.utc_now()),
        }
        for k in fields:
            if k in rec or k == "hash":
                raise StoreError(f"field {k!r} is reserved")
        rec.update(fields)
        rec["hash"] = record_hash(rec)
        line = canonical(rec) + b"\n"  # raises on floats
        created = not self.path.exists()
        mkdirs_durable(self.path.parent)
        with open(self.path, "ab") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
        if created:
            _fsync_dir(self.path.parent)
        self.records.append(rec)
        return rec


def _jsonl_stems(directory: Path) -> list[str]:
    """Stems of ``*.jsonl`` entries. A missing directory is empty; any other
    scan error propagates (``Path.glob`` would silently yield nothing)."""
    try:
        with os.scandir(directory) as it:
            names = [e.name for e in it]
    except FileNotFoundError:
        return []
    return sorted(n[: -len(".jsonl")] for n in names if n.endswith(".jsonl") and len(n) > len(".jsonl"))


class DataDir:
    """Paths under the data directory and the only file-writing helpers."""

    def __init__(self, root: Path | str):
        self.root = Path(root)

    @property
    def sessions(self) -> Path:
        return self.root / "sessions"

    @property
    def vault_dir(self) -> Path:
        return self.root / "vault"

    @property
    def channel_dir(self) -> Path:
        return self.root / "channel"

    @property
    def quarantine_dir(self) -> Path:
        return self.root / "quarantine"

    @property
    def checkpoints_path(self) -> Path:
        return self.root / "checkpoints.jsonl"

    @property
    def lock_path(self) -> Path:
        return self.root / ".lock"

    def public_path(self, session: str) -> Path:
        return self.sessions / f"{session}.jsonl"

    def vault_path(self, session: str) -> Path:
        return self.vault_dir / f"{session}.jsonl"

    def ensure(self) -> None:
        for d in (self.root, self.sessions, self.vault_dir):
            mkdirs_durable(d)

    def lock(self) -> DataLock:
        return DataLock(self.lock_path)

    def session_ids(self) -> list[str]:
        return _jsonl_stems(self.sessions)

    def orphan_vaults(self) -> list[str]:
        vaults = _jsonl_stems(self.vault_dir)
        if not vaults:
            return []
        public = set(self.session_ids())
        return [s for s in vaults if s not in public]

    # --- writers used by recovery, calibration and doctor only ------------

    def probe_writable(self) -> None:
        mkdirs_durable(self.root)
        probe = self.root / ".doctor-probe"
        probe.write_bytes(b"ok")
        probe.unlink()

    def write_new_file(self, path: Path, data: bytes) -> None:
        """Create a new file (never overwrite) and fsync it."""
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "xb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        _fsync_dir(path.parent)

    def append_raw(self, path: Path, data: bytes) -> None:
        with open(path, "ab") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())

    def truncate(self, path: Path, length: int) -> None:
        with open(path, "r+b") as fh:
            fh.truncate(length)
            fh.flush()
            os.fsync(fh.fileno())

    def write_atomic(self, path: Path, data: bytes, *, exclusive: bool = False) -> None:
        """Publish a complete, fsynced file under its final name (never partial).

        The containing directory (and its parent, if the directory was just
        created) is fsynced so the entry survives power loss. With
        ``exclusive`` an existing file is never replaced.
        """
        mkdirs_durable(path.parent)
        import tempfile
        fd, name = tempfile.mkstemp(prefix=f".{path.name}.tmp-", dir=path.parent)
        tmp = Path(name)
        try:
            with os.fdopen(fd, "w+b") as fh:
                if _write_checked(fh, data) != len(data):
                    raise OSError("short atomic write")
                fh.flush()
                fh.seek(0)
                if fh.read() != data:
                    raise OSError("atomic read-back mismatch")
                os.fsync(fh.fileno())
            if exclusive:
                os.link(tmp, path)
            else:
                os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
        self.sync_dir_chain(path)

    def sync_dir_chain(self, path: Path) -> None:
        """fsync the directories from `path`'s parent up to the data root's parent."""
        d = path.parent
        stop = self.root.parent
        while True:
            _fsync_dir_strict(d)
            if d == stop or d.parent == d:
                break
            d = d.parent

    def stream_path(self, session: str, stream: str) -> Path:
        return self.public_path(session) if stream == "public" else self.vault_path(session)

    def quarantine_path(self, session: str, stream: str, seq: int, digest: str) -> Path:
        """Keyed by stream, the seq the repair's `recovered` record takes, and the bytes."""
        return self.quarantine_dir / f"{session}.{stream}.seq{seq}.{digest[:16]}.torn"

    def unrecognized_quarantine(self, session: str) -> list[Path]:
        if not self.quarantine_dir.exists():
            return []
        pat = re.compile(rf"^{re.escape(session)}\.(public|vault)\.seq\d+\.[0-9a-f]{{16}}\.torn$")
        return [q for q in sorted(self.quarantine_dir.glob(f"{session}.*")) if not pat.match(q.name)]

    def quarantine_files(self, session: str, stream: str) -> list[tuple[int, Path]]:
        if not self.quarantine_dir.exists():
            return []
        out = []
        for q in sorted(self.quarantine_dir.glob(f"{session}.{stream}.seq*.torn")):
            m = re.match(rf"^{re.escape(session)}\.{stream}\.seq(\d+)\.[0-9a-f]{{16}}\.torn$", q.name)
            if m:
                out.append((int(m.group(1)), q))
        return out

    def checkpoint_targets(self) -> list[str]:
        st = read_log(self.checkpoints_path)
        return sorted(
            {
                r["target_session"]
                for r in st.good_records
                if r.get("type") == "checkpoint" and isinstance(r.get("target_session"), str)
            }
        )


def read_head(path: Path) -> dict | None:
    """Seq and hash of the last complete record, without exposing contents."""
    st = read_log(path)
    recs = st.good_records
    if not recs:
        return None
    return {"seq": recs[-1]["seq"], "hash": recs[-1]["hash"]}
