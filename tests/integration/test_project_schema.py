# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Synthetic migration and unmodified memory-store paths. No installed release is launched."""

import sqlite3

import pytest

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

SCOPE = MemoryScope("project:alpha", "default")
OTHER = MemoryScope("project:beta", "default")
USER = SourceProvenance("user-entered", "synthetic")
TABLES = {"state_head", "state_revision", "state_part", "replacement_event", "replacement_current", "move_receipt"}
TRIGGERS = {"state_changed", "state_erased", "replacement_changed", "replacement_erased"}
INDEXES = {"state_part_by_memory", "replacement_current_by_dst", "replacement_event_by_src",
           "replacement_event_by_dst", "replacement_event_by_prior"}
ADDITIONS = {("table", n) for n in TABLES} | {("trigger", n) for n in TRIGGERS} | {("index", n) for n in INDEXES}


def rows(db, sql, args=()):
    return [tuple(row) for row in db.execute(sql, args)]


def schema(db):
    return {(kind, name): sql for kind, name, sql in db.execute("SELECT type, name, sql FROM sqlite_master")}


def originals(db):
    return (rows(db, "PRAGMA user_version"), rows(db, "SELECT * FROM memories ORDER BY memory_id"),
            rows(db, "SELECT * FROM revisions ORDER BY memory_id, revision_number"),
            rows(db, "SELECT rowid,* FROM memory_fts ORDER BY rowid"))


def add(store, name):
    return store.add(SCOPE, title=name, content="Synthetic note " + name, source=USER)


def edit(store, note):
    return store.revise(SCOPE, note.memory_id, expected_revision_id=note.revision_id, title="Revised",
                        content="Synthetic revision", source=USER)


def test_only_explicit_initialization_adds_the_approved_objects_and_preserves_originals(tmp_path):
    from bio_ce.storage.project_schema import ProjectSchemaError, ensure_schema

    path = tmp_path / "memories.sqlite3"
    with ControlStore(control_database_for(path)) as control, SQLiteMemoryStore(path) as store:
        db = store._connection
        edit(store, add(store, "First"))
        add(store, "Second")
        before, catalog = originals(db), schema(db)
        control_before = schema(control._connection)
        assert before[0] == [(1,)]
        with pytest.raises(ProjectSchemaError):
            ensure_schema(store)
        assert schema(db) == catalog
        assert ensure_schema(store, initialize=True) is None
        installed = schema(db)
        assert installed.keys() - catalog.keys() == ADDITIONS
        assert all(installed[key] == value for key, value in catalog.items())
        assert originals(db) == before
        assert schema(control._connection) == control_before
        assert rows(control._connection, "PRAGMA user_version") == [(2,)]
        assert rows(db, "PRAGMA integrity_check") == [("ok",)]
        assert rows(db, "PRAGMA foreign_key_check") == []
        for table in TABLES:
            assert rows(db, f"SELECT count(*) FROM {table}") == [(0,)]
        generation = rows(db, "PRAGMA schema_version")
        for initialize in (False, True):
            assert ensure_schema(store, initialize=initialize) is None
            assert rows(db, "PRAGMA schema_version") == generation
            assert schema(db) == installed and originals(db) == before


def test_read_only_requires_a_complete_schema_and_never_creates_it(tmp_path):
    from bio_ce.storage.project_schema import ProjectSchemaError, ensure_schema

    path = tmp_path / "memories.sqlite3"
    SQLiteMemoryStore(path).close()
    with SQLiteMemoryStore(path, read_only=True) as reader:
        for initialize in (False, True):
            with pytest.raises(ProjectSchemaError):
                ensure_schema(reader, initialize=initialize)
        assert not ADDITIONS.intersection(schema(reader._connection))
    with SQLiteMemoryStore(path) as store:
        ensure_schema(store, initialize=True)
    with SQLiteMemoryStore(path, read_only=True) as reader:
        assert ensure_schema(reader) is None
        assert ensure_schema(reader, initialize=True) is None


