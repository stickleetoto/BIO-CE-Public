# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""A live database opens only over a -wal that BIO CE wrote for that very file (D-127 fix, owner 2026-11-22).

SQLite applies whatever ``<file>-wal`` lies beside a database when it opens it. Another database's -wal there (a hand
copy, a sync tool) made any open (the app, an MCP server, a hook) show the other file's memories, and the next
writable close folded them into the file: the memories were gone. So, before any connection to a live database:

- a -wal without frames, or one a running BIO CE writer has open (its live log: a session record whose process still
  runs; a file merely in use proves nothing, a scanner or a sync program holds files too), is fine;
- a -wal with frames that nobody holds open is a leftover. It is opened only when a BIO CE session of this database
  left it (a crash; or a writer closed while a reader still had the file, so neither could fold it in) and the file
  is the one that session had open, and its header follows the last one BIO CE saw; else ``LeftoverSidecarsError``
  and nothing is opened, deleted or changed;
- a folder without ``runtime/db-sessions`` (an earlier version wrote the files: the first start after an upgrade) is
  opened as before.

Where it is kept (``runtime/db-sessions`` beside the database), never any memory text:

- ``<name>.<pid>.<random>.session.json``: one per writable connection, written before it connects and removed when
  it closes with the -wal folded in. A killed process leaves it: its -wal is its own. When the -wal can't be folded in
  at close (a reader still has it), the record stays, marked closed, for the next start.
- ``<name>.wal.json``: the last -wal header (checkpoint sequence and salts) any BIO CE session saw after a write.
  SQLite restarts a -wal by adding 1 to both, so a header up to a few restarts after it is still this log.

