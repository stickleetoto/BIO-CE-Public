# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Durability checks below the trusted approval boundary. No host-supplied decisions."""

from dataclasses import replace
import sqlite3

import pytest

from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.project_state import Evidence, Item, ProjectState, Task
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


STAMP = "2026-12-01T08:09:10Z"
SCOPE = MemoryScope("project:atlas", "default")
USER = SourceProvenance("user-entered", "test")
SPACE = "atlas"


def state(text="Inspect the index"):
    tasks = (Task("first", text, "active"), Task("second", "Record findings", "paused"))
    note = Item("note", "next", "proposal", "codex", STAMP, task="first", body="Check 두 가지.")
    return ProjectState(SPACE, tasks, (note,))


@pytest.fixture
def db(tmp_path):
    from bio_ce.storage.state_ledger import StateLedger, StateUnavailable
    from bio_ce.storage.project_schema import ensure_schema

    path = tmp_path / "memories.sqlite3"
    with SQLiteMemoryStore(path) as store:
        ensure_schema(store, initialize=True)
        yield store, StateLedger(store, SPACE), StateUnavailable


def append(ledger, before, change, **extra):
    args = dict(author="codex", editor="user_app", confirmed_by="user_app")
    return ledger.append(before, change, **{**args, **extra})


def test_preserve_exact_order_and_history_across_restart(db):
    from bio_ce.storage.state_ledger import StateLedger
    store, ledger, _ = db
    assert ledger.head() is None
    before = state()
    after = replace(before, tasks=tuple(reversed(before.tasks)))
    with store.together():
        one = append(ledger, None, before)
    with store.together():
        two = append(ledger, one, after)
    assert one != two
    with SQLiteMemoryStore(store.path, read_only=True) as other:
        reopened = StateLedger(other, SPACE)
        assert reopened.head().revision == two and reopened.head().state.encode() == after.encode()
        assert reopened.head().author == "codex"
        assert reopened.revision(one).state.encode() == before.encode()
        assert reopened.head().parent == one
        assert StateLedger(other, "unrelated").head() is None
        assert other.count_current(SCOPE) == 0
        assert other.search(SCOPE, "inspect") == ()
        assert other._connection.execute("PRAGMA user_version").fetchone()[0] == 1


@pytest.mark.parametrize("case", ["outside", "wrong", "stale", "replay", "unchanged", "identity", "author"])
def test_ledger_refuses_unsafe_mutations(db, case):
    store, ledger, denied = db
    with store.together():
        head = append(ledger, None, state())
    next_state = state("Next action")
    with pytest.raises(denied):
        if case == "outside":
            append(ledger, head, next_state)
        else:
            with store.together():
                if case == "wrong":
                    append(ledger, head, replace(next_state, space="other"))
                if case in ("stale", "replay"):
                    append(ledger, None if case == "replay" else "old", next_state)
                if case == "unchanged":
                    append(ledger, head, state())
                if case == "identity":
                    append(ledger, head, next_state, confirmed_by="codex")
                if case == "author":
                    append(ledger, head, next_state, author="not an actor")
    assert ledger.head().revision == head
    assert store._connection.execute("SELECT COUNT(*) FROM state_revision").fetchone()[0] == 1


def test_partial_write_and_caller_interruption_roll_back(db):
    store, ledger, _ = db
    conn = store._connection
    conn.execute("""CREATE TEMP TRIGGER interrupt BEFORE INSERT ON state_part WHEN NEW.pos=1
                    BEGIN SELECT RAISE(ABORT, 'fixture'); END""")
    with pytest.raises(sqlite3.Error), store.together():
        append(ledger, None, state())
    conn.execute("DROP TRIGGER temp.interrupt")
    with pytest.raises(RuntimeError), store.together():
        append(ledger, None, state())
        raise RuntimeError("interrupt before commit")
    for table in ("state_head", "state_revision", "state_part"):
        assert conn.execute("SELECT COUNT(*) FROM " + table).fetchone()[0] == 0


def test_withdraw_restore_and_forget_are_distinct_and_conditional(db):
    store, ledger, denied = db
    with store.together():
        one = append(ledger, None, state())
        two = ledger.withdraw(one)
    assert ledger.head().state is None and ledger.head().revision == two
    with pytest.raises(denied), store.together():
        append(ledger, None, state("New"))
    with pytest.raises(denied), store.together():
        ledger.restore(one, one)
    with store.together():
        three = ledger.restore(two, one)
    assert three not in (one, two)
    assert ledger.head().state == state() and ledger.head().parent == two
    assert ledger.head().restored_from == one
    with pytest.raises(denied), store.together():
        ledger.erase(two)
    with store.together():
        ledger.erase(three)
    assert ledger.head() is None
    for table in ("state_head", "state_revision", "state_part"):
        assert store._connection.execute("SELECT COUNT(*) FROM " + table).fetchone()[0] == 0


@pytest.mark.parametrize("corrupt", [
    "UPDATE state_head SET rev='missing'",
    "UPDATE state_revision SET parent=rev",
    "UPDATE state_revision SET parent='missing'",
    "UPDATE state_revision SET space='other'",
    "UPDATE state_revision SET recorded_at='bad'",
    "UPDATE state_revision SET confirmed_by='codex'",
    "UPDATE state_part SET fragment=x'00' WHERE pos=0",
    "UPDATE state_part SET invalid=1",
    "UPDATE state_part SET pos=9 WHERE pos=1",
    "UPDATE state_part SET memory='m',evidence_rev='r' WHERE section='items'",
    "DELETE FROM state_head",
])
def test_malformed_or_detached_history_is_not_empty(db, corrupt):
    store, ledger, denied = db
    with store.together():
        append(ledger, None, state())
        store._connection.execute(corrupt)
    with pytest.raises(denied):
        ledger.head()
    with pytest.raises(denied), store.together():
        append(ledger, None, state("Never replace a damaged head"))


@pytest.mark.parametrize("change", ["move_back", "retract", "erase"])
def test_invalid_evidence_never_becomes_an_approved_state_again(db, change):
    store, ledger, denied = db
    source = store.add(SCOPE, title="Evidence", content="Adopt SQLite", source=USER)
    link = Evidence(SPACE, source.memory_id, source.revision_id)
    item = Item("choice", "decision", "user_confirmed", "codex", STAMP, source=link)
    verified = replace(state(), items=(item, *state().items))
    with store.together():
        rid = append(ledger, None, verified)
    assert ledger.head().state == verified
    if change == "move_back":
        other = MemoryScope("project:bravo", "default")
        store.move(SCOPE, other, [source.memory_id])
        store.move(other, SCOPE, [source.memory_id])
    elif change == "retract":
        store.retract(SCOPE, source.memory_id, expected_revision_id=source.revision_id, source=USER)
    else:
        store.erase(SCOPE, [source.memory_id])
        assert not store._connection.execute("SELECT * FROM state_part WHERE memory IS NOT NULL").fetchall()
    with pytest.raises(denied):
        ledger.revision(rid)
    with pytest.raises(denied):
        ledger.head()
    with store.together():
        ledger.erase(rid)
    assert ledger.head() is None
