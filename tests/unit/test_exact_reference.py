# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""The synthetic full-reference check must not infer ground truth from search hits."""

from benchmarks.exact_reference import compare_current
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

AT = "2026-01-01T00:00:00.000000Z"
SOURCE = SourceProvenance("fixture", "synthetic:reference")
LEFT = MemoryScope("left", "notes")
RIGHT = MemoryScope("right", "notes")


def test_current_reference_orders_scopes_and_filters_time_with_no_search(tmp_path, monkeypatch):
    with SQLiteMemoryStore(tmp_path / "data.sqlite3") as store:
        def add(scope, i, **kw):
            return store.add(scope, title="Meeting", content="이번 주 검토", memory_id=f"mem_{i:020x}",
                             source=SOURCE, **kw)

        def forbidden(*args, **kwargs):
            raise AssertionError("the reference must not depend on ranked retrieval")

        monkeypatch.setattr(SQLiteMemoryStore, "search", forbidden)
        monkeypatch.setattr(SQLiteMemoryStore, "search_by_scope", forbidden)
        add(LEFT, 1, valid_until=AT)
        add(LEFT, 2, valid_from="2027-01-01T00:00:00Z")
        moved = add(LEFT, 3)
        store.move(LEFT, RIGHT, [moved.memory_id])
        revised = add(LEFT, 4)
        store.revise(LEFT, revised.memory_id, expected_revision_id=revised.revision_id,
                     title="Meeting", content="New text", source=SOURCE)
        retired = add(LEFT, 5)
        store.retract(LEFT, retired.memory_id, expected_revision_id=retired.revision_id, source=SOURCE)
        second = add(LEFT, 12)
        first = add(LEFT, 11, valid_from=AT)
        expected = (first.memory_id, second.memory_id, moved.memory_id)
        assert compare_current(store, (LEFT, RIGHT, LEFT), "Meeting!", "이번   주 검토", AT) == expected
        assert compare_current(store, (RIGHT,), "Meeting", "이번 주 검토", AT) == (moved.memory_id,)
        assert not compare_current(store, (), "Meeting", "이번 주 검토", AT)
        assert not compare_current(store, (LEFT,), "meeting", "이번 주 검토", AT)


def test_reference_covers_more_than_one_page(tmp_path):
    with SQLiteMemoryStore(tmp_path / "data.sqlite3") as store, store.together():
        for i in range(501):
            store.add(LEFT, title="Task", content="Weekly update", source=SOURCE, memory_id=f"mem_{i:020x}")
        assert len(compare_current(store, (LEFT,), "Task", "Weekly update", AT)) == 501
