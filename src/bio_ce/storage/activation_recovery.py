# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Verify an interrupted, explicitly approved activation. No schema installation on restart."""

from contextlib import contextmanager, ExitStack
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import stat
from uuid import uuid4

from bio_ce import flag_cutover
from bio_ce.control_store import ControlStoreError
from bio_ce.storage import backup, project_schema
from bio_ce.storage.activation_appends import checked_appends
from bio_ce.storage.move_receipts import _pair
from bio_ce.storage.project_schema import ProjectSchemaError


_ERROR = "Project activation could not be verified. Keep the original database pair and backup."
_OPERATION = r"[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}"


def _require(condition):
    if not condition:
        raise ProjectSchemaError(_ERROR)


@contextmanager
def writers(control, store):
    # Acquire control first. Commit its evidence while the memory writer is
    # still held. Never wait for control again until the memory lock is gone.
    with ExitStack() as memory, control.held_write():
        memory.enter_context(store.together())
        yield


def require_original_control(control):
    """A prepared, damaged or completed transition cannot be used in legacy mode."""
    with control._lock, flag_cutover.snapshot(control._connection):
        if flag_cutover.read(control._connection) is not None:
            raise ControlStoreError(_ERROR)


def _record(db):
    return db.execute("SELECT value,updated_at FROM main.app_settings WHERE key=?", (flag_cutover.KEY,)).fetchone()


def _boundary(db):
    _require(flag_cutover._guard(db))
    opened = frozenset(row[0] for row in db.execute("SELECT flag_id FROM main.memory_flags WHERE status='open'"))
    return flag_cutover.Boundary(flag_cutover._upper(db), opened).encode()


