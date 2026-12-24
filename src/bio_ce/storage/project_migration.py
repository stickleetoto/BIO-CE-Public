# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Explicit desktop migration of an existing local pair. Never called on ordinary open.

The desktop owns the protected backup directory and must establish that this is a
known pre-migration pair. Absence of all project objects cannot prove that history.
"""

from pathlib import Path
import shutil
import sqlite3
from threading import RLock

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.storage import activation_recovery, backup as snapshots
from bio_ce.storage import project_schema, sidecars
from bio_ce.storage.project_schema import ProjectSchemaError
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


def _connect_existing(path: Path) -> sqlite3.Connection:
    # No CREATE, journal conversion, default permissions or implicit schema upgrade.
    db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=5, isolation_level=None)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA secure_delete=ON")
        if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
            raise ProjectSchemaError("Migration requires an existing live WAL store.")
        if not db.execute("PRAGMA application_id").fetchone()[0]:
            raise ProjectSchemaError("The live store has no verified file identity.")
        return db
    except BaseException:
        db.close()
        raise


class _ExistingControl(ControlStore):
    """Use held_write and the standard session lifecycle without seeding control rows."""

    def _open_writable(self) -> None:
        self._connection = _connect_existing(self.path)
        self._session.opened(self._connection)


class _ExistingMemories(SQLiteMemoryStore):
    """Use the ordinary transaction and close paths without CREATE IF NOT EXISTS."""

    def __init__(self, path: Path) -> None:
        self.path = str(path)
        self.read_only = False
        self._lock = RLock()
        self._together = 0
        self._closed = False
        self._session = sidecars.check(path, writable=True)
        try:
            self._connection = _connect_existing(path)
            self._session.opened(self._connection)
        except BaseException:
            if hasattr(self, "_connection"):
                self._connection.close()
            self._session.end()
            raise


def _require_original(control: ControlStore, store: SQLiteMemoryStore) -> None:
    db = control._connection
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    required = {"connections", "spaces", "connection_spaces", "connection_settings", "memory_flags", "app_settings"}
    if db.execute("PRAGMA user_version").fetchone()[0] != 2 or not required <= tables or "backup_info" in tables:
        raise ProjectSchemaError("Unsupported live control store.")
    # A prior transition with a missing memory schema is not an original pair.
    if db.execute("SELECT 1 FROM app_settings WHERE key='flags.cutover.v1'").fetchone():
        raise ProjectSchemaError("This control store already has a flag transition.")
    if project_schema._installed(store._connection):
        raise ProjectSchemaError("Migration is only for an original memory store.")


def _check_capacity(control, store, destination: Path) -> None:
    # Count logical pages, including those still in WAL. SQLite remains authoritative
    # for allocation failures, concurrent disk use and sidecar/temporary file costs.
    parent = next(path for path in destination.parents if path.exists())

    def size(db):
        return db.execute("PRAGMA page_size").fetchone()[0] * db.execute("PRAGMA page_count").fetchone()[0]

    if shutil.disk_usage(parent).free < size(store._connection) + size(control._connection):
        raise ProjectSchemaError("Insufficient space for the migration backup.")


def _identity(path: Path) -> tuple[int, int]:
    stat = path.stat()
    if not stat.st_ino:
        raise ProjectSchemaError("Cannot identify the live database.")
    return stat.st_dev, stat.st_ino


def migrate_projects(database: str | Path, backup: str | Path) -> Path:
    """Return the verified original backup. Never repeat a failed migration automatically."""
    try:
        source = Path(database).expanduser().resolve(strict=True)
        authority = control_database_for(source)
        destination = Path(backup).expanduser().resolve()
        pair = snapshots.pair_path(destination)
        if not source.is_file() or not authority.is_file() or source.samefile(authority):
            raise ProjectSchemaError("An existing live database pair is required.")
        if destination.exists() or pair.exists() or destination.is_symlink() or pair.is_symlink():
            raise ProjectSchemaError("A new backup pair is required.")
        live = (source, authority)
        identity = tuple(map(_identity, live))
        # Preflight before any writable connection. Recheck under both locks.
        with ControlStore(authority, read_only=True) as control, SQLiteMemoryStore(source, read_only=True) as store:
            _require_original(control, store)
            _check_capacity(control, store, destination)
        with _ExistingControl(authority) as control, _ExistingMemories(source) as store:
            with activation_recovery.writers(control, store):
                _require_original(control, store)
                if tuple(map(_identity, live)) != identity:
                    raise ProjectSchemaError("Live database changed before migration.")
                # Snapshot helpers open their own readers. Neither writer has staged changes.
                saved = snapshots.create_backup(source, destination, control=authority)
                if saved != destination:
                    raise ProjectSchemaError("Unexpected migration backup path.")
                verified = activation_recovery.verified_backup(saved)
                if tuple(map(_identity, live)) != identity:
                    raise ProjectSchemaError("Live database changed during backup.")
                # Both writers are still held. No setting is written before the original pair verifies.
                page_size = store._connection.execute("PRAGMA page_size").fetchone()[0]
                if shutil.disk_usage(source.parent).free < page_size * (len(project_schema._DDL) + 1):
                    raise ProjectSchemaError("Insufficient space for project installation.")
                control.install_flag_cutover()
                control.require_flag_cutover()
                evidence = activation_recovery.prepare(control, store, saved, verified)
                project_schema.ensure_schema(store, initialize=True)
                project_schema.ensure_schema(store)
                if tuple(map(_identity, live)) != identity:
                    raise ProjectSchemaError("Live database changed during migration.")
        # Never interpret a failed commit as a completed activation. Reopen both
        # files and acknowledge only the exact operation just approved.
        with _ExistingControl(authority) as control, _ExistingMemories(source) as store:
            activation_recovery.finish(control, store, expected=evidence, saved=saved)
        with ControlStore(authority, read_only=True) as control, SQLiteMemoryStore(source, read_only=True) as store:
            if tuple(map(_identity, live)) != identity:
                raise ProjectSchemaError("Live database changed after migration.")
            control.require_flag_cutover()
            project_schema.ensure_schema(store)
        return saved
    except ProjectSchemaError:
        raise
    except (OSError, RuntimeError, sqlite3.Error, ValueError):
        # A final commit or close failure may occur after installation. Keep the
        # verified backup, disclose no underlying details and never retry here.
        raise ProjectSchemaError("Migration could not be confirmed. Inspect the database pair before retrying.") from None
