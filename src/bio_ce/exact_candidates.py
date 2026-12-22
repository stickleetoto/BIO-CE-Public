# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Request-local exact candidate lookup. No persistent index, shared cache, or implicit scope.

Call outside a write transaction, between two observations of the same store's data version.
The caller must verify scope, generation and time at the write boundary, including after a miss.
"""

from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass, field

from bio_ce.core.models import MemoryNotFoundError, MemoryScope, SnapshotChangedError
from bio_ce.memory_policy import normalize_same, same_text
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


def pair_key(title: str, content: str | None) -> bytes:
    digest = hashlib.sha256()
    for value in (title, content):
        data = normalize_same(value).encode("utf-8")
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    return digest.digest()


@dataclass(frozen=True, slots=True)
class ExactSnapshot:
    observed: str
    until: str | None
    hit: tuple[MemoryScope, str, str] | None = field(repr=False)

    def covers(self, instant: str) -> bool:
        return self.observed <= instant and (self.until is None or instant < self.until)


_Ref = tuple[MemoryScope, str, str]


_Generation = tuple[int, int, sqlite3.Connection]


def _generation(store: SQLiteMemoryStore) -> _Generation:
    # data_version observes peer commits; total_changes observes this connection's writes.
    # Independent handles may have equal counters, even for entirely different databases.
    with store._lock:
        return store.data_version(), store._connection.total_changes, store._connection


@dataclass(frozen=True, repr=False, slots=True)
class ExactIndex:
    """One in-memory snapshot. A miss is subject to exactly the same freshness checks as a hit."""

    _store: SQLiteMemoryStore
    _scopes: tuple[MemoryScope, ...]
    _version: _Generation
    _window: ExactSnapshot
    _buckets: dict[bytes, list[_Ref]]

    @classmethod
    def build(cls, store: SQLiteMemoryStore, scopes: tuple[MemoryScope, ...], at: str) -> ExactIndex:
        with store._lock:
            store._ensure_open()
            if getattr(store, "_together", 0) or store._connection.in_transaction:
                raise RuntimeError("exact candidate collection requires an unlocked reader")
            version = _generation(store)
        boundary = None
        buckets: dict[bytes, list[_Ref]] = {}
        with store._read_transaction():
            for scope in dict.fromkeys(scopes):
                rows = store._connection.execute(
                    """SELECT m.memory_id, r.revision_id, r.title, r.content, r.valid_from, r.valid_until
                       FROM memories AS m JOIN revisions AS r
                       ON r.revision_id = m.current_revision_id AND r.memory_id = m.memory_id
                       WHERE m.project = ? AND m.namespace = ? AND r.kind IN ('assertion', 'revision')
                       AND (r.valid_until IS NULL OR r.valid_until > ?)""",
                    (scope.project, scope.namespace, at),
                )
                for row in rows:
                    starts = row["valid_from"]
                    if starts is not None and starts > at:
                        boundary = starts if boundary is None else min(boundary, starts)
                        continue
                    ends = row["valid_until"]
                    if ends is not None:
                        boundary = ends if boundary is None else min(boundary, ends)
                    key = pair_key(row["title"], row["content"])
                    buckets.setdefault(key, []).append((scope, row["memory_id"], row["revision_id"]))
        if _generation(store) != version:
            raise SnapshotChangedError("memory changed during read; retry the request")
        return cls(store, scopes, version, ExactSnapshot(at, boundary, None), buckets)

    def _require_current(self, store: SQLiteMemoryStore, scopes: tuple[MemoryScope, ...], at: str) -> None:
        if (store is not self._store or scopes != self._scopes or not self._window.covers(at)
                or _generation(store) != self._version):
            raise SnapshotChangedError("memory changed during read; retry the request")

    def _require_reader(self, store: SQLiteMemoryStore, scopes: tuple[MemoryScope, ...], at: str) -> None:
        # A pinned read snapshot can hide a peer commit from data_version, even on a cache miss.
        with store._lock:
            self._require_current(store, scopes, at)
            if store._connection.in_transaction:
                raise SnapshotChangedError("memory changed during read; retry the request")

    def lookup(self, store: SQLiteMemoryStore, scopes: tuple[MemoryScope, ...], title: str,
               content: str, at: str) -> ExactSnapshot:
        self._require_reader(store, scopes, at)
        candidates = self._buckets.get(pair_key(title, content), ())
        best = None
        if candidates:
            priority = {s: i for i, s in enumerate(dict.fromkeys(scopes))}
            for scope, memory_id, revision_id in sorted(candidates, key=lambda item: (priority[item[0]], item[1])):
                try:
                    revision = store.read(scope, memory_id)
                except MemoryNotFoundError as exc:
                    raise SnapshotChangedError("memory changed during read; retry the request") from exc
                if revision.revision_id != revision_id:
                    raise SnapshotChangedError("memory changed during read; retry the request")
                if same_text(title, content, revision.title, revision.content):
                    best = (scope, memory_id, revision_id)
                    break
        self._require_reader(store, scopes, at)
        return ExactSnapshot(self._window.observed, self._window.until, best)


def collect(store: SQLiteMemoryStore, scopes: tuple[MemoryScope, ...], title: str,
            content: str, at: str) -> ExactSnapshot:
    """A save builds a new index outside the locks. Never share a bucket across writers."""
    return ExactIndex.build(store, scopes, at).lookup(store, scopes, title, content, at)
