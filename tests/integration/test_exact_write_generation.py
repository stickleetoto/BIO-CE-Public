# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A writer must reject stale candidate sets even when its own handle made the change."""

import pytest

from bio_ce import exact_candidates
from bio_ce.auto_memory import AutoMemoryWriter, SIMILAR_READ_TRIES
from bio_ce.control_store import ControlStore, MODE_AUTO_MEMORY, control_database_for
from bio_ce.core.models import SnapshotChangedError, SourceProvenance
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


SRC = SourceProvenance("fixture", "synthetic:write-generation")
SAVE = dict(title="Release", content="The user prefers weekly release notes.", category="preference",
            confidence="high", evidence="user_stated")


@pytest.fixture
def setup_writer(tmp_path):
    path = tmp_path / "memories.sqlite3"
    with ControlStore(control_database_for(path)) as ctl, SQLiteMemoryStore(path) as db:
        grant, _ = ctl.create_grant("claude", mode=MODE_AUTO_MEMORY)
        dst = ctl.space("general").curated
        side = ctl.create_space("Schedule").curated
        writer = AutoMemoryWriter(path, ctl, scope=dst, connection_id=grant.connection_id, candidate_route="exact")
        yield db, writer, dst, side


def duplicate(store, scope):
    return store.add(scope, title=SAVE["title"], content=SAVE["content"], source=SRC)


@pytest.mark.parametrize("already_in_side", [False, True])
def test_local_insert_invalidates_both_a_miss_and_a_lower_priority_hit(setup_writer, monkeypatch, already_in_side):
    db, writer, dst, side = setup_writer
    if already_in_side:
        duplicate(db, side)
    collect = exact_candidates.collect
    inserted = []

    def change(store, *args):
        answer = collect(store, *args)
        if not inserted:
            assert (answer.hit is not None) == already_in_side
            inserted.append(duplicate(store, dst))
        return answer

    monkeypatch.setattr(exact_candidates, "collect", change)
    result = writer.create(**SAVE)
    assert result["status"] == "already_exists"
    assert (result["memory_id"], result["revision_id"]) == (inserted[0].memory_id, inserted[0].revision_id)
    assert db.count_current(dst) == 1


def test_repeated_local_rollback_exhausts_retries_without_committing_a_save(setup_writer, monkeypatch):
    db, writer, dst, side = setup_writer
    collect = exact_candidates.collect
    attempts = []

    class Abort(Exception):
        pass

    def rollback(store, *args):
        assert not store._connection.in_transaction
        answer = collect(store, *args)
        with pytest.raises(Abort), store.together():
            attempts.append(duplicate(store, side))
            raise Abort
        return answer

    monkeypatch.setattr(exact_candidates, "collect", rollback)
    with pytest.raises(SnapshotChangedError):
        writer.create(**SAVE)
    assert len(attempts) == SIMILAR_READ_TRIES
    assert db.count_current(dst) == db.count_current(side) == 0
