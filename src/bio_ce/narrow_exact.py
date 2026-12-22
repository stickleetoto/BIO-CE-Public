# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""One-shot exact lookup for an already authorized, ordered scope list.

Scan current titles. Only matching titles need a body, a pair key or an
equality check. Retain one bounded batch and the best reference, never a
cross-request index. The writer must still recheck its original authorization,
generation, time window and winning pair inside the write transaction.
"""

from __future__ import annotations

import json

from bio_ce import exact_candidates as exact
from bio_ce.core.models import MemoryScope, SnapshotChangedError
from bio_ce.memory_policy import normalize_same, same_text
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

_BATCH = 128
_Entry = tuple[int, str, str]
_CHANGED = "memory changed during read; retry the request"


def _confirm_batch(store: SQLiteMemoryStore, batch: list[_Entry], scopes: tuple[MemoryScope, ...],
                   title: str, content: str, key: bytes) -> _Entry | None:
    # The first SELECT supplied only authorized, valid current revision IDs.
    # Rejoin by both IDs and the exact scope pair, in that same read snapshot.
    wanted = [(order, mid, rid, scopes[order].project, scopes[order].namespace)
              for order, mid, rid in batch]
    rows = store._connection.execute(
        """SELECT json_extract(q.value, '$[0]'), m.memory_id, r.revision_id, r.title, r.content
           FROM json_each(?) AS q
           JOIN memories AS m ON m.memory_id = json_extract(q.value, '$[1]')
             AND m.project = json_extract(q.value, '$[3]')
             AND m.namespace = json_extract(q.value, '$[4]')
           JOIN revisions AS r ON r.revision_id = json_extract(q.value, '$[2]')
             AND r.revision_id = m.current_revision_id AND r.memory_id = m.memory_id
           WHERE r.kind IN ('assertion', 'revision')""", (json.dumps(wanted),))
    best = None
    seen = 0
    for order, mid, rid, other_title, other_content in rows:
        seen += 1
        if exact.pair_key(other_title, other_content) == key and same_text(
            title, content, other_title, other_content,
        ):
            candidate = (order, mid, rid)
            if best is None or candidate < best:
                best = candidate
    if seen != len(batch):
        raise SnapshotChangedError(_CHANGED)
    return best


def collect(store: SQLiteMemoryStore, scopes: tuple[MemoryScope, ...], title: str,
            content: str, at: str) -> exact.ExactSnapshot:
    """Return the same scope-first, binary-ID result as ExactIndex for this one pair."""
    if getattr(store, "_together", 0) or store._connection.in_transaction:
        raise RuntimeError("exact candidate collection requires an unlocked reader")
    if not scopes:
        return exact.ExactSnapshot(at, None, None)
    scopes = tuple(dict.fromkeys(scopes))
    priority = {(s.project, s.namespace): i for i, s in enumerate(scopes)}
    wanted_title = normalize_same(title)
    key = exact.pair_key(title, content)
    generation = exact._generation(store)
    best: _Entry | None = None
    until: str | None = None
    batch: list[_Entry] = []

    def flush() -> None:
        nonlocal best
        found = _confirm_batch(store, batch, scopes, title, content, key)
        batch.clear()
        if found is not None and (best is None or found < best):
            best = found

    with store._read_transaction():
        rows = store._connection.execute(
            """SELECT m.project, m.namespace, m.memory_id, r.revision_id, r.title, r.valid_from, r.valid_until
               FROM memories AS m JOIN revisions AS r
                 ON r.revision_id = m.current_revision_id AND r.memory_id = m.memory_id
               WHERE (m.project, m.namespace) IN (
                   SELECT json_extract(value, '$[0]'), json_extract(value, '$[1]') FROM json_each(?))
                 AND r.kind IN ('assertion', 'revision')
                 AND (r.valid_until IS NULL OR r.valid_until > ?)""", (json.dumps(list(priority)), at))
        for project, namespace, mid, rid, other_title, start, end in rows:
            # Keep the same conservative time horizon even for nonmatching titles.
            if start is not None and start > at:
                until = start if until is None else min(until, start)
                continue
            if end is not None:
                until = end if until is None else min(until, end)
            if normalize_same(other_title) != wanted_title:
                continue
            # Only a verified match can prune later batches. Still account for every time
            # boundary above, and never assume the cursor returns IDs in priority order.
            candidate = (priority[project, namespace], mid, rid)
            if best is not None and candidate >= best:
                continue
            batch.append(candidate)
            if len(batch) >= _BATCH:
                flush()
        if batch:
            flush()

    if exact._generation(store) != generation:
        raise SnapshotChangedError(_CHANGED)
    hit = None if best is None else (scopes[best[0]], best[1], best[2])
    return exact.ExactSnapshot(at, until, hit)