@pytest.mark.parametrize("version", [0, 99])
@pytest.mark.parametrize("installed", [False, True])
def test_no_version_repair_even_if_the_file_changed_after_open(tmp_path, version, installed):
    from bio_ce.storage.project_schema import ProjectSchemaError, ensure_schema

    with SQLiteMemoryStore(tmp_path / "memories.sqlite3") as store:
        if installed:
            ensure_schema(store, initialize=True)
        db = store._connection
        db.execute(f"PRAGMA user_version={version}")
        before = schema(db)
        for initialize in (False, True):
            with pytest.raises(ProjectSchemaError):
                ensure_schema(store, initialize=initialize)
        assert schema(db) == before and rows(db, "PRAGMA user_version") == [(version,)]


@pytest.mark.parametrize("collision", [
    "CREATE VIEW STATE_HEAD AS SELECT memory_id FROM memories",
    "CREATE TABLE state_head(space TEXT PRIMARY KEY, rev TEXT NOT NULL) WITHOUT ROWID",
    "CREATE TABLE replacement_changed(x TEXT)",
    "CREATE INDEX state_part_by_memory ON memories(project)",
    "CREATE TRIGGER state_erased AFTER DELETE ON memories BEGIN SELECT 1; END",
])
def test_partial_or_colliding_objects_are_not_completed_or_overwritten(tmp_path, collision):
    from bio_ce.storage.project_schema import ProjectSchemaError, ensure_schema

    with SQLiteMemoryStore(tmp_path / "memories.sqlite3") as store:
        db = store._connection
        db.execute(collision)
        before = schema(db)
        for initialize in (False, True):
            with pytest.raises(ProjectSchemaError):
                ensure_schema(store, initialize=initialize)
            assert schema(db) == before and not db.in_transaction


@pytest.mark.parametrize("damage", [
    ("DROP INDEX replacement_event_by_src",),
    ("DROP TRIGGER replacement_changed",),
    ("DROP TABLE state_head",),
    ("DROP TABLE state_head", "CREATE TABLE state_head(space TEXT PRIMARY KEY, rev TEXT) WITHOUT ROWID"),
    ("DROP INDEX replacement_event_by_dst", "CREATE INDEX replacement_event_by_dst ON replacement_event(dst)"),
    ("DROP TRIGGER replacement_erased",
     "CREATE TRIGGER replacement_erased AFTER DELETE ON memories BEGIN SELECT 1; END"),
    ("ALTER TABLE replacement_event ADD COLUMN unexpected TEXT",),
])
def test_matching_names_alone_do_not_validate_structure(tmp_path, damage):
    from bio_ce.storage.project_schema import ProjectSchemaError, ensure_schema

    with SQLiteMemoryStore(tmp_path / "memories.sqlite3") as store:
        ensure_schema(store, initialize=True)
        db = store._connection
        for statement in damage:
            db.execute(statement)
        before = schema(db)
        for initialize in (False, True):
            with pytest.raises(ProjectSchemaError):
                ensure_schema(store, initialize=initialize)
            assert schema(db) == before and not db.in_transaction


def test_injected_denial_mid_migration_rolls_back_all_objects_and_allows_clean_retry(tmp_path):
    from bio_ce.storage.project_schema import ProjectSchemaError, ensure_schema

    path = tmp_path / "memories.sqlite3"
    with SQLiteMemoryStore(path) as store:
        edit(store, add(store, "Before"))
        db = store._connection
        catalog, before = schema(db), originals(db)
        attempted = []

        def interrupt(action, name, arg, database, source):
            if action == sqlite3.SQLITE_CREATE_TABLE and name in TABLES:
                attempted.append(name)
                if len(attempted) == 3:
                    return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        db.set_authorizer(interrupt)
        try:
            with pytest.raises(ProjectSchemaError):
                ensure_schema(store, initialize=True)
        finally:
            db.set_authorizer(None)
        assert len(attempted) == 3 and not db.in_transaction
        assert schema(db) == catalog and originals(db) == before
    with SQLiteMemoryStore(path) as reopened:
        assert schema(reopened._connection) == catalog
        ensure_schema(reopened, initialize=True)
        assert originals(reopened._connection) == before


