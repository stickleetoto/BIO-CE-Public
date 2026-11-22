"""A live database opens only over a -wal that BIO CE wrote for that very file (D-127 fix, owner 2026-11-22).

SQLite applies whatever ``<file>-wal`` lies beside a database when it opens it. Another database's -wal there (a hand
copy, a sync tool) made any open (the app, an MCP server, a hook) show the other file's memories, and the next
writable close folded them into the file: the memories were gone. So, before any connection to a live database:

- a -wal without frames, or one a running BIO CE process holds open (its live log), is fine;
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
import json
import os
from pathlib import Path
import secrets
import sqlite3
import struct
import sys
import time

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
                         f"over the memories. Nothing was changed. Move {name}-wal and {name}-shm out of the folder "
                         "(keep them), then start BIO CE again.")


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
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    _kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    _INVALID = wintypes.HANDLE(-1).value

    def wal_in_use(database: str | Path) -> bool:
        """Another connection holds the -wal open (Windows refuses an open that shares nothing)."""
        handle = _kernel32.CreateFileW(f"{database}-wal", 0x80000000, 0, None, 3, 0x80, None)
        if handle == _INVALID:
            return ctypes.get_last_error() == 32  # ERROR_SHARING_VIOLATION
        _kernel32.CloseHandle(handle)
        return False

    def _started(handle) -> int:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not _kernel32.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            return 0
        return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime

    def _process_started(pid: int) -> int | None:
        """When process ``pid`` started; None when it is gone."""
        handle = _kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return 0 if ctypes.get_last_error() == 5 else None  # access denied: it runs (as someone else)
        try:
            return _started(handle)
        finally:
            _kernel32.CloseHandle(handle)

    _THIS_STARTED = _started(_kernel32.GetCurrentProcess())
else:  # BIO CE runs on Windows; elsewhere (tests on other systems) a held -wal can't be told apart
    def wal_in_use(database: str | Path) -> bool:
        return False

    def _process_started(pid: int) -> int | None:
        try:
            os.kill(pid, 0)
        except OSError:
            return None
        return 0

    _THIS_STARTED = 0


def _alive(record: dict) -> bool:
    started = _process_started(int(record.get("pid", -1)))
    return started is not None and (started == 0 or not record.get("started") or started == record["started"])


def _write_json(path: Path, data: dict) -> None:
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    with open(temporary, "w", encoding="utf-8") as stream:
        json.dump(data, stream)
        stream.flush()
        os.fsync(stream.fileno())  # a crash right after must still find it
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


class _Lock:
    """Serialises updates of ``<name>.wal.json`` between processes (a byte lock on ``<name>.lock``)."""

    def __init__(self, folder: Path, name: str) -> None:
        self.path = folder / f"{name}.lock"
        self.stream = None

    def __enter__(self) -> "_Lock":
        self.stream = open(self.path, "a+b")
        if sys.platform == "win32":
            import msvcrt

            for _attempt in range(50):
                try:
                    self.stream.seek(0)
                    msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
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


def _record(header: WalHeader) -> dict:
    return {"checkpoint": header.checkpoint, "salt1": header.salt1, "salt2": header.salt2}


def check(database: str | Path, *, writable: bool) -> "Session | None":
    """Before connecting to a live database: refuse a leftover -wal BIO CE did not write for this file
    (``LeftoverSidecarsError``, nothing touched); for a writable connection, record the session first."""
    path = Path(database)
    header = None
    if path.is_file() and has_frames(path):
        header = wal_header(path)
        if header is not None and not wal_in_use(path):
            _verdict(path, header)
    return Session(path, header) if writable else None


def _verdict(path: Path, header: WalHeader) -> None:
    folder = sessions_folder(path)
    if not folder.is_dir():
        return  # written by a version before this check (the first start after an upgrade): as before
    sessions = _sessions(folder, path.name)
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
            return
        if not follows(last, header):
            raise LeftoverSidecarsError(path, NOT_WRITTEN_HERE)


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
        self._data = {"db": self.name, "pid": os.getpid(), "started": _THIS_STARTED, "closed": False,
                      "identity": None, "tokens": []}
        if database.is_file():
            current = identity(database)
            self._data.update(identity=current.__dict__, tokens=[current.token])
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            _write_json(self.path, self._data)
            if header is None and not has_frames(database):
                # No frames: the next log may start afresh (new salts), and a crash before its first record must
                # still find it is its own; the header record restarts with it.
                with _Lock(self.folder, self.name):
                    if not has_frames(database):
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
            current = identity(self.database)
            if (self._data["identity"], self._data["tokens"]) != (current.__dict__, [current.token]):
                self._data.update(identity=current.__dict__, tokens=[current.token])
                _write_json(self.path, self._data)
        except (OSError, sqlite3.Error):
            pass
        if self._at_start is not None:
            self.note_wal(self._at_start)  # the log it opened over (a live one, or its own after a crash)

    def note_wal(self, header: WalHeader | None = None) -> None:
        """After a write: when the -wal's header changed, record it for every BIO CE process. Two processes may
        write in either order; a record one restart behind still matches (``follows``)."""
        header = header or wal_header(self.database)
        if header is None or header == self._seen:
            return
        try:
            with _Lock(self.folder, self.name):
                _write_json(self.folder / f"{self.name}.wal.json", _record(header))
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
                if record.get("closed") or not _alive(record):
                    path.unlink(missing_ok=True)
        except OSError:
            pass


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
