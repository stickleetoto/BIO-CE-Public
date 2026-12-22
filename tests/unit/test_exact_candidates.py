# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A digest locates candidates. Only an allowed, current, equal pair can decide a duplicate."""

import pytest

from bio_ce import exact_candidates as exact
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

SRC = SourceProvenance("fixture", "synthetic:identity")
DST = MemoryScope("project", "notes")
OTHER = MemoryScope("another", "notes")
AT = "2026-05-06T00:00:00.000000Z"


@pytest.mark.parametrize(("a", "b", "same"), [
    (("Build", "C"), ("Build", "C++"), False),
    (("Build", "-R"), ("Build", "-r"), False),
    (("Port", "8080"), ("Port", "8081"), False),
    (("Build", "1.0"), ("Build", "10"), False),
    (("Build", "draft"), ("build", "draft"), False),
    (("A", "BC"), ("AB", "C"), False),
    (("문서！", "ＡＢ  검토…"), ("문서", "AB\n검토"), True),
    (("일정", "회의"), ("일정", "회의。"), True),
])
def test_key_preserves_the_title_body_boundary(a, b, same):
    assert (exact.pair_key(*a) == exact.pair_key(*b)) is same


def test_collisions_and_destination_first_even_after_five_ties(tmp_path, monkeypatch):
    monkeypatch.setattr(exact, "pair_key", lambda *_: b"forced collision")
    with SQLiteMemoryStore(tmp_path / "memory.sqlite3") as db:
        for i in range(24):
            db.add(DST, title="Weekly", content="C++ notes", source=SRC, memory_id=f"mem_{i:020x}")
        other = db.add(OTHER, title="Weekly", content="C notes", source=SRC)
        last = db.add(DST, title="Weekly", content="C notes", source=SRC, memory_id=f"mem_{101:020x}")
        first = db.add(DST, title="Weekly", content="C notes", source=SRC, memory_id=f"mem_{100:020x}")
        snapshot = exact.collect(db, (DST, OTHER), "Weekly", "C notes!", AT)
        assert snapshot.hit == (DST, first.memory_id, first.revision_id)
        assert exact.collect(db, (OTHER, DST), "Weekly", "C notes", AT).hit[1] == other.memory_id
        assert exact.collect(db, (DST,), "Weekly", "C++ Notes", AT).hit is None
        assert exact.collect(db, (), "Weekly", "C notes", AT).hit is None
        assert last.memory_id != first.memory_id
        assert "C notes" not in repr(snapshot)


def test_intervals_and_current_revisions(tmp_path):
    with SQLiteMemoryStore(tmp_path / "memory.sqlite3") as db:
        def add(**flags):
            return db.add(DST, title="Plan", content="abc", source=SRC, **flags)

        add(valid_until=AT)
        next_start = "2026-05-07T00:00:00.000000Z"
        add(valid_from=next_start)
        changed = add()
        db.revise(DST, changed.memory_id, title="Plan", content="xyz", source=SRC,
                  expected_revision_id=changed.revision_id)
        removed = add()
        db.retract(DST, removed.memory_id, source=SRC, expected_revision_id=removed.revision_id)
        hit = exact.collect(db, (DST,), "Plan", "abc", AT)
        assert hit.hit is None and hit.covers(AT)
        assert not hit.covers(next_start)
        assert not hit.covers("2026-05-05T00:00:00.000000Z")
        assert exact.collect(db, (DST,), "Plan", "abc", next_start).hit is not None
        expiring = add(valid_from=AT, valid_until=next_start)
        now = exact.collect(db, (DST,), "Plan", "abc", AT)
        assert now.hit[1] == expiring.memory_id and not now.covers(next_start)
        db.move(DST, OTHER, [expiring.memory_id])
        assert exact.collect(db, (DST,), "Plan", "abc", AT).hit is None
        assert exact.collect(db, (OTHER,), "Plan", "abc", AT).hit[1] == expiring.memory_id



def test_index_is_bound_to_connection_version_scope_order_and_validity(tmp_path, monkeypatch):
    from bio_ce.core.models import SnapshotChangedError

    path = tmp_path / "memory.sqlite3"
    monkeypatch.setattr(exact, "pair_key", lambda *_: b"same key")
    with SQLiteMemoryStore(path) as db:
        db.add(DST, title="A", content="Not identical", source=SRC)
        row = db.add(OTHER, title="A", content="Found", source=SRC)
        index = exact.ExactIndex.build(db, (DST, OTHER), AT)
        assert index.lookup(db, (DST, OTHER), "A", "Found", AT).hit[1] == row.memory_id
        assert index.lookup(db, (DST, OTHER), "B", "Found", AT).hit is None
        with pytest.raises(SnapshotChangedError):
            index.lookup(db, (DST,), "A", "Found", AT)
        with SQLiteMemoryStore(path) as peer:
            with pytest.raises(SnapshotChangedError):
                index.lookup(peer, (DST, OTHER), "A", "Found", AT)
            peer.move(OTHER, DST, [row.memory_id])
        with pytest.raises(SnapshotChangedError):
            index.lookup(db, (DST, OTHER), "A", "Found", AT)
        fresh = exact.ExactIndex.build(db, (DST,), AT)
        db.retract(DST, row.memory_id, expected_revision_id=row.revision_id, source=SRC)
        with pytest.raises(SnapshotChangedError):
            fresh.lookup(db, (DST,), "A", "Found", AT)


def test_a_cached_negative_cannot_cross_a_validity_boundary(tmp_path):
    from bio_ce.core.models import SnapshotChangedError

    with SQLiteMemoryStore(tmp_path / "memory.sqlite3") as db:
        later = "2026-05-08T00:00:00.000000Z"
        db.add(DST, title="A", content="Soon", valid_from=later, source=SRC)
        index = exact.ExactIndex.build(db, (DST,), AT)
        assert index.lookup(db, (DST,), "A", "Soon", AT).hit is None
        with pytest.raises(SnapshotChangedError):
            index.lookup(db, (DST,), "A", "Soon", later)
