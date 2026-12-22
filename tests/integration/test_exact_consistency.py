# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Additional boundaries for the isolated exact save route."""

import pytest

from bio_ce import exact_candidates as exact
from bio_ce.auto_memory import AutoMemoryWriter, SIMILAR_READ_TRIES
from bio_ce.control_store import AccessDenied, ControlStore, MODE_AUTO_MEMORY, control_database_for
from bio_ce.core.models import SnapshotChangedError, SourceProvenance
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

PROVENANCE = SourceProvenance("fixture", "synthetic:changes")
ITEM = dict(title="Build", content="The compiler setting is -R for C++ version 10.",
            category="preference", confidence="high", evidence="user_stated")


@pytest.fixture
def context(tmp_path):
    path = tmp_path / "memories.sqlite3"
    with ControlStore(control_database_for(path)) as policy, SQLiteMemoryStore(path) as db:
        connection, _ = policy.create_grant("claude", mode=MODE_AUTO_MEMORY)
        target = policy.space("general").curated
        remote = policy.create_space("Schedule").curated
        writer = AutoMemoryWriter(path, policy, scope=target, connection_id=connection.connection_id,
                                  candidate_route="exact")
        yield writer, db, target, remote


@pytest.mark.parametrize("change", [
    {"title": "Build logs"}, {"content": ITEM["content"].replace("-R", "-r")},
    {"content": ITEM["content"].replace("C++", "C")}, {"content": ITEM["content"].replace("10.", "1.0.")},
])
def test_forced_collision_does_not_block_a_distinct_write(context, monkeypatch, change):
    writer, db, target, side = context
    monkeypatch.setattr(exact, "pair_key", lambda *_: b"one bucket")
    db.add(side, title=ITEM["title"], content=ITEM["content"], source=PROVENANCE)
    other = {**ITEM, **change}
    assert writer.create(**other)["status"] == "created"
    result = writer.create(**other)
    assert result["status"] == "already_exists" and result["existing_space"] == "General"
    assert db.count_current(target) == 1


def test_no_candidate_read_for_an_unauthorized_space(context, monkeypatch):
    writer, db, target, side = context
    writer.control.set_connection_settings(writer.connection_id, all_projects=False)
    db.add(side, title="Outside", content=ITEM["content"], source=PROVENANCE)
    original = exact.pair_key

    def checked(title, body):
        assert title != "Outside"
        return original(title, body)

    monkeypatch.setattr(exact, "pair_key", checked)
    result = writer.create(**ITEM)
    assert result["status"] == "created" and "similar" not in result and db.count_current(target) == 1


def test_repeated_invalidation_is_bounded_and_never_writes(context, monkeypatch):
    writer, db, target, side = context
    collect = exact.collect

    def invalidated(*args):
        result = collect(*args)
        db.add(side, title="Notes", content="Another independent revision.", source=PROVENANCE)
        return result

    monkeypatch.setattr(exact, "collect", invalidated)
    with pytest.raises(SnapshotChangedError):
        writer.create(**ITEM)
    assert db.count_current(target) == 0 and db.count_current(side) == SIMILAR_READ_TRIES


def test_access_is_checked_inside_the_control_lock(context):
    writer, db, target, side = context
    db.add(side, title=ITEM["title"], content=ITEM["content"], source=PROVENANCE)

    def revalidate():
        if writer.control._held:
            raise AccessDenied("Access changed.")

    writer._revalidate = revalidate
    with pytest.raises(AccessDenied):
        writer.create(**ITEM)
    assert db.count_current(target) == 0


def test_index_cannot_be_built_in_a_write_transaction(context):
    _, db, target, _ = context
    with db.together(), pytest.raises(RuntimeError, match="unlocked"):
        exact.ExactIndex.build(db, (target,), "2026-01-01T00:00:00.000000Z")
