# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Synthetic pairs. No process termination or host credentials on the command line."""

from contextlib import contextmanager
import sqlite3

import pytest

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import SourceProvenance
from bio_ce.space_moves import undo_move
from bio_ce.storage import move_commit
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from tests.integration.test_project_session import project  # noqa: F401


USER = SourceProvenance("user-entered", "synthetic")
SECRET = "Synthetic private memory marker"


def add(p, suffix=""):
    return p.store.add(p.space.curated, title="Private title" + suffix, content=SECRET + suffix, source=USER)


def pending(store):
    return [dict(row) for row in store._connection.execute("SELECT * FROM move_receipt ORDER BY moved_at,move_id")]


def move(p, row, target):
    assert p.store.move(p.space.curated, target.curated, [row.memory_id]) == 1
    return p.control.record_space_move(memory_id=row.memory_id, source=p.space.curated, target=target.curated,
                                       connection_id=p.cid)


@contextmanager
def split(p, monkeypatch):
    # A live process may fix a transient failure from RAM. Suppress just that path.
    rejected = []

    def refuse(op, name, *_):
        if op == sqlite3.SQLITE_TRANSACTION and name == "COMMIT":
            rejected.append(name)
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    with monkeypatch.context() as patch:
        patch.setattr(move_commit, "_repair", lambda *args: None)
        try:
            with pytest.raises(sqlite3.DatabaseError), move_commit.move_write(p.control, p.store):
                yield
                p.control._connection.set_authorizer(refuse)
        finally:
            p.control._connection.set_authorizer(None)
    assert rejected == ["COMMIT"] and not p.control._connection.in_transaction


def test_move_pair_reopens_and_replays_history_once_without_moving_again(project, monkeypatch):
    p = project
    target = p.control.create_space("Second")
    rows = [add(p, str(index)) for index in range(2)]
    with split(p, monkeypatch):
        events = [p.control.space_move(move(p, row, target)) for row in rows]
    receipts = pending(p.store)
    assert len(receipts) == 2 and len({r["batch_id"] for r in receipts}) == 1
    assert {r["revision_id"] for r in receipts} == {row.revision_id for row in rows}
    assert not any(value in repr(receipts) for value in (SECRET, "Private title", p.token, str(p.path)))
    assert all(not p.control.space_moves_of(row.memory_id) for row in rows)
    from bio_ce.storage.move_receipts import recover_moves

    with SQLiteMemoryStore(p.path) as store, ControlStore(control_database_for(p.path)) as control:
        assert recover_moves(control, store) == 2
        assert recover_moves(control, store) == 0 and not pending(store)
        for row, event in zip(rows, events):
            assert control.space_moves_of(row.memory_id) == (event,)
            assert store.read(target.curated, row.memory_id).revision_id == row.revision_id


def test_undo_chain_recovers_the_original_links_in_one_batch(project, monkeypatch):
    p = project
    row = add(p)
    b, c = p.control.create_space("Second"), p.control.create_space("Third")
    with move_commit.move_write(p.control, p.store):
        first = move(p, row, b)
    assert not pending(p.store)
    with move_commit.move_write(p.control, p.store):
        assert p.store.move(b.curated, c.curated, [row.memory_id]) == 1
        second = p.control.record_space_move(memory_id=row.memory_id, source=b.curated, target=c.curated,
                                             connection_id=p.cid)
    with split(p, monkeypatch):
        for key in (second, first):
            assert undo_move(p.store, p.control, key)["status"] == "undone"
        expected = p.control.space_moves_of(row.memory_id)
    from bio_ce.storage.move_receipts import recover_moves

    assert recover_moves(p.control, p.store) == 2
    assert p.control.space_moves_of(row.memory_id) == expected
    assert undo_move(p.store, p.control, first)["status"] == "already_undone"
    assert p.store.read(p.space.curated, row.memory_id) == row


