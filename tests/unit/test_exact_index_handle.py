# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Generation counters have meaning on one open SQLite handle only."""

import pytest

from bio_ce import exact_candidates as exact
from bio_ce.core.models import MemoryScope, SnapshotChangedError, SourceProvenance
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


def test_equal_counters_on_replaced_handle_cannot_certify_a_negative(monkeypatch):
    scope = MemoryScope("one", "notes")
    src = SourceProvenance("fixture", "synthetic:handle")
    at = "2026-12-01T00:00:00.000000Z"
    with SQLiteMemoryStore(":memory:") as db, SQLiteMemoryStore(":memory:") as other:
        db.add(scope, title="Plan", content="Blue", source=src)
        match = other.add(scope, title="Plan", content="Gold", source=src)
        old = exact.ExactIndex.build(db, (scope,), at)
        assert old.lookup(db, (scope,), "Plan", "Gold", at).hit is None
        assert exact.collect(other, (scope,), "Plan", "Gold", at).hit[1] == match.memory_id
        assert db.data_version() == other.data_version()
        assert db._connection.total_changes == other._connection.total_changes
        # Simulate reconnect without recreating the store object. No product API currently does this.
        with monkeypatch.context() as patch:
            patch.setattr(db, "_connection", other._connection)
            with pytest.raises(SnapshotChangedError):
                old.lookup(db, (scope,), "Plan", "Gold", at)
