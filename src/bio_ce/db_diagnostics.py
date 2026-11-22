# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""What BIO CE records when a database error happens (D-114, owner 2026-11-22: "watch with the device on").

A rare "database disk image is malformed" was seen in a test (D-114) while the file itself was whole. To tell next
time what went wrong, each serious SQLite error is recorded where it happens, as one JSON line in the data folder's
``runtime/diagnostics/db-errors.jsonl`` and in the log:

- the SQLite extended error code and its name, and SQLite's own message (capped; it names no stored values);
- whether the database file, its -wal and its -shm exist, their sizes and modification times;
- the process and the thread, and where in BIO CE it happened.

Never what a memory or a connection says. Normal conditions are not recorded: a constraint (a revision conflict), a
busy or locked file (another BIO CE process is writing). Recording never raises and never changes what the caller
does with the error. The file is kept small (it starts again past ``LIMIT`` bytes).
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import sqlite3
import threading
from typing import Iterator

DIAGNOSTICS_FILE = "db-errors.jsonl"
LIMIT = 512 * 1024
_NORMAL = ("SQLITE_BUSY", "SQLITE_LOCKED", "SQLITE_CONSTRAINT")
_logger = logging.getLogger("bio_ce.db")


def diagnostics_path(database: str | Path) -> Path:
    return Path(database).parent / "runtime" / "diagnostics" / DIAGNOSTICS_FILE


def _file(path: Path) -> dict:
    try:
        stat = path.stat()
    except OSError:
        return {"exists": False}
    return {"exists": True, "size": int(stat.st_size),
            "modified": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(timespec="milliseconds")}


def note(exc: BaseException, database: str | Path, *, where: str) -> dict | None:
    """Record a serious SQLite error that happened on ``database``; returns the record (None when not recorded)."""
    try:
        if not isinstance(exc, sqlite3.DatabaseError) or isinstance(exc, sqlite3.IntegrityError):
            return None
        name = str(getattr(exc, "sqlite_errorname", "") or "")
        if name.startswith(_NORMAL):
            return None
        path = Path(database)
        if str(database) == ":memory:" or not path.parent.is_dir():
            return None
        record = {
            "at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "where": where, "file": path.name, "error": type(exc).__name__,
            "sqlite_errorcode": getattr(exc, "sqlite_errorcode", None), "sqlite_errorname": name or None,
            "message": str(exc)[:200], "pid": os.getpid(), "thread": threading.current_thread().name,
            "thread_id": threading.get_ident(),
            "files": {"db": _file(path), "wal": _file(path.with_name(path.name + "-wal")),
                      "shm": _file(path.with_name(path.name + "-shm"))},
        }
        line = json.dumps(record, sort_keys=True)
        _logger.warning("database error: %s", line)
        target = diagnostics_path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        mode = "w" if target.is_file() and target.stat().st_size > LIMIT else "a"
        with open(target, mode, encoding="utf-8") as handle:
            handle.write(line + "\n")
        return record
    except Exception:  # noqa: BLE001 - recording never changes what happens to the error
        return None


@contextmanager
def watched(database: str | Path, where: str) -> Iterator[None]:
    """Record a serious SQLite error raised inside the block, then let it go on as it was."""
    try:
        yield
    except sqlite3.DatabaseError as exc:
        note(exc, database, where=where)
        raise


__all__ = ["DIAGNOSTICS_FILE", "LIMIT", "diagnostics_path", "note", "watched"]
