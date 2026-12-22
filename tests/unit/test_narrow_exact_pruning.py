# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Later batches need only bodies that could improve a confirmed match."""

from bio_ce import exact_candidates, narrow_exact
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


def test_skip_dominated_bodies_without_skipping_time_boundaries(tmp_path, monkeypatch):
    scope = MemoryScope("project", "notes")
    at = "2026-12-01T00:00:00.000000Z"
    expires = "2026-12-02T00:00:00.000000Z"
    source = SourceProvenance("fixture", "synthetic:duplicate")
    monkeypatch.setattr(narrow_exact, "_BATCH", 1)
    batches = []
    confirm = narrow_exact._confirm_batch

    def record(store, batch, *args):
        batches.append(batch[0][1])
        return confirm(store, batch, *args)

    monkeypatch.setattr(narrow_exact, "_confirm_batch", record)
    with SQLiteMemoryStore(tmp_path / "memories.sqlite3") as db:
        for i in range(6):
            db.add(scope, title="Plan", content="Weekly", source=source, memory_id=f"mem_{i:020x}",
                   recorded_at=at, valid_until=expires if i == 5 else None)
        expected = exact_candidates.collect(db, (scope,), "Plan", "Weekly", at)
        assert expected.until == expires and expected.hit[1] == f"mem_{0:020x}"
        counts = []
        # Either scan direction may encounter a better ID later. Neither is part of the contract.
        for direction in ("OFF", "ON"):
            db._connection.execute(f"PRAGMA reverse_unordered_selects={direction}")
            batches.clear()
            assert narrow_exact.collect(db, (scope,), "Plan", "Weekly", at) == expected
            assert batches == sorted(set(batches), reverse=True)
            counts.append(len(batches))
        assert min(counts) < 6
