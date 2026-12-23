# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Explicit installation and refusal boundaries on isolated synthetic pairs only."""

from contextlib import closing
import sqlite3

import pytest

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.desktop import DesktopMemoryService
from bio_ce.storage import backup, project_schema
from bio_ce.storage.project_migration import migrate_projects
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from .test_handoff_restore import live, refused  # noqa: F401
from .test_project_migration import files, snapshot, unchanged, verify_backup  # noqa: F401


def _marker(db):
    return db.execute("SELECT value FROM app_settings WHERE key='flags.cutover.v1'").fetchone()


def test_verified_original_precedes_one_cutover_and_receipt_install(files):
    migrate_projects(files.path, files.target)
    verify_backup(files)
    with snapshot(files.pair) as original:
        assert _marker(original) is None
    with ControlStore(files.control, read_only=True) as control, SQLiteMemoryStore(files.path, read_only=True) as store:
        assert _marker(control._connection) is not None
        control.require_flag_cutover()
        db = store._connection
        assert db.execute("SELECT COUNT(*) FROM move_receipt").fetchone()[0] == 0
        assert [(r[2], r[3], r[4], r[6]) for r in db.execute("PRAGMA foreign_key_list(move_receipt)")] == [
            ("memories", "memory_id", "memory_id", "CASCADE")]


def test_failed_cutover_rolls_back_both_sides_and_keeps_verified_original(files, monkeypatch):
    called = []

    def fail(control):
        verify_backup(files)
        assert control._held and control._connection.in_transaction
        control._connection.execute("INSERT INTO app_settings(key,value,updated_at) VALUES('flags.cutover.v1','interrupted','test')")
        called.append(True)
        raise sqlite3.OperationalError("synthetic interruption")

    monkeypatch.setattr(ControlStore, "install_flag_cutover", fail, raising=False)
    with pytest.raises(project_schema.ProjectSchemaError):
        migrate_projects(files.path, files.target)
    assert called == [True]
    unchanged(files)
    with ControlStore(files.control, read_only=True) as control:
        assert _marker(control._connection) is None
    verify_backup(files)


def test_development_schema_without_receipts_is_never_repaired(files):
    with SQLiteMemoryStore(files.path) as store:
        with store.together():
            for sql in project_schema._DDL:
                if sql.split()[2] != "move_receipt":
                    store._connection.execute(sql)
        for initialize in (False, True):
            with pytest.raises(project_schema.ProjectSchemaError):
                project_schema.ensure_schema(store, initialize=initialize)
        assert not store._connection.execute("SELECT 1 FROM sqlite_master WHERE name='move_receipt'").fetchone()
    with pytest.raises(project_schema.ProjectSchemaError):
        migrate_projects(files.path, files.target)
    assert not files.target.exists()


def _install(p):
    migrate_projects(p.path, p.path.parent / "original.sqlite3")


def _pending(db, p):
    # Simulate an interrupted handoff. On an old candidate there is no table at all.
    # Do not depend on the recovery worker or on accepting a particular receipt digest.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='move_receipt'").fetchone():
        db.execute("CREATE TABLE move_receipt(move_id TEXT)")
        db.execute("INSERT INTO move_receipt VALUES('pending')")
        return
    db.execute("INSERT INTO move_receipt(move_id,batch_id,memory_id,revision_id,from_project,from_namespace,"
               "to_project,to_namespace,connection_id,moved_at,undoes,pair_digest) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
               ("move_0123456789abcdef", "batch_0123456789abcdef", p.a.memory_id, p.a.revision_id,
                "synthetic-source", "default", p.app.scope.project, p.app.scope.namespace,
                p.cid, "2026-12-23T00:00:00Z", None, "a" * 64))


@pytest.mark.parametrize("where", ["publish", "live", "selected"])
def test_unresolved_receipt_blocks_backup_and_restore_even_with_matching_digest(live, where):
    p = live
    _install(p)
    if where != "publish":
        p.app.create_backup(p.backup)
    if where == "selected":
        with closing(sqlite3.connect(p.backup, isolation_level=None)) as db:
            _pending(db, p)
        with closing(sqlite3.connect(backup.pair_path(p.backup), isolation_level=None)) as paired:
            paired.execute("UPDATE backup_info SET memory_sha256=?", (backup.file_sha256(p.backup),))
        assert backup.check_pair(p.backup)[0] == backup.PAIR_MATCHED
    else:
        with p.app._store.together():
            _pending(p.app._store._connection, p)
    if where == "publish":
        with pytest.raises(backup.BackupError):
            p.app.create_backup(p.backup)
        assert not p.backup.exists() and not backup.pair_path(p.backup).exists()
    else:
        refused(p, p.backup)
    if where != "selected":
        assert p.app._store._connection.execute("SELECT COUNT(*) FROM move_receipt").fetchone()[0] == 1


@pytest.mark.parametrize("where", ["empty", "erased"])
def test_matched_pair_does_not_authorize_empty_target_or_permanently_erased_memory(live, where, tmp_path):
    p = live
    _install(p)
    p.app.create_backup(p.backup)
    assert backup.check_pair(p.backup)[0] == backup.PAIR_MATCHED
    if where == "erased":
        p.app._store.erase(p.app.scope, [p.a.memory_id])
        assert p.app._store.location(p.a.memory_id) is None
        refused(p, p.backup)
        return
    path = tmp_path / "empty" / "memories.sqlite3"
    with closing(DesktopMemoryService(path)) as app, ControlStore(control_database_for(path)) as control:
        migrate_projects(path, tmp_path / "empty-before.sqlite3")
        inode = path.stat().st_ino
        with pytest.raises(backup.BackupError):
            app.restore_backup(p.backup, control=control)
        assert path.stat().st_ino == inode and app.count() == 0


def test_migration_refuses_insufficient_space_before_copy_or_cutover(files, monkeypatch):
    import shutil

    usage = shutil.disk_usage(files.path.parent)
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: usage._replace(free=0))
    with pytest.raises(project_schema.ProjectSchemaError):
        migrate_projects(files.path, files.target)
    unchanged(files)
    assert not files.target.exists() and not files.pair.exists()


@pytest.mark.parametrize("side", ["live", "selected"])
def test_an_installed_pair_cannot_silently_recreate_a_missing_marker(live, side):
    p = live
    _install(p)
    p.app.create_backup(p.backup)
    if side == "live":
        with p.control.held_write():
            p.control._connection.execute("DELETE FROM app_settings WHERE key='flags.cutover.v1'")
        with pytest.raises(backup.BackupError):
            p.app.create_backup(p.backup.with_name("new.sqlite3"))
    else:
        with closing(sqlite3.connect(backup.pair_path(p.backup), isolation_level=None)) as db:
            db.execute("DELETE FROM app_settings WHERE key='flags.cutover.v1'")
        assert backup.check_pair(p.backup)[0] == backup.PAIR_MATCHED
    refused(p, p.backup)
    assert (_marker(p.control._connection) is None) == (side == "live")
