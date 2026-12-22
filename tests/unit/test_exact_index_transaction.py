# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A pinned read transaction can conceal a peer commit from data_version."""

import pytest

from bio_ce import exact_candidates as exact
from bio_ce.core.models import MemoryScope, SnapshotChangedError, SourceProvenance
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

SCOPE = MemoryScope("project", "notes")
AT = "2026-12-01T00:00:00.000000Z"


def test_cached_miss_cannot_be_reused_inside_an_older_read_transaction(tmp_path):
    path = tmp_path / "memories.sqlite3"
    with SQLiteMemoryStore(path) as db, SQLiteMemoryStore(path) as peer:
        index = exact.ExactIndex.build(db, (SCOPE,), AT)
        assert index.lookup(db, (SCOPE,), "Plan", "Weekly", AT).hit is None
        with db._read_transaction():
            assert db._connection.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 0
            added = peer.add(SCOPE, title="Plan", content="Weekly", source=SourceProvenance("fixture", "synthetic:peer"))
            with pytest.raises(SnapshotChangedError):
                index.lookup(db, (SCOPE,), "Plan", "Weekly", AT)
            assert db._connection.in_transaction
        with pytest.raises(SnapshotChangedError):
            index.lookup(db, (SCOPE,), "Plan", "Weekly", AT)
        assert exact.collect(db, (SCOPE,), "Plan", "Weekly", AT).hit == (
            SCOPE, added.memory_id, added.revision_id,
        )


def test_build_does_not_nest_or_end_a_callers_read_transaction(tmp_path):
    with SQLiteMemoryStore(tmp_path / "memories.sqlite3") as db, db._read_transaction():
        with pytest.raises(RuntimeError, match="unlocked reader"):
            exact.ExactIndex.build(db, (SCOPE,), AT)
        assert db._connection.in_transaction
