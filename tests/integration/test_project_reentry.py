# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A destination-only withdrawal must survive a restore and erasure of its last predecessor."""

import sqlite3

import pytest

from bio_ce.storage.sqlite_store import SQLiteMemoryStore

from .test_project_schema import SCOPE, USER, edit, originals, rows, seed


def withdraw(store, note):
    return store.retract(SCOPE, note.memory_id, expected_revision_id=note.revision_id, source=USER)


def restore(store, note, withdrawn):
    return store.restore_retracted(SCOPE, note.memory_id, expected_revision_id=withdrawn.revision_id,
                                   target_revision_id=note.revision_id, source=USER)


def outgoing(store, note):
    return rows(store._connection, "SELECT event_seq,dst,usable FROM replacement_current WHERE src=?",
                (note.memory_id,))


@pytest.mark.parametrize("erase_at", ["before", "during", "after", "never"])
def test_only_a_destination_at_withdrawal_keeps_its_own_stop_after_restore(tmp_path, erase_at):
    from bio_ce.storage.project_schema import ensure_schema

    path = tmp_path / "memories.sqlite3"
    with SQLiteMemoryStore(path) as store:
        a, b, independent = seed(store)
    with SQLiteMemoryStore(path) as legacy:
        if erase_at == "before":
            legacy.erase(SCOPE, [a.memory_id])
        withdrawn = withdraw(legacy, b)
        expected = [] if erase_at == "before" else [(None, None, 0)]
        assert outgoing(legacy, b) == expected
        if erase_at == "during":
            legacy.erase(SCOPE, [a.memory_id])
        restored = restore(legacy, b, withdrawn)
        assert restored.previous_revision_id == withdrawn.revision_id
        if erase_at == "after":
            legacy.erase(SCOPE, [a.memory_id])
        restore(legacy, independent, withdraw(legacy, independent))
    with SQLiteMemoryStore(path, read_only=True) as reader:
        ensure_schema(reader)
        assert outgoing(reader, independent) == []
        assert outgoing(reader, b) == expected
        assert outgoing(reader, a) == ([(1, b.memory_id, 0)] if erase_at == "never" else [])
        assert rows(reader._connection, "SELECT count(*) FROM replacement_event") == [
            (int(erase_at == "never"),)]
        assert rows(reader._connection, "PRAGMA integrity_check") == [("ok",)]


def test_an_ordinary_target_edit_does_not_retire_it_but_later_withdrawal_does(tmp_path):
    with SQLiteMemoryStore(tmp_path / "memories.sqlite3") as store:
        a, b, _ = seed(store)
        updated = edit(store, b)
        assert outgoing(store, b) == []
        assert outgoing(store, a) == [(1, b.memory_id, 0)]
        restored = restore(store, updated, withdraw(store, updated))
        edit(store, restored)
        assert outgoing(store, b) == [(None, None, 0)]
        assert outgoing(store, a) == [(1, b.memory_id, 0)]


def test_erasing_the_restored_destination_leaves_only_the_predecessor_stop(tmp_path):
    with SQLiteMemoryStore(tmp_path / "memories.sqlite3") as store:
        a, b, _ = seed(store)
        restore(store, b, withdraw(store, b))
        assert outgoing(store, b) == [(None, None, 0)]
        store.erase(SCOPE, [b.memory_id])
        assert outgoing(store, b) == []
        assert outgoing(store, a) == [(None, None, 0)]
        assert rows(store._connection, "SELECT * FROM replacement_event") == []


def test_failed_destination_stop_rolls_back_the_whole_legacy_retraction(tmp_path):
    path = tmp_path / "memories.sqlite3"
    with SQLiteMemoryStore(path) as store:
        a, b, _ = seed(store)
        before = originals(store._connection)
    with SQLiteMemoryStore(path) as legacy:
        db = legacy._connection
        # A connection-local fault at the new row, after the legacy path staged its revision.
        db.execute("CREATE TEMP TRIGGER deny_stop BEFORE INSERT ON main.replacement_current "
                   "BEGIN SELECT RAISE(ABORT, 'synthetic stop failure'); END")
        with pytest.raises(sqlite3.IntegrityError, match="synthetic stop failure"):
            withdraw(legacy, b)
        assert not db.in_transaction
        assert originals(db) == before
    with SQLiteMemoryStore(path, read_only=True) as reader:
        assert originals(reader._connection) == before
        assert outgoing(reader, a) == [(1, b.memory_id, 1)]
        assert outgoing(reader, b) == []
        assert rows(reader._connection, "SELECT count(*) FROM state_part WHERE invalid=1") == [(0,)]
