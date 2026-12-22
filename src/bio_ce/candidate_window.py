# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Per-attempt guards and candidate assembly for the opt-in narrow exact writer."""

from __future__ import annotations

from dataclasses import dataclass
import json
import sqlite3
from typing import TYPE_CHECKING

from bio_ce.control_store import AccessDenied, DEFAULT_NAMESPACE, DEFAULT_PROJECT, Grant
from bio_ce.core.models import MemoryNotFoundError, SnapshotChangedError
from bio_ce.spaces import Space
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

if TYPE_CHECKING:
    from bio_ce.auto_memory import AutoMemoryWriter

_DENIED = "Access changed during this request."
_STALE = "memory changed during read; retry the request"


@dataclass(frozen=True, slots=True, repr=False)
class _View:
    connection: sqlite3.Connection
    grant: Grant
    settings: tuple | None
    spaces: tuple[Space, ...]
    marks: frozenset[tuple]


def _view(writer: AutoMemoryWriter) -> _View:
    """Pin one short policy snapshot. Unrelated audit writes are not revocations."""
    control = writer.control
    with control._lock:
        conn = control._connection
        try:
            held = bool(control._held)
            if conn.in_transaction != held:
                raise AccessDenied(_DENIED)
            if not held:
                conn.execute("BEGIN")
            try:
                # _candidate_spaces authenticates the live token (when attached by
                # MCP), checks the destination's write grant and orders all reads.
                spaces = tuple(writer._candidate_spaces())
                grant = control.grant(writer.connection_id)
                settings = None
                if (grant.project, grant.namespace) == (DEFAULT_PROJECT, DEFAULT_NAMESPACE):
                    row = conn.execute(
                        "SELECT all_projects, updated_at FROM connection_settings WHERE connection_id = ?",
                        (writer.connection_id,),
                    ).fetchone()
                    settings = tuple(row) if row is not None else None
                scopes = [(s.curated.project, s.curated.namespace) for s in spaces]
                flags = conn.execute(
                    """SELECT flag_id, memory_id, revision_id FROM memory_flags
                       WHERE status = 'open' AND (project, namespace) IN (
                           SELECT json_extract(value, '$[0]'), json_extract(value, '$[1]') FROM json_each(?))""",
                    (json.dumps(scopes),))
                return _View(conn, grant, settings, spaces, frozenset(map(tuple, flags)))
            finally:
                if not held:
                    conn.rollback()  # only the read transaction started above
        except sqlite3.Error:
            raise AccessDenied(_DENIED) from None


@dataclass(frozen=True, slots=True, repr=False)
class CandidateWindow:
    policy: _View
    memory: sqlite3.Connection
    changes: int

    @classmethod
    def capture(cls, writer: AutoMemoryWriter, store: SQLiteMemoryStore) -> CandidateWindow:
        return cls(_view(writer), store._connection, store._connection.total_changes)

    def require(self, writer: AutoMemoryWriter, store: SQLiteMemoryStore, spaces: list[Space]) -> None:
        if not spaces or tuple(spaces) != self.policy.spaces or _view(writer) != self.policy:
            raise AccessDenied(_DENIED)
        if self.memory is not store._connection or self.memory.total_changes != self.changes:
            raise SnapshotChangedError(_STALE)
        # Peer memory commits are checked separately by the writer under BEGIN IMMEDIATE.

    def ranked(self, writer: AutoMemoryWriter, store: SQLiteMemoryStore, spaces: list[Space],
               text: str, at: str) -> tuple[tuple[tuple[str, str], ...], dict[str, Space]]:
        self.require(writer, store, spaces)
        by_scope = {s.curated: s for s in spaces}
        if len(by_scope) != len(spaces):
            raise AccessDenied(_DENIED)
        if len(by_scope) == 1:
            scope = spaces[0].curated
            hits = tuple((scope, hit) for hit in store.search(scope, text[:4000], limit=5, valid_at=at))
        else:
            hits = store.search_by_scope(tuple(by_scope), text[:4000], limit=5, valid_at=at)
        self.require(writer, store, spaces)

        found = []
        where = {}
        for scope, hit in hits:
            if scope not in by_scope:
                raise AccessDenied(_DENIED)
            if hit.memory_id in where:
                continue
            # _hits emits the full title and the first 240 code points. Only
            # a truncated preview requires another read of the full revision.
            title, body = hit.title, hit.preview
            if hit.truncated:
                # The two full policy snapshots bracket the whole detail pass.
                try:
                    current = store.read(scope, hit.memory_id)
                except MemoryNotFoundError:
                    raise SnapshotChangedError(_STALE) from None
                if current.revision_id != hit.revision_id:
                    raise SnapshotChangedError(_STALE)
                title, body = current.title, current.content or ""
            where[hit.memory_id] = by_scope[scope]
            # Preserve the existing policy input boundary for multiline titles.
            found.append((hit.memory_id, title.replace("\n", " ") + "\n" + body))
        self.require(writer, store, spaces)
        return tuple(found), where
