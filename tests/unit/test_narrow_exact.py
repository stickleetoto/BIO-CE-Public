# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""The title filter must preserve every answer of the existing exact route."""

import pytest

from bio_ce import exact_candidates as reference
from bio_ce.core.models import MemoryScope, SnapshotChangedError, SourceProvenance
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

from bio_ce import narrow_exact as narrow


DST = MemoryScope("one", "curated")
SIDE = MemoryScope("two", "notes")
HIDDEN = MemoryScope("two", "curated")
AT = "2026-10-01T00:00:00.000000Z"
NEXT = "2026-10-02T00:00:00.000000Z"
SRC = SourceProvenance("fixture", "synthetic:narrow")


@pytest.fixture
def db(tmp_path):
    with SQLiteMemoryStore(tmp_path / "memories.sqlite3") as store:
        yield store


def add(db, scope, n, title, content, **kw):
    return db.add(scope, title=title, content=content, source=SRC, memory_id=f"mem_{n:010d}", **kw)


def test_exact_pair_competition_crosses_batches_and_reverses_priority(db, monkeypatch):
    monkeypatch.setattr(narrow, "_BATCH", 3)
    with db.together():
        for i in range(25, 0, -1):
            add(db, DST, i, "회의\n계획", "AB C++ -R 1.0")
        add(db, HIDDEN, 0, "회의 계획", "AB C -R 1.0")
        add(db, SIDE, 26, "회의 계획", "AB C -R 1.0")
        add(db, DST, 35, "회의 계획", "AB C -R 1.0")
        add(db, DST, 30, "회의\n계획！", "ＡＢ C -R 1.0…")
    for scopes in ((DST, SIDE, DST), (SIDE, DST), (DST,), ()):
        for title, body in (("회의 계획", "AB C -R 1.0"), ("회의 계획", "AB C++ -R 1.0"),
                            ("회의 계획", "AB C -r 1.0"), ("회의", "계획 AB C -R 1.0")):
            assert narrow.collect(db, scopes, title, body, AT) == reference.collect(db, scopes, title, body, AT)
    winner = narrow.collect(db, (DST, SIDE), "회의 계획", "AB C -R 1.0", AT)
    assert winner.hit[:2] == (DST, "mem_0000000030")
    assert "회의" not in repr(winner)


def test_skips_unrelated_bodies_and_verifies_even_colliding_pairs(db, monkeypatch):
    with db.together():
        for i in range(31):
            add(db, DST, i, f"Unrelated {i}", "Long body " * 120)
        add(db, HIDDEN, 32, "Build", "Hidden")
        add(db, DST, 33, "Build", "C++")
        correct = add(db, SIDE, 34, "Build", "C")
    seen = []

    def collide(title, content):
        seen.append((title, content))
        return b"collision"

    monkeypatch.setattr(reference, "pair_key", collide)
    result = narrow.collect(db, (DST, SIDE), "Build", "C", AT)
    assert result.hit == (SIDE, correct.memory_id, correct.revision_id)
    assert seen[0] == ("Build", "C")
    assert sorted(seen[1:]) == [("Build", "C"), ("Build", "C++")]
    assert narrow.collect(db, (DST,), "Build", "C", AT).hit is None


def test_only_current_revisions_and_half_open_intervals(db):
    add(db, DST, 0, "Plan", "ready", valid_until=AT)
    add(db, DST, 1, "Plan", "ready", valid_from=NEXT)
    old = add(db, DST, 2, "Plan", "ready")
    db.revise(DST, old.memory_id, title="Plan", content="later", expected_revision_id=old.revision_id, source=SRC)
    removed = add(db, DST, 3, "Plan", "ready")
    db.retract(DST, removed.memory_id, expected_revision_id=removed.revision_id, source=SRC)
    for instant in (AT, NEXT):
        assert narrow.collect(db, (DST,), "Plan", "ready", instant) == reference.collect(
            db, (DST,), "Plan", "ready", instant)
    miss = narrow.collect(db, (DST,), "Plan", "ready", AT)
    assert miss.hit is None and not miss.covers(NEXT) and not miss.covers("2025-01-01T00:00:00.000000Z")
    with db.together(), pytest.raises(RuntimeError, match="unlocked"):
        narrow.collect(db, (DST,), "Plan", "ready", AT)


@pytest.mark.parametrize("matched", [False, True])
def test_peer_write_mid_scan_invalidates_hits_and_misses(db, monkeypatch, matched):
    add(db, DST, 1, "Build", "steps" if matched else "unused")
    original = narrow._confirm_batch
    with SQLiteMemoryStore(db.path) as peer:
        def change(*args):
            result = original(*args)
            add(peer, SIDE, 2, "Build", "steps")
            return result

        monkeypatch.setattr(narrow, "_confirm_batch", change)
        with pytest.raises(SnapshotChangedError):
            narrow.collect(db, (DST, SIDE), "Build", "steps", AT)