The database file's identity is its NTFS file number and creation time plus a random token in the SQLite header's
``application_id`` field (unused by BIO CE before; versions that don't know it ignore it). A copy over the file keeps
its file number and creation time, so the token tells the copied file apart; a backup gets its own token.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import struct
import sys
import threading
import time

from bio_ce.process_status import ENDED, RUNNING, THIS_PROCESS_STARTED, process_state

NOT_WRITTEN_HERE = "not-written-here"
FILE_CHANGED = "file-changed"
FOLLOW_LIMIT = 8  # restarts of one -wal between two records (crashes right after a restart); a header further on is not its log
_WAL_MAGIC = (0x377F0682, 0x377F0683)
_WAL_HEADER = 32
_SESSION_SUFFIX = ".session.json"


class LeftoverSidecarsError(RuntimeError):
    """A -wal beside a live database that BIO CE did not write for that file: nothing was opened or changed."""

    def __init__(self, database: str | Path, reason: str) -> None:
        self.database = Path(database)
        self.reason = reason
        name = self.database.name
        why = ("was not written by BIO CE for this file" if reason == NOT_WRITTEN_HERE
               else "was written for another file that had this name before")
        super().__init__(f"BIO CE did not open {name}: the {name}-wal file beside it {why}, and SQLite would lay it "
                         "over the memories. Nothing was changed. Tell the user to open the BIO CE app, which "
                         "explains it. First, copy the whole data folder to another place; then either move "
                         f"{name}-wal and {name}-shm out of it (if that -wal was BIO CE's own, its last changes are "
                         f"lost and stay only in the copy) or put back the {name} it belongs to.")


class DiskSpaceError(RuntimeError):
    """A writable connection was not opened because its session record couldn't be written (owner 2026-11-24 item B:
    without the record, a crash would leave frames the next start can't tell are BIO CE's own). Nothing was written;
    read-only connections still open. ``disk_full``: the drive is full (otherwise another write error)."""

    def __init__(self, database: str | Path, *, disk_full: bool, reason: str = "") -> None:
        self.database = Path(database)
        self.disk_full = disk_full
        name = self.database.name
        why = ("there is not enough space on the drive for the record it keeps before writing" if disk_full
               else f"it could not write in the data folder ({reason or 'write error'})")
        super().__init__(f"BIO CE did not open {name} for writing: {why}. Nothing was written; reading still works. "
                         + ("Free some space on the drive, then try again." if disk_full else "Then try again."))


def _disk_full(exc: OSError) -> bool:
    return exc.errno == 28 or getattr(exc, "winerror", None) in (39, 112)  # ENOSPC, HANDLE_DISK_FULL, DISK_FULL


@dataclass(frozen=True)
class WalHeader:
    checkpoint: int
    salt1: int
    salt2: int


@dataclass(frozen=True)
class Identity:
    file_id: int
    created_ns: int
    token: int


def sessions_folder(database: str | Path) -> Path:
    return Path(database).parent / "runtime" / "db-sessions"


def has_frames(database: str | Path) -> bool:
    """The -wal is longer than its header (a stat only: opening the file costs more)."""
    try:
        return os.stat(f"{database}-wal").st_size > _WAL_HEADER
    except OSError:
        return False


def wal_header(database: str | Path) -> WalHeader | None:
    """The -wal's header when it has frames to apply; None when it has none (absent, empty, not a WAL file)."""
    path = Path(f"{database}-wal")
    if not has_frames(database):
        return None
    try:
        with open(path, "rb") as stream:
            data = stream.read(_WAL_HEADER)
            more = stream.read(1) != b""
    except FileNotFoundError:
        return None
    if len(data) < _WAL_HEADER or not more:
        return None
    magic, _version, _page, checkpoint, salt1, salt2, _sum1, _sum2 = struct.unpack(">8I", data)
    if magic not in _WAL_MAGIC:
        return None  # SQLite ignores a file that isn't a WAL
    return WalHeader(checkpoint, salt1, salt2)


def follows(seen: WalHeader, now: WalHeader) -> bool:
    """``now`` is ``seen`` or the same log restarted a few times (salt-1 and the checkpoint sequence +1 each)."""
    if now == seen:
        return True
    step = (now.salt1 - seen.salt1) % 2 ** 32
    return 1 <= step <= FOLLOW_LIMIT and (now.checkpoint - seen.checkpoint) % 2 ** 32 == step


def identity(database: str | Path) -> Identity:
    status = os.stat(database)
    created = getattr(status, "st_birthtime_ns", None) or status.st_ctime_ns
    with open(database, "rb") as stream:
        head = stream.read(72)
    token = int.from_bytes(head[68:72], "big") if len(head) >= 72 else 0
    return Identity(int(status.st_ino), int(created), token)


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateFileW.restype = wintypes.HANDLE
    _kernel32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                      wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    _kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _INVALID = wintypes.HANDLE(-1).value

    def wal_in_use(database: str | Path) -> bool:
        """Another connection holds the -wal open (Windows refuses an open that shares nothing)."""
        handle = _kernel32.CreateFileW(f"{database}-wal", 0x80000000, 0, None, 3, 0x80, None)
        if handle == _INVALID:
            return ctypes.get_last_error() == 32  # ERROR_SHARING_VIOLATION
        _kernel32.CloseHandle(handle)
        return False

    class _OVERLAPPED(ctypes.Structure):
        _fields_ = [("Internal", ctypes.c_void_p), ("InternalHigh", ctypes.c_void_p), ("Offset", wintypes.DWORD),
                    ("OffsetHigh", wintypes.DWORD), ("hEvent", wintypes.HANDLE)]

    _kernel32.LockFileEx.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                     wintypes.DWORD, ctypes.POINTER(_OVERLAPPED))
    _kernel32.UnlockFileEx.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                       ctypes.POINTER(_OVERLAPPED))
    _SHM_DMS = 128  # SQLite's Windows wal-index: every open connection holds a shared lock on this byte

    def sqlite_connection_open(database: str | Path) -> bool:
        """A live SQLite connection (any program's) has this database open in WAL mode: it holds SQLite's own lock
        in the -shm. A scanner or a sync program that merely holds a file open never takes it."""
        handle = _kernel32.CreateFileW(f"{database}-shm", 0xC0000000, 7, None, 3, 0x80, None)
        if handle == _INVALID:
            return False  # no -shm (or not openable): no connection is using it
        try:
            overlapped = _OVERLAPPED(Offset=_SHM_DMS)
            if _kernel32.LockFileEx(handle, 3, 0, 1, 0, ctypes.byref(overlapped)):  # exclusive, don't wait
                _kernel32.UnlockFileEx(handle, 0, 1, 0, ctypes.byref(overlapped))
                return False
            return ctypes.get_last_error() == 33  # ERROR_LOCK_VIOLATION: a connection holds it
        finally:
            _kernel32.CloseHandle(handle)
