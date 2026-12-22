# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Unranked duplicate reference for a quiescent synthetic store.

Pass only the ordered, currently authorized scopes. No input paths, persistence, or tool registration.
This enumerator is intentionally independent of the experimental lookup and FTS.
"""

from bio_ce.core.models import MemoryScope, SnapshotChangedError
from bio_ce.memory_policy import same_text
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


def compare_current(store: SQLiteMemoryStore, scopes: tuple[MemoryScope, ...],
                    title: str, body: str, valid_at: str) -> tuple[str, ...]:
    """Return every exact ID, destination first and then in binary ID order within each scope."""
    before = store.data_version()
    matches = []
    for scope in dict.fromkeys(scopes):
        offset = 0
        local = []
        while True:
            page = store.list_current(scope, limit=500, offset=offset)
            for row in page:
                if row.valid_from is not None and row.valid_from > valid_at:
                    continue
                if row.valid_until is not None and row.valid_until <= valid_at:
                    continue
                if same_text(title, body, row.title, row.content):
                    local.append(row.memory_id)
            if len(page) < 500:
                break
            offset += len(page)
        matches.extend(sorted(local))
    if before != store.data_version():
        raise SnapshotChangedError("the reference store changed during enumeration")
    return tuple(matches)