@pytest.mark.parametrize("change", ["revised", "round-trip", "revoked", "wrong-pair", "collision", "tampered"])
def test_mismatched_batch_is_held_before_any_history_or_new_move(project, monkeypatch, change):
    p = project
    target = p.control.create_space("Second")
    first, last = add(p, "one"), add(p, "two")
    with split(p, monkeypatch):
        one = move(p, first, target)
        two = move(p, last, target)
    from bio_ce.storage.move_receipts import MoveRecoveryError, recover_moves

    if change == "revised":
        p.store.revise(target.curated, last.memory_id, expected_revision_id=last.revision_id,
                       title="Revised", content="New text", source=USER)
    elif change == "round-trip":
        assert p.store.move(target.curated, p.space.curated, [last.memory_id]) == 1
        assert p.store.move(p.space.curated, target.curated, [last.memory_id]) == 1
    elif change == "revoked":
        p.control.revoke(p.cid)
    elif change == "collision":
        with p.control.held_write():
            p.control._connection.execute(
                "INSERT INTO space_moves(move_id,memory_id,from_project,from_namespace,to_project,to_namespace,"
                "moved_at) VALUES (?,?,?,?,?,?,?)", (two, last.memory_id, "wrong", "test", "bad", "test", "x"))
    elif change == "tampered":
        with p.store.together():
            p.store._connection.execute("UPDATE move_receipt SET connection_id=NULL WHERE move_id=?", (two,))
    elif change == "wrong-pair":
        with ControlStore(p.path.parent / "other-control.sqlite3") as other, pytest.raises(MoveRecoveryError):
            recover_moves(other, p.store)
        assert len(pending(p.store)) == 2 and not p.control.space_move(one)
        return
    with pytest.raises(MoveRecoveryError):
        recover_moves(p.control, p.store)
    with pytest.raises(MoveRecoveryError), move_commit.move_write(p.control, p.store):
        pytest.fail("unresolved moves must stop a subsequent command before the body runs")
    assert len(pending(p.store)) == 2 and not p.control.space_move(one)


def test_erasure_cascades_and_unconverted_stores_do_not_install_a_table(project, monkeypatch):
    p = project
    row, target = add(p), p.control.create_space("Second")
    with split(p, monkeypatch):
        key = move(p, row, target)
    assert len(pending(p.store)) == 1
    assert p.store.erase(target.curated, [row.memory_id]).deleted == 1
    from bio_ce.storage.move_receipts import recover_moves

    assert not pending(p.store) and recover_moves(p.control, p.store) == 0
    assert p.control.space_move(key) is None
    path = p.path.parent / "legacy" / "memories.sqlite3"
    with SQLiteMemoryStore(path) as store, ControlStore(control_database_for(path)) as control:
        with move_commit.move_write(control, store):
            pass
        assert recover_moves(control, store) == 0
        assert not store._connection.execute("SELECT 1 FROM sqlite_master WHERE name='move_receipt'").fetchone()


def test_restart_after_history_commit_before_cleanup_is_idempotent(project, monkeypatch):
    p = project
    target, row = p.control.create_space("Second"), add(p)
    with split(p, monkeypatch):
        event = p.control.space_move(move(p, row, target))
    from bio_ce.storage.move_receipts import recover_moves

    def interrupt(op, name, *_):
        return sqlite3.SQLITE_DENY if op == sqlite3.SQLITE_DELETE and name == "move_receipt" else sqlite3.SQLITE_OK

    p.store._connection.set_authorizer(interrupt)
    try:
        with pytest.raises((RuntimeError, sqlite3.DatabaseError)):
            recover_moves(p.control, p.store)
    finally:
        p.store._connection.set_authorizer(None)
    assert p.control.space_moves_of(row.memory_id) == (event,) and len(pending(p.store)) == 1
    assert recover_moves(p.control, p.store) == 0 and not pending(p.store)
    assert p.control.space_moves_of(row.memory_id) == (event,)