else:  # BIO CE runs on Windows; elsewhere (tests on other systems) a held -wal can't be told apart
    def wal_in_use(database: str | Path) -> bool:
        return False

    def sqlite_connection_open(database: str | Path) -> bool:
        return False

_THIS_STARTED = THIS_PROCESS_STARTED


def _process(record: dict) -> str:
    """The recorded writer's process: RUNNING (that very process: its ID and start time), ENDED, or UNKNOWN."""
    try:
        pid = int(record.get("pid", -1))
    except (TypeError, ValueError):
        return ENDED
    return process_state(pid, record.get("started") or None)


def _alive(record: dict) -> bool:
    """D-152 (owner 2026-11-28): only a writer that really runs skips the file checks. An ended one (its object kept
    by a handle some program holds) and one that can't be checked (item 2, option B) do not."""
    return _process(record) == RUNNING


def _write_json(path: Path, data: dict, *, durable: bool = True) -> None:
    """``durable``: flushed to the drive before it replaces the old one, so a power cut right after still finds it.
    A record a power cut may lose (the -wal header, the state after a checkpoint) skips that: the next start then
    reads the one before, which still matches (a header one restart behind; "pending" until the state after)."""
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    with open(temporary, "w", encoding="utf-8") as stream:
        json.dump(data, stream)
        if durable:
            stream.flush()
            os.fsync(stream.fileno())
    os.replace(temporary, path)


def _read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _sessions(folder: Path, name: str) -> list[tuple[Path, dict]]:
    found = []
    try:
        entries = list(folder.glob(f"{name}.*{_SESSION_SUFFIX}"))
    except OSError:
        return []
    for path in entries:
        record = _read_json(path)
        if record is not None and record.get("db") == name:
            found.append((path, record))
    return found


def _same_file(record: dict, current: Identity) -> bool:
    known = record.get("identity")
    if not known:
        return True  # it crashed before the new file it made was stat'ed
    return (known.get("file_id"), known.get("created_ns")) == (current.file_id, current.created_ns) and \
        current.token in record.get("tokens", [known.get("token")])


_THREADS = threading.Lock()  # this process's threads, one at a time (the byte lock is per open file)


