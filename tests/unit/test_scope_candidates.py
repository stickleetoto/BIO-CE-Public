# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A save needs a separate candidate pool for every readable space."""

import pytest

from bio_ce.core.models import MemoryScope, SnapshotChangedError, SourceProvenance, ValidationError
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


AT = "2026-12-19T00:00:00Z"
SOURCE = SourceProvenance("fixture", "candidate-order")
FIRST = MemoryScope("blue", "notes")
SECOND = MemoryScope("green", "work")
OUTSIDE = MemoryScope("blue", "work")


def test_independent_pools_in_one_match(tmp_path):
    with SQLiteMemoryStore(tmp_path / "memories.sqlite3") as store:
        with store.together():
            # A global cut would starve SECOND. The newest tied hit lies just outside the raw pool.
            for i in reversed(range(25)):
                store.add(FIRST, title="blue blue", content="review", source=SOURCE,
                          memory_id=f"mem_{i:08d}", recorded_at=AT if i >= 20 or i == 18 else "2020-01-01T00:00:00Z")
            for i, scope in enumerate((OUTSIDE, SECOND, SECOND, SECOND, SECOND, SECOND, SECOND)):
                item = store.add(scope, title="notes", content="blue review", source=SOURCE, recorded_at=AT,
                                 memory_id=f"mem_next{i:04d}", valid_until=AT if i == 1 else None,
                                 valid_from="2027-01-01T00:00:00Z" if i == 2 else None)
                if i == 3:
                    store.retract(scope, item.memory_id, source=SOURCE, expected_revision_id=item.revision_id)
                if i == 4:
                    store.revise(scope, item.memory_id, source=SOURCE, title="unrelated", content="other",
                                 expected_revision_id=item.revision_id)
        scopes = [SECOND, FIRST]
        expected = tuple((s, hit) for s in scopes for hit in store.search(s, "blue", limit=5, valid_at=AT))
        assert [hit.memory_id for s, hit in expected if s == SECOND] == ["mem_next0005", "mem_next0006"]
        assert [hit.memory_id for s, hit in expected if s == FIRST] == [
            "mem_00000018", "mem_00000000", "mem_00000001", "mem_00000002", "mem_00000003"]
        calls = []
        store._connection.set_trace_callback(lambda sql: calls.append(sql) if "memory_fts MATCH" in sql else None)
        assert store.search_by_scope([], "blue", limit=5) == ()
        assert store.search_by_scope(scopes, "?!", limit=5) == ()
        assert not calls
        assert store.search_by_scope([*scopes, FIRST], "blue", limit=5, valid_at=AT) == expected
        assert len(calls) == 1
        assert store.search_by_scope(scopes, "blue", limit=5, valid_at=AT, exclude={"mem_00000018"}) == tuple(
            (s, hit) for s in scopes for hit in store.search(s, "blue", limit=5, valid_at=AT, exclude={"mem_00000018"})
        )


def test_scope_candidates_validate_and_recheck(tmp_path, monkeypatch):
    with SQLiteMemoryStore(tmp_path / "memories.sqlite3") as store:
        store.add(FIRST, title="shared", content="plan", source=SOURCE)
        revision = store.add(SECOND, title="shared", content="plan", source=SOURCE)
        for query, limit in (("shared", True), ("shared", 51), ("x" * 8193, 5)):
            with pytest.raises(ValidationError):
                store.search_by_scope([FIRST], query, limit=limit)
        verify = store._verify_active_snapshot

        def change_after_read(scope, pairs):
            if scope == SECOND:
                store.retract(SECOND, revision.memory_id, expected_revision_id=revision.revision_id, source=SOURCE)
            verify(scope, pairs)

        monkeypatch.setattr(store, "_verify_active_snapshot", change_after_read)
        with pytest.raises(SnapshotChangedError):
            store.search_by_scope([FIRST, SECOND], "shared", limit=5)