def seed(store):
    from bio_ce.storage.project_schema import ensure_schema

    a, b, d = [add(store, name) for name in ("A", "B", "D")]
    ensure_schema(store, initialize=True)
    db = store._connection
    with store.together():
        db.execute("INSERT INTO state_head VALUES ('alpha','s2')")
        for rev, parent in (("s1", None), ("s2", "s1")):
            db.execute("INSERT INTO state_revision VALUES (?, 'alpha', ?, 'approve', NULL, 'author', "
                       "'editor', 'owner', '2026-12-01T00:00:00Z', 0)", (rev, parent))
            for pos, note in enumerate((a, b, d)):
                db.execute("INSERT INTO state_part VALUES (?, 'items', ?, ?, ?, ?, 0)",
                           (rev, pos, b"synthetic fragment", note.memory_id, note.revision_id))
        db.execute("INSERT INTO replacement_event VALUES (1,'op','pair','alpha',?,?,?,?,NULL,'link',"
                   "'2026-12-01T00:00:00Z','2026-12-01T00:00:00Z','author','owner')",
                   (a.memory_id, a.revision_id, b.memory_id, b.revision_id))
        db.execute("INSERT INTO replacement_current VALUES (?,1,?,1)", (a.memory_id, b.memory_id))
    return a, b, d


@pytest.mark.parametrize("which", [0, 1])
@pytest.mark.parametrize("operation", ["edit", "round_trip"])
def test_unmodified_store_paths_invalidate_both_endpoints_without_losing_history(tmp_path, which, operation):
    from bio_ce.storage.project_schema import ensure_schema

    path = tmp_path / "memories.sqlite3"
    with SQLiteMemoryStore(path) as store:
        notes = seed(store)
        note = notes[which]
        before = originals(store._connection)
    with SQLiteMemoryStore(path) as legacy:
        if operation == "edit":
            changed = edit(legacy, note)
            assert changed.previous_revision_id == note.revision_id
        else:
            assert legacy.move(SCOPE, OTHER, [note.memory_id]) == 1
            assert legacy.move(OTHER, SCOPE, [note.memory_id]) == 1
    with SQLiteMemoryStore(path, read_only=True) as reader:
        ensure_schema(reader)
        db = reader._connection
        assert rows(db, "SELECT src,event_seq,dst,usable FROM replacement_current") == [
            (notes[0].memory_id, 1, notes[1].memory_id, 0)]
        assert rows(db, "SELECT rev,memory FROM state_part WHERE invalid=1 ORDER BY rev") == [
            ("s1", note.memory_id), ("s2", note.memory_id)]
        assert rows(db, "SELECT count(*) FROM state_part WHERE invalid=0") == [(4,)]
        after = originals(db)
        assert after[0] == [(1,)] and set(before[2]) <= set(after[2])
        assert len(after[2]) == len(before[2]) + int(operation == "edit")
        if operation == "round_trip":
            assert before[3] == after[3]


@pytest.mark.parametrize("which", [0, 1])
def test_unmodified_erase_removes_all_dependent_fragments_and_incident_events(tmp_path, which):
    from bio_ce.storage.project_schema import ensure_schema

    path = tmp_path / "memories.sqlite3"
    with SQLiteMemoryStore(path) as store:
        a, b, d = seed(store)
        erased = (a, b)[which]
        keep = (b, a)[which]
    with SQLiteMemoryStore(path) as legacy:
        legacy.erase(SCOPE, [erased.memory_id])
    with SQLiteMemoryStore(path, read_only=True) as reader:
        ensure_schema(reader)
        db = reader._connection
        assert rows(db, "SELECT src,event_seq,dst,usable FROM replacement_current") == (
            [(a.memory_id, None, None, 0)] if which == 1 else [])
        assert rows(db, "SELECT * FROM replacement_event") == []
        assert rows(db, "SELECT rev,impaired FROM state_revision ORDER BY rev") == [("s1", 1), ("s2", 1)]
        assert rows(db, "SELECT memory,count(*) FROM state_part GROUP BY memory ORDER BY memory") == sorted([
            (keep.memory_id, 2), (d.memory_id, 2)])
        for table in ("memories", "revisions", "memory_fts"):
            assert not rows(db, f"SELECT 1 FROM {table} WHERE memory_id=?", (erased.memory_id,))
        assert rows(db, "PRAGMA integrity_check") == [("ok",)]
        assert rows(db, "PRAGMA user_version") == [(1,)]