class _Lock:
    """Serialises the checkpoints and their records between processes (a byte lock on ``<name>.lock``, opened each
    time so the data folder never stays held) and between this process's threads."""

    def __init__(self, folder: Path, name: str) -> None:
        self.path = folder / f"{name}.lock"
        self.stream = None
        # Whether the byte lock was taken: after about one second it goes on without it (as since 1.0.0), so a step
        # that is only safe under the lock checks this (owner review 3 of 1.1.1). Elsewhere than Windows: True.
        self.held = sys.platform != "win32"

    def __enter__(self) -> "_Lock":
        _THREADS.acquire()
        try:
            self.stream = open(self.path, "a+b")
        except OSError:
            _THREADS.release()
            raise
        if sys.platform == "win32":
            import msvcrt

            for _attempt in range(50):
                try:
                    self.stream.seek(0)
                    msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
                    self.held = True
                    break
                except OSError:
                    time.sleep(0.02)
        return self

    def __exit__(self, *_exc: object) -> None:
        if sys.platform == "win32":
            import msvcrt

            try:
                self.stream.seek(0)
                msvcrt.locking(self.stream.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        self.stream.close()
        _THREADS.release()


def _record(header: WalHeader) -> dict:
    return {"checkpoint": header.checkpoint, "salt1": header.salt1, "salt2": header.salt2}


def check(database: str | Path, *, writable: bool) -> "Session | None":
    """Before connecting to a live database: refuse a leftover -wal BIO CE did not write for this file
    (``LeftoverSidecarsError``, nothing touched); for a writable connection, record the session first."""
    path = Path(database)
    header = None
    if path.is_file() and has_frames(path):
        header = wal_header(path)
        # Owner 2026-11-24: a live log is a running BIO CE session (its process still runs) or a live SQLite
        # connection (SQLite's own lock in the -shm: another program that has the file open, such as a database
        # browser); never the file merely being in use: an antivirus scanner or a sync program holds files open too.
        if header is not None and not _live_writer(path) and not sqlite_connection_open(path):
            _verdict(path, header)
    return Session(path, header) if writable else None


def _live_writer(path: Path) -> bool:
    """A BIO CE writable connection to this file is open now: its session record is not closed and its process
    still runs (the same process id and start time)."""
    folder = sessions_folder(path)
    if not folder.is_dir():
        return False
    return any(not record.get("closed") and _alive(record) for _path, record in _sessions(folder, path.name))


def _never_written_here(folder: Path, name: str) -> bool:
    """No record of this file at all: no session, no -wal header and no file state. A writable connection of this
    version leaves a file state (``<name>.base.json``) or a -wal header (``<name>.wal.json``) that stays after it
    closes, so a file it ever wrote is never taken for an earlier version's."""
    return not any((folder / f"{name}{suffix}").exists() for suffix in (".base.json", ".wal.json"))


def _verdict(path: Path, header: WalHeader) -> None:
    folder = sessions_folder(path)
    if not folder.is_dir():
        return  # written by a version before this check (the first start after an upgrade): as before
    sessions = _sessions(folder, path.name)
    if not sessions and _never_written_here(folder, path.name):
        # This version never had this very file open for writing: its -wal is an earlier version's (the first start
        # after an upgrade), even when the other file of the folder already made the folder (release-qualification
        # 46860799638: memories.sqlite3 opened first, then v0.4.4-rc4's control.sqlite3-wal was refused). As before.
        return
    if not sessions:
        raise LeftoverSidecarsError(path, NOT_WRITTEN_HERE)
    current = identity(path)
    if not any(_same_file(record, current) for _path, record in sessions):
        raise LeftoverSidecarsError(path, FILE_CHANGED)
    seen = _read_json(folder / f"{path.name}.wal.json")
    if seen:
        try:
            last = WalHeader(int(seen["checkpoint"]), int(seen["salt1"]), int(seen["salt2"]))
        except (KeyError, TypeError, ValueError):
            last = None
        if last is not None and not follows(last, header):
            raise LeftoverSidecarsError(path, NOT_WRITTEN_HERE)
    if not _matches_base(path, current):
        raise LeftoverSidecarsError(path, FILE_CHANGED)


# The file as the -wal's frames expect it (owner 2026-11-24 item 3): its state after the last checkpoint BIO CE made,
# or when a session started with no frames. BIO CE's writable connections checkpoint only themselves
# (``wal_autocheckpoint`` 0), each time under the lock: "pending" first, the new state after. So while frames are
# left, the file is that state, or a checkpoint was cut off (pending: the file may be either).
_AFTER_CHECKPOINT = None  # tests: called between a checkpoint and its record
AUTO_CHECKPOINT_PAGES = 1000  # SQLite's own default, kept: the -wal is folded in once it grew this many pages
CHECKPOINT_COMMITS = 40  # or after this many commits of one session: a memory with its search rows is ~25 pages,
# so about SQLite's own 1,000 pages (measured 2026-11-24: 100 commits let the -wal reach 9.6 MB, SQLite's 4.0 MB)
CHECKPOINT_RETRY_COMMITS = 10  # sooner while a reader held the last one back, so the -wal is reused once it lets go


def _state(path: Path) -> dict:
    status = os.stat(path)
    with open(path, "rb") as stream:
        head = stream.read(100)
        size = int.from_bytes(head[16:18], "big") if len(head) >= 18 else 0
        page = 65536 if size == 1 else (size or 4096)
        stream.seek(0)
        first = stream.read(page)
    return {"identity": identity(path).__dict__, "size": status.st_size, "mtime_ns": status.st_mtime_ns,
            "page1": hashlib.sha256(first).hexdigest()}


def _accepted_cut_checkpoint(path: Path, base: dict | None) -> dict | None:
    """D-172: the file's state now, when ``base`` is a "pending" record (a checkpoint cut off, or failed, before it
    recorded the state after) of this very file that ``_matches_base`` accepts now: the file changed after "since",
    or is still the state before. None otherwise (no record, not pending, another file, what the check refuses, or a
    record whose values are not of the expected types). Called under the checkpoint lock."""
    try:
        if not base or not base.get("pending"):
            return None
        if base.get("state", {}).get("identity") != identity(path).__dict__:
            return None
        now = _state(path)
        if now["mtime_ns"] >= int(base.get("since", 0)) or now == base.get("before"):
            return now
    except (ValueError, TypeError, AttributeError):
        pass  # as 1.1.0, which never read these values here
    return None


def _matches_base(path: Path, current: Identity) -> bool:
    base = _read_json(sessions_folder(path) / f"{path.name}.base.json")
    if not base or base.get("state", {}).get("identity") != current.__dict__:
        return True  # nothing recorded for this very file (a new one, or before this check): as before
    now = _state(path)
    if now == base["state"]:
        return True
    if base.get("pending"):  # cut off in a checkpoint: the file changed after "since", or not at all
        return now["mtime_ns"] >= int(base.get("since", 0)) or now == base.get("before")
    return False


class Session:
    """One writable connection's record (see the module text). Never raises from its upkeep: a record that can't
    be written makes a later start more cautious, never a write fail."""

    def __init__(self, database: Path, header: WalHeader | None = None) -> None:
        self.database = database
        self.folder = sessions_folder(database)
        self.name = database.name
        self.path = self.folder / f"{self.name}.{os.getpid()}.{secrets.token_hex(4)}{_SESSION_SUFFIX}"
        self._seen: WalHeader | None = None
        self._at_start = header  # the -wal's header before connecting (None: no frames)
        self._commits = 0  # since this session's last checkpoint
        self._wal_size = 0  # the -wal's size then
        self._held_back = False  # a reader kept the last one from folding everything in
        self._data = {"db": self.name, "pid": os.getpid(), "started": _THIS_STARTED, "closed": False,
                      "identity": None, "tokens": []}
        if database.is_file():
            current = identity(database)
            self._data.update(identity=current.__dict__, tokens=[current.token])
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            _write_json(self.path, self._data)
        except OSError as exc:  # owner 2026-11-24 item B: no writable connection without its record
            raise DiskSpaceError(database, disk_full=_disk_full(exc), reason=exc.strerror or str(exc)) from exc
        if header is None and not has_frames(database):
            # No frames: the next log may start afresh (new salts), and a crash before its first record must still
            # find it is its own; the header record restarts with it.
            try:
                (self.folder / f"{self.name}.wal.json").unlink(missing_ok=True)
            except OSError:
                pass

    def opened(self, connection: sqlite3.Connection) -> None:
        """After connecting: give the file its token if it has none, and note the -wal."""
        try:
            token = int(connection.execute("PRAGMA application_id").fetchone()[0])
            if token == 0:
                token = secrets.randbits(31) | 1
                self._data["tokens"] = [0, token]  # a crash between the two writes still matches either
                _write_json(self.path, self._data)
                connection.execute(f"PRAGMA application_id = {token}")
            status = os.stat(self.database)  # the token from SQLite: no second open of the file
            current = Identity(int(status.st_ino), int(getattr(status, "st_birthtime_ns", None)
                                                       or status.st_ctime_ns), token)
            if (self._data["identity"], self._data["tokens"]) != (current.__dict__, [current.token]):
                self._data.update(identity=current.__dict__, tokens=[current.token])
                _write_json(self.path, self._data)
        except (OSError, sqlite3.Error):
            pass
        try:
            connection.execute("PRAGMA wal_autocheckpoint = 0")  # checkpoints go through checkpoint() (recorded)
        except sqlite3.Error:
            pass
        if self._at_start is not None:
            self.note_wal(self._at_start)  # the log it opened over (a live one, or its own after a crash)
            self._adopt_cut_checkpoint()  # D-172
        elif not has_frames(self.database):
            self._record_base(quick=True)  # the file the frames of this session will be written for

    def _adopt_cut_checkpoint(self) -> None:
        """D-172 (owner 2026-12-16, 1.1.1): a checkpoint cut off after it changed the file, before it recorded the
        file's new state, leaves a "pending" record. The check accepts that (the file changed after "since", or is
        still the state before), but the next checkpoint used to copy the recorded state as its "before", and if it
        was cut off too, the next start refused this very file as another file's.

        So when this connection opens over frames and the record is such a pending one, and the check accepts it
        now, the record becomes the file as it is. Only when it really holds the checkpoint lock: a checkpoint in
        progress holds it from its pending record to the state after, so a pending record seen under the lock is one
        whose checkpoint was cut off or failed. When the lock could not be taken (``_Lock`` goes on without it after
        about one second), the record may be one still being written: nothing is written (owner review 3 of 1.1.1).
        Only for the same file (identity) and only when the check accepts it, so nothing the check refuses is ever
        taken in. A record that can't be written is left as it is (the check stays as cautious as before)."""
        target = self.folder / f"{self.name}.base.json"
        try:
            with _Lock(self.folder, self.name) as lock:
                if not lock.held or not has_frames(self.database):
                    return
                now = _accepted_cut_checkpoint(self.database, _read_json(target))
                if now is not None:
                    _write_json(target, {"pending": False, "state": now})
        except (OSError, ValueError, TypeError):
            pass

    def _record_base(self, *, pending: bool = False, before: dict | None = None, quick: bool = False) -> bool:
        """Write the file's state now (``pending``: a checkpoint is about to change it). Under the lock. ``quick``:
        a recorded state with the same identity, size and modified time is taken as it is (a stat, no read).
        False when it couldn't be written."""
        target = self.folder / f"{self.name}.base.json"
        try:
            if quick:
                known = _read_json(target)
                status = os.stat(self.database)
                state = (known or {}).get("state", {})
                if known and not known.get("pending") and state.get("size") == status.st_size and \
                        state.get("mtime_ns") == status.st_mtime_ns and state.get("identity") == self._data["identity"]:
                    return True
                with _Lock(self.folder, self.name):
                    if not has_frames(self.database):  # still none: another session didn't start writing meanwhile
                        _write_json(target, {"pending": False, "state": _state(self.database)}, durable=False)
                return True
            if pending:
                _write_json(target, {"pending": True, "since": time.time_ns(), "before": before,
                                     "state": before})
                return True
            _write_json(target, {"pending": False, "state": _state(self.database)}, durable=False)
            return True
        except OSError:
            return False

    def checkpoint(self, connection: sqlite3.Connection, mode: str = "PASSIVE", *, wait: bool = True) -> bool:
        """A checkpoint BIO CE records: the state before ("pending"), then the state after. ``wait=False`` doesn't
        wait for readers (a busy file is just left as it is). True when every frame was folded in."""
        self._commits = 0
        if not has_frames(self.database):
            return True  # nothing to fold in: the file doesn't change
        try:
            with _Lock(self.folder, self.name):
                known = _read_json(self.folder / f"{self.name}.base.json") or {}
                # D-172 (owner review of 1.1.1, 2026-12-16): a session that was already open when another checkpoint
                # was cut off never passed through _adopt_cut_checkpoint; its own "before" must not be that stale
                # record either. When the record is a cut-off checkpoint the check accepts now, the file as it is.
                before = _accepted_cut_checkpoint(self.database, known) or known.get("state") or _state(self.database)
                if not self._record_base(pending=True, before=before):
                    return False  # item B: no change to the file it couldn't record (a full drive); frames stay
                previous = int(connection.execute("PRAGMA busy_timeout").fetchone()[0])
                if not wait:
                    connection.execute("PRAGMA busy_timeout = 0")
                size_before = _wal_size(self.database)
                try:
                    row = connection.execute(f"PRAGMA wal_checkpoint({mode})").fetchone()
                finally:
                    if not wait:
                        connection.execute(f"PRAGMA busy_timeout = {previous}")
                if _AFTER_CHECKPOINT is not None:
                    _AFTER_CHECKPOINT()
                self._record_base()
            _log_wal(self.database, mode, size_before, _wal_size(self.database), row)
            self._held_back = row is not None and (int(row[0]) != 0 or int(row[2]) < int(row[1]))
            return row is not None and int(row[0]) == 0
        except (OSError, sqlite3.Error):
            return False

    def after_commit(self, connection: sqlite3.Connection) -> None:
        """After a write: note the -wal, and fold it in now and then (what SQLite's own checkpoint did): after
        ``CHECKPOINT_COMMITS`` commits of this session, or once the -wal grew ``AUTO_CHECKPOINT_PAGES`` pages past its
        size at this session's last checkpoint. (A checkpoint doesn't shrink the file, so its size alone can't say.)"""
        self.note_wal()
        self._commits += 1
        try:
            size = os.stat(f"{self.database}-wal").st_size
        except OSError:
            return
        grown = (size - self._wal_size) // max(1, _page_size(connection))
        due = CHECKPOINT_RETRY_COMMITS if self._held_back else CHECKPOINT_COMMITS
        if self._commits >= due or grown >= AUTO_CHECKPOINT_PAGES:
            self.checkpoint(connection, "PASSIVE", wait=False)
            try:
                self._wal_size = os.stat(f"{self.database}-wal").st_size
            except OSError:
                self._wal_size = 0

    def note_wal(self, header: WalHeader | None = None) -> None:
        """After a write: when the -wal's header changed, record it for every BIO CE process. Two processes may
        write in either order; a record one restart behind still matches (``follows``)."""
        header = header or wal_header(self.database)
        if header is None or header == self._seen:
            return
        try:  # no lock: two writers in either order leave a header that still matches (``follows``)
            _write_json(self.folder / f"{self.name}.wal.json", _record(header), durable=False)
            self._seen = header
        except OSError:
            pass

    def end(self) -> None:
        """After the connection closed. With the -wal folded in, this record and every finished one go; when frames
        are left (a reader still has the file), this record stays, marked closed, as the -wal's owner."""
        try:
            if has_frames(self.database):
                self.note_wal()
                self._data["closed"] = True
                _write_json(self.path, self._data)
                for path, record in _sessions(self.folder, self.name):
                    if path != self.path and record.get("closed") and record.get("identity") == self._data["identity"]:
                        path.unlink(missing_ok=True)  # the same file's owner is recorded once
                return
            self.path.unlink(missing_ok=True)
            for path, record in _sessions(self.folder, self.name):
                # Only a record whose writer has surely ended goes: one that can't be checked may still be writing.
                if record.get("closed") or _process(record) == ENDED:
                    path.unlink(missing_ok=True)
        except OSError:
            pass


WAL_LOG = "wal.jsonl"  # runtime/diagnostics: one line per checkpoint BIO CE makes (numbers only)
WAL_LOG_LIMIT = 256 * 1024  # then it starts again in wal.jsonl, the earlier lines kept once in wal.jsonl.1


def _wal_size(database: Path) -> int:
    try:
        return os.stat(f"{database}-wal").st_size
    except OSError:
        return 0


def _log_wal(database: Path, mode: str, before: int, after: int, row) -> None:
    """The -wal's size around a checkpoint (owner 2026-11-24): bytes before and after, its frames, how many were
    folded in, and whether a reader held it back. Never raises."""
    try:
        target = database.parent / "runtime" / "diagnostics" / WAL_LOG
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_file() and target.stat().st_size > WAL_LOG_LIMIT:
            os.replace(target, target.with_name(WAL_LOG + ".1"))
        busy, frames, folded = (int(value) for value in (row or (-1, -1, -1)))
        line = {"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "file": database.name, "mode": mode.lower(),
                "wal_bytes_before": int(before), "wal_bytes_after": int(after), "frames": frames, "folded": folded,
                "busy": busy, "pid": os.getpid()}
        with open(target, "a", encoding="utf-8") as stream:
            stream.write(json.dumps(line) + "\n")
    except Exception:  # noqa: BLE001 - the log never changes what the checkpoint did
        pass


def _page_size(connection: sqlite3.Connection) -> int:
    try:
        return int(connection.execute("PRAGMA page_size").fetchone()[0])
    except sqlite3.Error:
        return 4096


def recorded_checkpoint(database: str | Path, connection: sqlite3.Connection) -> bool:
    """A TRUNCATE checkpoint by a connection that has no session (the MCP server's idle release), recorded the same
    way; it doesn't wait for readers."""
    path = Path(database)
    session = Session.__new__(Session)
    session.database, session.folder, session.name = path, sessions_folder(path), path.name
    if not session.folder.is_dir():
        return fold_in(connection)
    return session.checkpoint(connection, "TRUNCATE", wait=False)


def fold_in(connection: sqlite3.Connection) -> bool:
    """Fold the -wal into the file and empty it (TRUNCATE checkpoint) without waiting for readers; True when done.
    A reader holding an older snapshot leaves it for later: never an error."""
    try:
        previous = int(connection.execute("PRAGMA busy_timeout").fetchone()[0])
        connection.execute("PRAGMA busy_timeout = 0")
        try:
            row = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        finally:
            connection.execute(f"PRAGMA busy_timeout = {previous}")
        return row is not None and int(row[0]) == 0
    except sqlite3.Error:
        return False


def new_token(database: str | Path) -> None:
    """Give a database file that no one else has open (a backup just made) its own token."""
    with sqlite3.connect(str(database)) as connection:
        connection.execute(f"PRAGMA application_id = {secrets.randbits(31) | 1}")
    connection.close()
