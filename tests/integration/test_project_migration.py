# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Explicit project migration against isolated, synthetic file pairs only."""

from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from bio_ce.control_store import ControlStore, MODE_AUTO_MEMORY, control_database_for
from bio_ce.storage import backup
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

from .test_project_schema import ADDITIONS, add, edit, originals, rows, schema


@pytest.fixture
def files(tmp_path):
    path = tmp_path / "live" / "memories.sqlite3"
    control_path = control_database_for(path)
    target = tmp_path / "protected" / "before.sqlite3"
    target.parent.mkdir(mode=0o700)
    with SQLiteMemoryStore(path) as store:
        edit(store, add(store, "Before"))
        before = originals(store._connection)
        catalog = schema(store._connection)
    with ControlStore(control_path) as control:
        grant, _ = control.create_grant("codex", mode=MODE_AUTO_MEMORY)
        control.set_connection_settings(grant.connection_id, all_projects=False)
        control.create_space("Private work")
        authority = permissions(control._connection)
    return SimpleNamespace(path=path, control=control_path, target=target, pair=backup.pair_path(target),
                           before=before, catalog=catalog, authority=authority)


def permissions(db):
    return (rows(db, "PRAGMA user_version"), rows(db, "SELECT * FROM connections ORDER BY connection_id"),
            rows(db, "SELECT * FROM connection_settings ORDER BY connection_id"),
            rows(db, "SELECT * FROM connection_spaces ORDER BY connection_id,space_id"),
            rows(db, "SELECT * FROM spaces ORDER BY space_id"))


@contextmanager
def snapshot(path):
    assert path.is_file()
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        assert rows(db, "PRAGMA quick_check") == [("ok",)]
        yield db


def unchanged(files):
    with SQLiteMemoryStore(files.path, read_only=True) as store:
        assert originals(store._connection) == files.before
        assert schema(store._connection) == files.catalog
    with ControlStore(files.control, read_only=True) as control:
        assert permissions(control._connection) == files.authority


def verify_backup(files):
    assert backup.check_pair(files.target) == (backup.PAIR_MATCHED, files.pair)
    backup.validate_database(files.target, standalone=True)
    with snapshot(files.target) as db:
        assert originals(db) == files.before
        assert schema(db) == files.catalog
    with snapshot(files.pair) as db:
        assert permissions(db) == files.authority


def test_explicit_migration_freezes_both_files_before_snapshot_and_checks_pair_before_ddl(files, monkeypatch):
    from bio_ce.storage import project_migration, project_schema

    events = []
    create, check, ensure = backup.create_backup, backup.check_pair, project_schema.ensure_schema
    held, together = ControlStore.held_write, SQLiteMemoryStore.together

    @contextmanager
    def hold_control(control):
        with held(control):
            events.append("control")
            yield
        # Both commits of control evidence occur under the memory writer.
        locked(files.path)
        events.append("control released")

    @contextmanager
    def hold_memories(store):
        with together(store):
            events.append("memories")
            yield
        events.append("memories released")

    def locked(path):
        with closing(sqlite3.connect(path, timeout=0, isolation_level=None)) as peer:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                peer.execute("BEGIN IMMEDIATE")

    def create_pair(source, destination, **options):
        assert Path(source) == files.path and Path(options["control"]) == files.control
        assert Path(destination) == files.target
        locked(files.control)
        locked(files.path)
        events.append("backup")
        return create(source, destination, **options)

    def check_pair(path):
        locked(files.control)
        locked(files.path)
        result = check(path)
        assert result == (backup.PAIR_MATCHED, files.pair)
        events.append("matched")
        return result

    def initialize(store, *, initialize=False):
        if initialize:
            assert "matched" in events
            assert store._connection.in_transaction
            locked(files.control)
            locked(files.path)
            events.append("install")
        return ensure(store, initialize=initialize)

    with monkeypatch.context() as patch:
        patch.setattr(ControlStore, "held_write", hold_control)
        patch.setattr(SQLiteMemoryStore, "together", hold_memories)
        patch.setattr(backup, "create_backup", create_pair)
        patch.setattr(backup, "check_pair", check_pair)
        patch.setattr(project_schema, "ensure_schema", initialize)
        assert project_migration.migrate_projects(files.path, files.target) == files.target
    assert events == [
        "control", "memories", "backup", "matched", "install", "control released", "memories released",
        "control", "memories", "matched", "control released", "memories released",
    ]
    verify_backup(files)
    with SQLiteMemoryStore(files.path, read_only=True) as store:
        assert originals(store._connection) == files.before
        assert schema(store._connection).keys() - files.catalog.keys() == ADDITIONS
        project_schema.ensure_schema(store)
    with ControlStore(files.control, read_only=True) as control:
        assert permissions(control._connection) == files.authority


