# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Request-local exact candidate lookup. No persistent index, shared cache, or implicit scope.

Call outside a write transaction, between two observations of the same store's data version.
The caller must verify scope, generation and time at the write boundary, including after a miss.
"""

from __future__ import annotations

import hashlib
import json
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
    _signature: bytes | None = field(default=None, repr=False, compare=False)

    def covers(self, instant: str) -> bool:
        return self.observed <= instant and (self.until is None or instant < self.until)


_Ref = tuple[MemoryScope, str, str]


_Generation = tuple[int, int, sqlite3.Connection]


def _generation(store: SQLiteMemoryStore) -> _Generation:
    # data_version observes peer commits; total_changes observes this connection's writes.
    # Independent handles may have equal counters, even for entirely different databases.
    with store._lock:
        return store.data_version(), store._connection.total_changes, store._connection


def _rows(store: SQLiteMemoryStore, scopes: tuple[MemoryScope, ...], at: str, digest, *, narrow: bool):
    """Bind the signature to the same read snapshot as collection, including future rows."""
    allowed = {(s.project, s.namespace): s for s in scopes}
    body = "NULL" if narrow else "r.content"
    rows = store._connection.execute(
        f"""SELECT m.project, m.namespace, m.memory_id, r.revision_id, r.title, {body},
                   r.valid_from, r.valid_until, r.kind, r.recorded_at, m.updated_at
            FROM memories AS m JOIN revisions AS r
              ON r.revision_id = m.current_revision_id AND r.memory_id = m.memory_id
            WHERE (m.project, m.namespace) IN (
                SELECT json_extract(value, '$[0]'), json_extract(value, '$[1]') FROM json_each(?))
              AND r.kind IN ('assertion', 'revision')
              AND (r.valid_until IS NULL OR r.valid_until > ?)""", (json.dumps(list(allowed)), at))
    for row in rows:
        # Ordered, unambiguous tuples of strings/None. A different traversal order
        # can only force a conservative retry. No unbounded list of IDs is retained.
        digest.update(repr(tuple(row)).encode("utf-8"))
        yield allowed[row[0], row[1]], *row[2:8]


def unchanged_projection(store: SQLiteMemoryStore, scopes: tuple[MemoryScope, ...],
                         snapshot: ExactSnapshot, *, narrow_pair: tuple[str, str] | None = None) -> bool:
    """Recheck a possible checkpoint outside both write locks. Caller brackets this and ranking
    with raw generation checks, including a final check under BEGIN IMMEDIATE.
    """
    if store._connection.in_transaction or snapshot._signature is None:
        return False
    digest = hashlib.sha256()
    priority = {scope: i for i, scope in enumerate(dict.fromkeys(scopes))}
    narrow = narrow_pair is not None
    wanted = normalize_same(narrow_pair[0]) if narrow_pair is not None else None
    at = snapshot.observed
    with store._read_transaction():
        for scope, mid, rid, other, _, start, _ in _rows(store, scopes, at, digest, narrow=narrow):
            if narrow_pair is None or (start is not None and start > at) or normalize_same(other) != wanted:
                continue
            # Narrow collection deliberately skips bodies. Even an in-place edit
            # cannot turn a miss or a better-priority candidate into an unseen hit.
            winner = snapshot.hit
            if winner is not None and (priority[scope], mid) > (priority[winner[0]], winner[1]):
                continue
            row = store._connection.execute(
                """SELECT r.content FROM memories m JOIN revisions r ON r.revision_id = m.current_revision_id
                   WHERE m.memory_id = ? AND r.memory_id = m.memory_id AND r.revision_id = ?
                     AND m.project = ? AND m.namespace = ?""", (mid, rid, scope.project, scope.namespace),
            ).fetchone()
            if row is None or same_text(*narrow_pair, other, row[0]) != ((scope, mid, rid) == winner):
                return False
    return digest.digest() == snapshot._signature


def checked_generation(store: SQLiteMemoryStore, scopes: tuple[MemoryScope, ...],
                       before: _Generation, snapshot: ExactSnapshot, *,
                       narrow_pair: tuple[str, str] | None = None) -> _Generation:
    """A successful TRUNCATE may race the release of the collector's read transaction."""
    current = _generation(store)
    if current == before:
        return current
    if (current[1:] != before[1:]
            or not unchanged_projection(store, scopes, snapshot, narrow_pair=narrow_pair)
            or _generation(store) != current):
        raise SnapshotChangedError("memory changed during read; retry the request")
    return current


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
        digest = hashlib.sha256()
        with store._read_transaction():
            for scope, mid, rid, title, content, starts, ends in _rows(store, scopes, at, digest, narrow=False):
                if starts is not None and starts > at:
                    boundary = starts if boundary is None else min(boundary, starts)
                    continue
                if ends is not None:
                    boundary = ends if boundary is None else min(boundary, ends)
                key = pair_key(title, content)
                buckets.setdefault(key, []).append((scope, mid, rid))
        snapshot = ExactSnapshot(at, boundary, None, digest.digest())
        version = checked_generation(store, scopes, version, snapshot)
        return cls(store, scopes, version, snapshot, buckets)

    def _require_current(self, store: SQLiteMemoryStore, scopes: tuple[MemoryScope, ...], at: str) -> None:
        if store is not self._store or scopes != self._scopes or not self._window.covers(at):
            raise SnapshotChangedError("memory changed during read; retry the request")
        checked_generation(store, scopes, self._version, self._window)

    def _require_reader(self, store: SQLiteMemoryStore, scopes: tuple[MemoryScope, ...], at: str) -> None:
        # A pinned read snapshot can hide a peer commit from data_version, even on a cache miss.
        with store._lock:
            if store._connection.in_transaction:
                raise SnapshotChangedError("memory changed during read; retry the request")
            self._require_current(store, scopes, at)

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
        return ExactSnapshot(self._window.observed, self._window.until, best, self._window._signature)


def collect(store: SQLiteMemoryStore, scopes: tuple[MemoryScope, ...], title: str,
            content: str, at: str) -> ExactSnapshot:
    """A save builds a new index outside the locks. Never share a bucket across writers."""
    return ExactIndex.build(store, scopes, at).lookup(store, scopes, title, content, at)
