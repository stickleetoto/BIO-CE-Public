# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Owner B3/B7. Synthetic forget races and writer recovery on real SQLite handles."""

from contextlib import closing
import sqlite3

import pytest

from bio_ce.control_store import (
    CURATION_CLEANUP_PENDING, CURATION_DISCARDED, ControlStore, control_database_for,
)
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.inbox import finish_pending_cleanups, forget_memory, kept_scope
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from tests.integration.test_project_session import project  # noqa: F401


USER = SourceProvenance("user-entered", "synthetic")


class Interrupted(BaseException):
    """Simulate unwinding outside the ordinary Exception handlers."""


def ids(store):
    return {row[0] for row in store.inventory()}


def pending(control, key):
    return [row for row in control.curation_items(statuses=(CURATION_CLEANUP_PENDING,))
            if key in row["memory_ids"]]


def add(p):
    return p.store.add(p.space.curated, title="Synthetic", content="A synthetic memory.", source=USER)


@pytest.mark.parametrize("cut", ["before-intent", "after-intent", "after-control"])
def test_forget_has_a_durable_intent_before_removing_related_data(project, monkeypatch, cut):
    p = project
    scope = p.space.curated
    private, shared = [
        p.store.add(kept_scope(scope), title=title, content="Synthetic original.", source=USER).memory_id
        for title in ("Private", "Shared")]
    key = p.store.add(scope, title="Target", content="Synthetic target.",
                      source=SourceProvenance("user-entered", "fixture", {"kept": [private, shared]})).memory_id
    survivor = p.store.add(scope, title="Independent", content="Synthetic survivor.",
                           source=SourceProvenance("user-entered", "fixture", {"kept": [shared]})).memory_id
    p.control.flag_wrong(key, p.store.read(scope, key).revision_id, project=scope.project, namespace=scope.namespace)
    p.control.record(host="codex", connection_id=p.cid, action="create", outcome="created",
                     memory_id=key, title="Synthetic audit title")
    open_discard, forget = p.control.open_discard, p.control.forget_memories
    reached = []

    def intent(memory_ids, **kwargs):
        if key in memory_ids and cut == "before-intent":
            reached.append(cut)
            raise Interrupted()
        item = open_discard(memory_ids, **kwargs)
        if key in memory_ids and cut == "after-intent":
            reached.append(cut)
            raise Interrupted()
        return item

    def cleanup(memory_ids):
        forget(memory_ids)
        if key in memory_ids and cut == "after-control":
            reached.append(cut)
            raise Interrupted()

    with monkeypatch.context() as patch:
        patch.setattr(p.control, "open_discard", intent)
        patch.setattr(p.control, "forget_memories", cleanup)
        with pytest.raises(Interrupted):
            forget_memory(p.store, p.control, scope, key)
    assert reached == [cut]
    with SQLiteMemoryStore(p.path) as store, ControlStore(control_database_for(p.path)) as control:
        if cut == "before-intent":
            assert ids(store) == {private, shared, key, survivor}
            assert [flag["memory_id"] for flag in control.open_flags()] == [key]
            assert control._connection.execute(
                "SELECT title FROM audit_log WHERE memory_id=?", (key,)).fetchone()[0] == "Synthetic audit title"
            assert not pending(control, key)
            assert finish_pending_cleanups(store, control) == 0
            assert ids(store) == {private, shared, key, survivor}
        else:
            assert pending(control, key)
            assert finish_pending_cleanups(store, control) >= 1
            assert ids(store) == {shared, survivor}
            assert not pending(control, key) and not control.open_flags()
            assert finish_pending_cleanups(store, control) == 0


@pytest.mark.parametrize("race", ["move", "revise", "already-erased"])
def test_forget_resolves_the_same_id_after_its_initial_history_read(project, monkeypatch, race):
    p = project
    scope = p.space.curated
    target = p.control.create_space("Elsewhere").curated
    row = add(p)
    survivor = add(p)
    key = row.memory_id
    original = p.control.open_discard
    observed = []

    def interleave(memory_ids, **kwargs):
        item = original(memory_ids, **kwargs)
        if key in memory_ids and not observed:
            with SQLiteMemoryStore(p.path) as peer:
                if race == "move":
                    assert peer.move(scope, target, [key]) == 1
                elif race == "revise":
                    peer.revise(scope, key, expected_revision_id=row.revision_id,
                                title="Updated", content="Peer revision.", source=USER)
                else:
                    assert peer.erase(scope, [key]).deleted == 1
            observed.append(race)
        return item

    monkeypatch.setattr(p.control, "open_discard", interleave)
    result = forget_memory(p.store, p.control, scope, key)
    assert observed == [race]
    assert ids(p.store) == {survivor.memory_id}
    assert result.deleted == int(race != "already-erased")
    assert result.completed and not pending(p.control, key)
    assert p.control.recent_activity(limit=1)[0].outcome == "forgotten"


def test_pending_cleanup_rechecks_a_stale_inventory_before_reporting_completion(project, monkeypatch):
    p = project
    scope = p.space.curated
    other = p.control.create_space("Second").curated
    row = add(p)
    item = p.control.open_discard([row.memory_id])
    inventory = p.store.inventory
    moved = []

    def stale():
        snapshot = inventory()
        if not moved:
            with SQLiteMemoryStore(p.path) as peer:
                moved.append(peer.move(scope, other, [row.memory_id]))
        return snapshot

    with monkeypatch.context() as patch:
        patch.setattr(p.store, "inventory", stale)
        done = finish_pending_cleanups(p.store, p.control)
    if row.memory_id in ids(p.store):
        assert done == 0 and pending(p.control, row.memory_id)
        assert finish_pending_cleanups(p.store, p.control) == 1
    else:
        assert done == 1
    assert not ids(p.store)
    assert [r["item_id"] for r in p.control.curation_items(statuses=(CURATION_DISCARDED,))] == [item]


@pytest.mark.parametrize("side", ["memory", "control"])
@pytest.mark.parametrize("failure", ["interrupt", "commit-and-rollback"])
def test_writer_unwinds_or_retires_a_poisoned_handle(tmp_path, side, failure):
    path = tmp_path / (side + ".sqlite3")
    factory = SQLiteMemoryStore if side == "memory" else ControlStore
    refused = []

    def reject(op, command, *_):
        if op == sqlite3.SQLITE_TRANSACTION and command in ("COMMIT", "ROLLBACK"):
            refused.append(command)
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    with factory(path) as owner:
        def write(title):
            if side == "control":
                owner.create_space(title)
            else:
                owner.add(MemoryScope("synthetic", "test"), title=title, content="Synthetic row.", source=USER)

        db = owner._connection
        held = owner.together if side == "memory" else owner.held_write
        if failure == "commit-and-rollback":
            db.set_authorizer(reject)
        with pytest.raises(Interrupted if failure == "interrupt" else sqlite3.DatabaseError):
            with held():
                write("Interrupted")
                if failure == "interrupt":
                    raise Interrupted()
        if failure == "interrupt":
            assert not db.in_transaction
            with held():
                write("Continued")
        else:
            assert refused == ["COMMIT", "ROLLBACK"]
            with pytest.raises(sqlite3.ProgrammingError):
                db.execute("SELECT 1")
        with closing(sqlite3.connect(path, timeout=0, isolation_level=None)) as peer:
            peer.execute("BEGIN IMMEDIATE")
            query = "SELECT title FROM revisions" if side == "memory" else "SELECT display_name FROM spaces"
            names = {r[0] for r in peer.execute(query)}
            assert "Interrupted" not in names
            assert ("Continued" in names) == (failure == "interrupt")
            peer.rollback()