@pytest.mark.parametrize("failure", ["backup", "missing", "mismatch", "after_ddl"])
def test_snapshot_or_verification_failure_prevents_install_and_late_failure_rolls_back(files, monkeypatch, failure):
    from bio_ce.storage import project_migration, project_schema

    events = []
    ensure = project_schema.ensure_schema

    def fail_backup(*args, **kwargs):
        events.append("backup")
        raise backup.BackupError("synthetic backup interruption")

    def reject_pair(path):
        events.append(failure)
        return (backup.PAIR_MISSING if failure == "missing" else backup.PAIR_MISMATCH), None

    def interrupted(store, *, initialize=False):
        result = ensure(store, initialize=initialize)
        if initialize:
            events.append("after_ddl")
            assert ADDITIONS <= schema(store._connection).keys()
            raise project_schema.ProjectSchemaError("synthetic interruption")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(project_schema, "ensure_schema", interrupted)
        if failure == "backup":
            patch.setattr(backup, "create_backup", fail_backup)
        elif failure != "after_ddl":
            patch.setattr(backup, "check_pair", reject_pair)
        with pytest.raises(project_schema.ProjectSchemaError):
            project_migration.migrate_projects(files.path, files.target)
    assert events == [failure]
    unchanged(files)
    if failure == "after_ddl":
        verify_backup(files)


@pytest.mark.parametrize("source", ["path", "control"])
def test_absent_live_file_is_never_recreated(files, source):
    from bio_ce.storage.project_migration import migrate_projects
    from bio_ce.storage.project_schema import ProjectSchemaError

    missing = getattr(files, source)
    missing.rename(missing.with_suffix(".saved"))
    with pytest.raises(ProjectSchemaError):
        migrate_projects(files.path, files.target)
    assert not missing.exists() and not files.target.exists() and not files.pair.exists()


@pytest.mark.parametrize("source,version", [("control", 1), ("path", 0)])
def test_no_automatic_upgrade_of_unrecognized_sources(files, source, version):
    from bio_ce.storage.project_migration import migrate_projects
    from bio_ce.storage.project_schema import ProjectSchemaError

    path = getattr(files, source)
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.execute(f"PRAGMA user_version={version}")
        before = schema(db)
    with pytest.raises(ProjectSchemaError):
        migrate_projects(files.path, files.target)
    with snapshot(path) as db:
        assert rows(db, "PRAGMA user_version") == [(version,)]
        assert schema(db) == before
    assert not files.target.exists() and not files.pair.exists()


@pytest.mark.parametrize("occupied", ["target", "pair"])
def test_backup_never_overwrites_either_half(files, occupied):
    from bio_ce.storage.project_migration import migrate_projects
    from bio_ce.storage.project_schema import ProjectSchemaError

    destination = getattr(files, occupied)
    destination.write_bytes(b"prior backup")
    with pytest.raises(ProjectSchemaError):
        migrate_projects(files.path, files.target)
    assert destination.read_bytes() == b"prior backup"
    assert not (files.pair if occupied == "target" else files.target).exists()
    unchanged(files)


@pytest.mark.parametrize("damage", ["partial", "installed", "lost_index"])
def test_reentry_never_repairs_or_replaces_existing_objects(files, damage):
    from bio_ce.storage.project_migration import migrate_projects
    from bio_ce.storage.project_schema import ProjectSchemaError

    if damage == "partial":
        with SQLiteMemoryStore(files.path) as store:
            store._connection.execute("CREATE TABLE state_head(space TEXT)")
    else:
        migrate_projects(files.path, files.target)
        if damage == "lost_index":
            with SQLiteMemoryStore(files.path) as store:
                store._connection.execute("DROP INDEX state_part_by_memory")
    with SQLiteMemoryStore(files.path, read_only=True) as reader:
        before = schema(reader._connection)
    second = files.target.with_name("again.sqlite3")
    with pytest.raises(ProjectSchemaError):
        migrate_projects(files.path, second)
    assert not second.exists() and not backup.pair_path(second).exists()
    with SQLiteMemoryStore(files.path, read_only=True) as reader:
        assert schema(reader._connection) == before and originals(reader._connection) == files.before
    if damage != "partial":
        verify_backup(files)