def _file(path):
    info = path.lstat()
    _require(not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    _require(stat.S_ISREG(info.st_mode) and info.st_ino and info.st_nlink == 1)
    return info.st_dev, info.st_ino, getattr(info, "st_birthtime_ns", 0), info.st_size, info.st_mtime_ns


def _desktop_backup(store, operation):
    # Never interpret a directory, path or free-form file name from a database.
    source = Path(store.path).absolute()
    _require(source.name == "memories.sqlite3" and source.parent.name == "data")
    _require(not source.drive.startswith("\\\\") and source == source.resolve(strict=True))
    folder = source.parent.parent / "backups"
    info = folder.lstat()
    _require(stat.S_ISDIR(info.st_mode) and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    return folder / f"before-projects-{operation}.sqlite3"


def verified_backup(saved):
    """Bind both files across validation, including a byte-identical replacement."""
    paths = (saved, backup.pair_path(saved))
    identities = tuple(map(_file, paths))
    hashes = tuple(map(backup.file_sha256, paths))
    backup.validate_database(saved, standalone=True)
    _require(backup.check_pair(saved) == (backup.PAIR_MATCHED, paths[1]))
    _require(identities == tuple(map(_file, paths)))
    _require(hashes == tuple(map(backup.file_sha256, paths)))
    _require(identities == tuple(map(_file, paths)))
    return identities, hashes


def _contents(digest, db, *, memory, active=False, appends=None):
    """Stream original rows. Backup files alone omit capture data and cannot attest to live authority."""
    _require(db.execute("PRAGMA main.user_version").fetchone()[0] == (1 if memory else 2))
    _require(db.execute("PRAGMA main.journal_mode").fetchone()[0] == "wal")
    _require([row[0] for row in db.execute("PRAGMA main.quick_check")] == ["ok"])
    _require(not db.execute("PRAGMA main.foreign_key_check").fetchone())
    _require(not db.execute("SELECT 1 FROM sqlite_temp_master LIMIT 1").fetchone())
    version = db.execute("PRAGMA main.schema_version").fetchone()[0]
    # Only the exact approved additive statements may separate these snapshots.
    digest.update(repr((memory, version - (len(project_schema._DDL) if active else 0))).encode())
    for row in db.execute("SELECT type,name,tbl_name,sql FROM main.sqlite_master ORDER BY type,name"):
        kind, name, table, sql = row
        if active and name in project_schema._EXPECTED:
            if kind == "table":
                _require(not db.execute(f'SELECT 1 FROM main."{name}" LIMIT 1').fetchone())
            continue
        # Never run a caller-supplied trigger while changing the transition row.
        _require(kind != "trigger" or table.lower() != "app_settings")
        digest.update((repr(tuple(row)) + "\n").encode())
        if kind != "table":
            continue
        _require(re.fullmatch(r"[A-Za-z0-9_]+", name))
        # The FTS index and text are covered by their backing tables. Do not
        # invoke a virtual table supplied by an unknown database.
        if sql and sql.upper().startswith("CREATE VIRTUAL"):
            _require(memory and name == "memory_fts")
            continue
        order = {"memory_fts_config": "k", "memory_fts_idx": "segid,term"}.get(name, "rowid")
        where = " WHERE key IS NOT ?" if not memory and name == "app_settings" else ""
        selected = f'SELECT * FROM main."{name}"{where} ORDER BY {order}'
        rows = db.execute(selected, (flag_cutover.KEY,) if where else ())
        if appends is not None:
            rows = appends.original_rows(rows, name, selected, memory=memory)
        for item in rows:
            digest.update((repr(tuple(item)) + "\n").encode())


def _receipt(control, store, saved, operation, active, verified, *, appends=None):
    db = control._connection
    pair = _pair(control, store)
    boundary = _boundary(db)
    if appends is not None:
        # The current guard and sequence must still be valid. A legacy AI
        # closing a mark cannot change which marks the owner protected.
        boundary = appends.boundary
    stamp = _record(db)[1]
    digest = sha256(repr((operation, pair, boundary, stamp, verified)).encode())
    _contents(digest, db, memory=False, appends=appends)
    _contents(digest, store._connection, memory=True, active=active, appends=appends)
    _require(pair == _pair(control, store))
    _require(verified[0] == (_file(saved), _file(backup.pair_path(saved))))
    return json.dumps({"preparing": operation, "cutover": boundary, "proof": digest.hexdigest()},
                      separators=(",", ":"))


def prepare(control, store, saved, verified):
    """Called with both original writers and a verified backup, before staging the memory DDL."""
    db = control._connection
    name = re.fullmatch(rf"before-projects-({_OPERATION})\.sqlite3", saved.name)
    operation = name[1] if name else uuid4().hex
    _require(_record(db)[0] == _boundary(db))
    evidence = _receipt(control, store, saved, operation, False, verified)
    changed = db.execute("UPDATE main.app_settings SET value=? WHERE key=?", (evidence, flag_cutover.KEY))
    _require(changed.rowcount == 1 and _record(db)[0] == evidence)
    return evidence


def finish(control, store, *, expected=None, saved=None):
    """Only the desktop can cancel an uncommitted setup or acknowledge both completed writes."""
    try:
        db = control._connection
        with control._lock, flag_cutover.snapshot(db):
            initial = _record(db)
        if expected is None and (initial is None or type(initial[0]) is not str
                                 or not initial[0].startswith('{"preparing":')):
            return
        _require(initial and (expected is None or initial[0] == expected))
        operation = json.loads(initial[0])["preparing"]
        _require(type(operation) is str and re.fullmatch(_OPERATION, operation))
        if saved is None:
            saved = _desktop_backup(store, operation)
        with writers(control, store):
            _require(tuple(_record(db) or ()) == tuple(initial))
            active = project_schema._installed(store._connection)
            _require(active or expected is None)
            verified = verified_backup(saved)
            if initial[0] != _receipt(control, store, saved, operation, active, verified):
                # A waiting writer can commit after preparation. Keep both
                # locks and require the exact same proof for the original rows.
                with checked_appends(control, store, saved) as appends:
                    _require(initial[0] == _receipt(control, store, saved, operation, active, verified,
                                                   appends=appends))
            if active:
                final = json.loads(initial[0])["cutover"]
                db.execute("UPDATE main.app_settings SET value=? WHERE key=?", (final, flag_cutover.KEY))
                _require(flag_cutover.read(db, required=True).encode() == final)
            else:
                # No memory installation took place. Remove only this verified
                # preparation. A later installation needs fresh desktop consent.
                removed = db.execute("DELETE FROM main.app_settings WHERE key=?", (flag_cutover.KEY,))
                _require(removed.rowcount == 1)
                db.execute("DROP TRIGGER main.remember_flag_erase")
                _require(flag_cutover.read(db) is None)
    except (OSError, RuntimeError, sqlite3.Error, ValueError, TypeError, LookupError, StopIteration,
            OverflowError, MemoryError, AttributeError):
        # In particular, a bad pair is never the nonfatal 'pending move' case.
        raise ProjectSchemaError(_ERROR) from None
