# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
# BIO CE-7 candidate modification: licensing/provenance header added; behavior unchanged.

"""Transactional SQLite storage for explicit local memory operations."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
import uuid
from typing import Callable, Collection, Iterable, Iterator, Sequence
from urllib.parse import quote

from bio_ce.core.models import (
    MemoryNotFoundError,
    MemoryRevision,
    MemoryScope,
    RevisionConflictError,
    RevisionKind,
    SearchHit,
    SnapshotChangedError,
    SourceProvenance,
    ValidationError,
    normalize_timestamp,
    utc_now,
    validate_memory_id,
    validate_memory_text,
    validate_revision_id,
)
from bio_ce.db_diagnostics import watched
from bio_ce.retrieval.fts5 import FTS5Retriever
from bio_ce.storage import sidecars
from bio_ce.storage.sidecars import fold_in


_SCHEMA_VERSION = 1
INBOX_SUFFIX = ".inbox"
# Inbox items a suggestion used are kept aside here ("<space>.inbox.kept"), never deleted, so the suggestion can be
# undone. Not an inbox (no expiry, not listed or searched by hosts) and not a space: only a move back reaches them.
KEPT_SUFFIX = ".kept"


@dataclass(frozen=True, slots=True)
class PurgeResult:
    deleted: int
    checkpointed: bool


@dataclass(frozen=True, slots=True)
class RetractedMemory:
    """A retracted memory: ``last`` is its revision before the retraction (what it said), ``retracted_at`` when."""
    last: MemoryRevision
    retracted_at: str


@dataclass(frozen=True, slots=True)
class MetaSource:
    """The part of a revision's source that RevisionMeta carries."""
    source_type: str
    metadata: dict[str, object]


@dataclass(frozen=True, slots=True)
class RevisionMeta:
    """A revision without its title and text (v1.1 B): what bio_ce.dates needs, and where the memory is now.
    ``source`` holds only ``source_type`` and the author's kind and ``reverted_to``."""
    memory_id: str
    revision_id: str
    kind: RevisionKind
    recorded_at: str
    source: MetaSource
    scope: MemoryScope
    current: bool
    title: str | None = None
    content: str | None = None


class SQLiteMemoryStore:
    """An exact-scope, append-only revision store backed by SQLite FTS5.

    Writes are explicit method calls. The package has no agent hook, network
    service, automatic capture, or sharing route.
    """

    def __init__(self, path: str | Path, *, read_only: bool = False) -> None:
        self.path = str(path)
        self.read_only = read_only
        if self.path != ":memory:" and not read_only:
            Path(self.path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        if read_only:
            if self.path == ":memory:":
                raise ValueError("an in-memory database cannot be opened read-only")
            database_path = Path(self.path).expanduser().resolve()
            if not database_path.is_file():
                raise FileNotFoundError("read-only database does not exist")
            database_uri = f"file:{quote(database_path.as_posix(), safe='/:')}?mode=ro"
        else:
            database_uri = self.path
        self._lock = threading.RLock()
        self._together = 0
        self._closed = False
        # D-127 (owner 2026-11-22): a -wal left beside the file that BIO CE did not write for it is never applied;
        # LeftoverSidecarsError and nothing is opened or changed. A writable connection records its session first.
        self._session = sidecars.check(self.path, writable=not read_only) if self.path != ":memory:" else None
        self._connection = sqlite3.connect(
            database_uri,
            timeout=5.0,
            isolation_level=None,
            check_same_thread=False,
            uri=read_only,
        )
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._connection.execute("PRAGMA busy_timeout = 5000")
        self._connection.execute("PRAGMA temp_store = MEMORY")
        if not read_only:
            self._connection.execute("PRAGMA synchronous = FULL")
            # Freed space is overwritten with zeros. A connection setting only: nothing is stored in the file,
            # so older BIO CE versions open the database exactly as before.
            self._connection.execute("PRAGMA secure_delete = ON")
        if self.path != ":memory:" and not read_only:
            self._connection.execute("PRAGMA journal_mode = WAL")
        self._initialize_schema()
        if self._session is not None:
            self._session.opened(self._connection)

    def _initialize_schema(self) -> None:
        with self._lock:
            current_version = int(self._connection.execute("PRAGMA user_version").fetchone()[0])
            if self.read_only:
                tables = {
                    str(row[0])
                    for row in self._connection.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    ).fetchall()
                }
                if current_version != _SCHEMA_VERSION or not {
                    "memories", "revisions", "memory_fts"
                }.issubset(tables):
                    raise RuntimeError("read-only database does not contain a supported BIO CE schema")
                return
            if current_version not in (0, _SCHEMA_VERSION):
                raise RuntimeError(f"database schema {current_version} is not supported")
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS memories (
                    memory_id TEXT PRIMARY KEY,
                    project TEXT NOT NULL,
                    namespace TEXT NOT NULL,
                    current_revision_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(memory_id, project, namespace)
                );

                CREATE TABLE IF NOT EXISTS revisions (
                    revision_id TEXT PRIMARY KEY,
                    memory_id TEXT NOT NULL REFERENCES memories(memory_id),
                    revision_number INTEGER NOT NULL CHECK (revision_number > 0),
                    kind TEXT NOT NULL CHECK (kind IN ('assertion', 'revision', 'retraction')),
                    title TEXT NOT NULL,
                    content TEXT,
                    source_type TEXT NOT NULL,
                    source_ref TEXT NOT NULL,
                    source_metadata_json TEXT NOT NULL,
                    recorded_at TEXT NOT NULL,
                    valid_from TEXT,
                    valid_until TEXT,
                    previous_revision_id TEXT,
                    UNIQUE(memory_id, revision_number),
                    UNIQUE(revision_id, memory_id),
                    CHECK ((kind = 'retraction' AND content IS NULL)
                        OR (kind IN ('assertion', 'revision') AND content IS NOT NULL))
                );

                CREATE INDEX IF NOT EXISTS revisions_memory_order
                    ON revisions(memory_id, revision_number);

                -- v0.4.5 (owner approval 2026-11-19), added only: a space's list in its own order and its counts
                -- read that space's rows, not every memory (100,000 memories: the memory screen took 4.6 s and
                -- more). user_version stays 1: an older BIO CE checks only the version and the tables, never
                -- drops it, and SQLite keeps it up to date whatever version writes (rollback, then upgrade again).
                CREATE INDEX IF NOT EXISTS memories_scope_updated
                    ON memories(project, namespace, updated_at DESC, memory_id, current_revision_id);

                CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
                    memory_id UNINDEXED,
                    revision_id UNINDEXED,
                    project UNINDEXED,
                    namespace UNINDEXED,
                    title,
                    content,
                    tokenize = 'unicode61 remove_diacritics 2'
                );
                """
            )
            self._connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")

    def add(
        self,
        scope: MemoryScope,
        *,
        title: str,
        content: str,
        source: SourceProvenance,
        memory_id: str | None = None,
        recorded_at: str | datetime | None = None,
        valid_from: str | datetime | None = None,
        valid_until: str | datetime | None = None,
    ) -> MemoryRevision:
        title = validate_memory_text(title, "title", 512)
        content = validate_memory_text(content, "content", 100_000, allow_empty=True)
        resolved_id = validate_memory_id(memory_id or f"mem_{uuid.uuid4().hex}")
        recorded = normalize_timestamp(recorded_at, "recorded_at") or utc_now()
        start = normalize_timestamp(valid_from, "valid_from")
        end = normalize_timestamp(valid_until, "valid_until")
        _validate_interval(start, end)
        if not isinstance(scope, MemoryScope) or not isinstance(source, SourceProvenance):
            raise ValidationError("scope and source must use BIO CE model types")

        values = {
            "memory_id": resolved_id,
            "revision_number": 1,
            "kind": RevisionKind.ASSERTION.value,
            "title": title,
            "content": content,
            "source_type": source.source_type,
            "source_ref": source.source_ref,
            "source_metadata_json": source.to_json(),
            "recorded_at": recorded,
            "valid_from": start,
            "valid_until": end,
            "previous_revision_id": None,
        }
        revision_id = _revision_id(values)
        with self._write_transaction():
            try:
                self._connection.execute(
                    "INSERT INTO memories(memory_id, project, namespace, current_revision_id, created_at, updated_at) "
                    "VALUES (?, ?, ?, NULL, ?, ?)",
                    (resolved_id, scope.project, scope.namespace, recorded, recorded),
                )
            except sqlite3.IntegrityError as exc:
                raise RevisionConflictError("memory_id already exists") from exc
            self._insert_revision(values, scope, revision_id)
            self._connection.execute(
                "UPDATE memories SET current_revision_id = ? WHERE memory_id = ?",
                (revision_id, resolved_id),
            )
            row = self._connection.execute(
                "SELECT * FROM revisions WHERE revision_id = ?", (revision_id,)
            ).fetchone()
        return _row_to_revision(row, scope)

    def add_many(self, entries: Sequence[tuple[MemoryScope, str, str, SourceProvenance]]) -> list[MemoryRevision]:
        """Add several new memories in ONE transaction: all of them are stored, or none (an import chunk)."""
        prepared = []
        for scope, title, content, source in entries:
            if not isinstance(scope, MemoryScope) or not isinstance(source, SourceProvenance):
                raise ValidationError("scope and source must use BIO CE model types")
            title = validate_memory_text(title, "title", 512)
            content = validate_memory_text(content, "content", 100_000, allow_empty=True)
            memory_id = validate_memory_id(f"mem_{uuid.uuid4().hex}")
            recorded = utc_now()
            values = {
                "memory_id": memory_id, "revision_number": 1, "kind": RevisionKind.ASSERTION.value, "title": title,
                "content": content, "source_type": source.source_type, "source_ref": source.source_ref,
                "source_metadata_json": source.to_json(), "recorded_at": recorded, "valid_from": None,
                "valid_until": None, "previous_revision_id": None,
            }
            prepared.append((scope, values, _revision_id(values)))
        revisions: list[MemoryRevision] = []
        with self._write_transaction():
            for scope, values, revision_id in prepared:
                self._connection.execute(
                    "INSERT INTO memories(memory_id, project, namespace, current_revision_id, created_at, updated_at) "
                    "VALUES (?, ?, ?, NULL, ?, ?)",
                    (values["memory_id"], scope.project, scope.namespace, values["recorded_at"],
                     values["recorded_at"]),
                )
                self._insert_revision(values, scope, revision_id)
                self._connection.execute("UPDATE memories SET current_revision_id = ? WHERE memory_id = ?",
                                         (revision_id, values["memory_id"]))
                row = self._connection.execute("SELECT * FROM revisions WHERE revision_id = ?",
                                               (revision_id,)).fetchone()
                revisions.append(_row_to_revision(row, scope))
        return revisions

    def revise(
        self,
        scope: MemoryScope,
        memory_id: str,
        *,
        expected_revision_id: str,
        title: str,
        content: str,
        source: SourceProvenance,
        recorded_at: str | datetime | None = None,
        valid_from: str | datetime | None = None,
        valid_until: str | datetime | None = None,
    ) -> MemoryRevision:
        memory_id = validate_memory_id(memory_id)
        expected_revision_id = validate_revision_id(expected_revision_id)
        title = validate_memory_text(title, "title", 512)
        content = validate_memory_text(content, "content", 100_000, allow_empty=True)
        recorded = normalize_timestamp(recorded_at, "recorded_at") or utc_now()
        start = normalize_timestamp(valid_from, "valid_from")
        end = normalize_timestamp(valid_until, "valid_until")
        _validate_interval(start, end)
        if not isinstance(scope, MemoryScope) or not isinstance(source, SourceProvenance):
            raise ValidationError("scope and source must use BIO CE model types")

        with self._write_transaction():
            current = self._current_row(scope, memory_id)
            self._assert_expected_active(current, expected_revision_id)
            # "kept" (inbox items kept so a suggestion or a move can be undone) follows the memory to every later
            # revision unless this write sets it; otherwise an edit would leave them behind when it is deleted.
            if "kept" not in source.metadata:
                earlier = json.loads(current["source_metadata_json"] or "{}")
                if isinstance(earlier, dict) and earlier.get("kept"):
                    source = SourceProvenance(source.source_type, source.source_ref,
                                              {**source.metadata, "kept": earlier["kept"]})
            values = {
                "memory_id": memory_id,
                "revision_number": int(current["revision_number"]) + 1,
                "kind": RevisionKind.REVISION.value,
                "title": title,
                "content": content,
                "source_type": source.source_type,
                "source_ref": source.source_ref,
                "source_metadata_json": source.to_json(),
                "recorded_at": recorded,
                "valid_from": start,
                "valid_until": end,
                "previous_revision_id": expected_revision_id,
            }
            revision_id = _revision_id(values)
            self._insert_revision(values, scope, revision_id)
            self._connection.execute(
                "UPDATE memories SET current_revision_id = ?, updated_at = ? WHERE memory_id = ?",
                (revision_id, recorded, memory_id),
            )
            row = self._connection.execute(
                "SELECT * FROM revisions WHERE revision_id = ?", (revision_id,)
            ).fetchone()
        return _row_to_revision(row, scope)

    def retract(
        self,
        scope: MemoryScope,
        memory_id: str,
        *,
        expected_revision_id: str,
        source: SourceProvenance,
        recorded_at: str | datetime | None = None,
    ) -> MemoryRevision:
        memory_id = validate_memory_id(memory_id)
        expected_revision_id = validate_revision_id(expected_revision_id)
        recorded = normalize_timestamp(recorded_at, "recorded_at") or utc_now()
        if not isinstance(scope, MemoryScope) or not isinstance(source, SourceProvenance):
            raise ValidationError("scope and source must use BIO CE model types")

        with self._write_transaction():
            current = self._current_row(scope, memory_id)
            self._assert_expected_active(current, expected_revision_id)
            values = {
                "memory_id": memory_id,
                "revision_number": int(current["revision_number"]) + 1,
                "kind": RevisionKind.RETRACTION.value,
                "title": str(current["title"]),
                "content": None,
                "source_type": source.source_type,
                "source_ref": source.source_ref,
                "source_metadata_json": source.to_json(),
                "recorded_at": recorded,
                "valid_from": None,
                "valid_until": None,
                "previous_revision_id": expected_revision_id,
            }
            revision_id = _revision_id(values)
            self._insert_revision(values, scope, revision_id)
            self._connection.execute(
                "UPDATE memories SET current_revision_id = ?, updated_at = ? WHERE memory_id = ?",
                (revision_id, recorded, memory_id),
            )
            row = self._connection.execute(
                "SELECT * FROM revisions WHERE revision_id = ?", (revision_id,)
            ).fetchone()
        return _row_to_revision(row, scope)

    def restore_retracted(
        self,
        scope: MemoryScope,
        memory_id: str,
        *,
        expected_revision_id: str,
        target_revision_id: str,
        source: SourceProvenance,
    ) -> MemoryRevision:
        """Bring a retracted memory back (LLM-only stage 1, owner 2026-11-22): a new revision with the title and text
        of ``target_revision_id``, one of its earlier revisions. Only when the current revision is the retraction
        ``expected_revision_id``; nothing is rewritten, the history only grows (append-only, schema unchanged)."""
        memory_id = validate_memory_id(memory_id)
        expected_revision_id = validate_revision_id(expected_revision_id)
        target_revision_id = validate_revision_id(target_revision_id)
        if not isinstance(scope, MemoryScope) or not isinstance(source, SourceProvenance):
            raise ValidationError("scope and source must use BIO CE model types")
        recorded = utc_now()
        with self._write_transaction():
            current = self._current_row(scope, memory_id)
            if str(current["revision_id"]) != expected_revision_id:
                raise RevisionConflictError("expected revision is stale")
            if current["kind"] != RevisionKind.RETRACTION.value:
                raise MemoryNotFoundError("memory is not retracted")
            target = self._connection.execute(
                "SELECT * FROM revisions WHERE memory_id = ? AND revision_id = ?", (memory_id, target_revision_id)
            ).fetchone()
            if target is None or target["kind"] == RevisionKind.RETRACTION.value or target["content"] is None:
                raise MemoryNotFoundError("that revision is not one this memory can come back to")
            values = {
                "memory_id": memory_id,
                "revision_number": int(current["revision_number"]) + 1,
                "kind": RevisionKind.REVISION.value,
                "title": str(target["title"]),
                "content": str(target["content"]),
                "source_type": source.source_type,
                "source_ref": source.source_ref,
                "source_metadata_json": source.to_json(),
                "recorded_at": recorded,
                "valid_from": None,
                "valid_until": None,
                "previous_revision_id": expected_revision_id,
            }
            revision_id = _revision_id(values)
            self._insert_revision(values, scope, revision_id)
            self._connection.execute(
                "UPDATE memories SET current_revision_id = ?, updated_at = ? WHERE memory_id = ?",
                (revision_id, recorded, memory_id),
            )
            row = self._connection.execute("SELECT * FROM revisions WHERE revision_id = ?", (revision_id,)).fetchone()
        return _row_to_revision(row, scope)

    def read(
        self,
        scope: MemoryScope,
        memory_id: str,
        *,
        revision_id: str | None = None,
    ) -> MemoryRevision:
        memory_id = validate_memory_id(memory_id)
        if revision_id is not None:
            revision_id = validate_revision_id(revision_id)
        _validate_scope(scope)
        with self._read_transaction():
            current = self._current_row(scope, memory_id)
            if current["kind"] == RevisionKind.RETRACTION.value:
                raise MemoryNotFoundError("memory is unavailable in the requested scope")
            resolved_revision = revision_id or str(current["revision_id"])
            row = self._connection.execute(
                "SELECT * FROM revisions WHERE memory_id = ? AND revision_id = ?",
                (memory_id, resolved_revision),
            ).fetchone()
            if row is None:
                raise MemoryNotFoundError("memory is unavailable in the requested scope")
            revision = _row_to_revision(row, scope)
        self._verify_active_snapshot(
            scope,
            ((memory_id, revision.revision_id if revision_id is None else None),),
        )
        return revision

    def history(self, scope: MemoryScope, memory_id: str) -> tuple[MemoryRevision, ...]:
        memory_id = validate_memory_id(memory_id)
        _validate_scope(scope)
        with self._read_transaction():
            current = self._current_row(scope, memory_id)
            if current["kind"] == RevisionKind.RETRACTION.value:
                raise MemoryNotFoundError("memory is unavailable in the requested scope")
            current_revision_id = str(current["revision_id"])
            rows = self._connection.execute(
                "SELECT * FROM revisions WHERE memory_id = ? ORDER BY revision_number ASC",
                (memory_id,),
            ).fetchall()
            history = tuple(_row_to_revision(row, scope) for row in rows)
        self._verify_active_snapshot(scope, ((memory_id, current_revision_id),))
        return history

    def revisions_of(self, memory_ids: Sequence[str]) -> dict[str, tuple[MemoryRevision, ...]]:
        """v1.1 C (owner 2026-12-05): every revision of these memories, oldest first, in ONE query (for their dates,
        bio_ce.dates); memories that are not there are left out. The scope on each revision is where the memory is
        now. Reads only; no access check (callers pass ids they already read or found)."""
        wanted = [validate_memory_id(memory_id) for memory_id in dict.fromkeys(memory_ids)]
        if not wanted:
            return {}
        found: dict[str, list[MemoryRevision]] = {}
        with self._read_transaction():
            for start in range(0, len(wanted), 500):
                chunk = wanted[start:start + 500]
                rows = self._connection.execute(
                    "SELECT r.*, m.project AS memory_project, m.namespace AS memory_namespace FROM revisions AS r "
                    "JOIN memories AS m ON m.memory_id = r.memory_id "
                    f"WHERE r.memory_id IN ({', '.join('?' for _ in chunk)}) "
                    "ORDER BY r.memory_id, r.revision_number",
                    chunk,
                ).fetchall()
                for row in rows:
                    scope = MemoryScope(str(row["memory_project"]), str(row["memory_namespace"]))
                    found.setdefault(str(row["memory_id"]), []).append(_row_to_revision(row, scope))
        return {memory_id: tuple(items) for memory_id, items in found.items()}

    def revision_meta(self, scopes: Sequence[MemoryScope]) -> dict[str, list["RevisionMeta"]]:
        """v1.1 B (owner 2026-12-05, N5): the revisions of every memory in these scopes WITHOUT their text, oldest
        first, in one read transaction: enough for the memory's dates (bio_ce.dates) and its order in a list.
        Retracted memories are included (their current revision is a retraction); callers leave them out. Reads
        only; no access check; existing indexes only."""
        wanted = list(dict.fromkeys((scope.project, scope.namespace) for scope in scopes))
        if not wanted:
            return {}
        found: dict[str, list[RevisionMeta]] = {}
        scopes_by_key = {pair: MemoryScope(*pair) for pair in wanted}
        kinds = {kind.value: kind for kind in RevisionKind}
        empty: dict[str, object] = {}
        rows: list = []
        with self._read_transaction():
            # One query per space in one read transaction: with the spaces joined by OR, SQLite left the scope index
            # and took 3 s for 100,000 memories. Only the author of a revision that put an earlier text back matters
            # for the dates: the JSON is read only for rows that name reverted_to.
            for project, namespace in wanted:
                rows.extend(self._connection.execute(
                    "SELECT r.memory_id, r.revision_id, r.kind, r.recorded_at, r.source_type, "
                    "CASE WHEN instr(r.source_metadata_json, 'reverted_to') > 0 "
                    "THEN json_extract(r.source_metadata_json, '$.author.kind') END, "
                    "CASE WHEN instr(r.source_metadata_json, 'reverted_to') > 0 "
                    "THEN json_extract(r.source_metadata_json, '$.author.reverted_to') END, "
                    "m.project, m.namespace, r.revision_id = m.current_revision_id "
                    "FROM memories AS m JOIN revisions AS r ON r.memory_id = m.memory_id "
                    "WHERE m.project = ? AND m.namespace = ? ORDER BY r.memory_id, r.revision_number",
                    (project, namespace)).fetchall())
        for memory_id, revision_id, kind, recorded_at, source_type, author_kind, reverted_to, project, namespace, \
                current in rows:
            metadata = empty
            if author_kind is not None:
                author = {"kind": author_kind}
                if reverted_to is not None:
                    author["reverted_to"] = reverted_to
                metadata = {"author": author}
            found.setdefault(memory_id, []).append(RevisionMeta(
                memory_id=memory_id, revision_id=revision_id, kind=kinds[kind], recorded_at=recorded_at,
                source=MetaSource(source_type=source_type, metadata=metadata),
                scope=scopes_by_key[(project, namespace)], current=bool(current)))
        return found

    def memories_by_author(self, connection_id: str, *, start: str, end: str) -> list[str]:
        """Ids of memories (any space, current or retracted) with a revision an AI connection wrote, recorded in
        ``start`` <= recorded_at < ``end`` (LLM-only stage 2). Only the recorded author counts: revisions from before
        authors were recorded are never picked."""
        with self._read_transaction():
            rows = self._connection.execute(
                "SELECT DISTINCT memory_id FROM revisions WHERE recorded_at >= ? AND recorded_at < ? "
                "AND json_extract(source_metadata_json, '$.author.kind') = 'ai' "
                "AND json_extract(source_metadata_json, '$.author.connection_id') = ? ORDER BY memory_id",
                (start, end, str(connection_id)),
            ).fetchall()
        return [str(row[0]) for row in rows]

    def timeline(self, memory_id: str) -> tuple[MemoryScope, tuple[MemoryRevision, ...], str]:
        """A memory's space, every revision oldest first (a retraction included), and its current revision id."""
        memory_id = validate_memory_id(memory_id)
        with self._read_transaction():
            memory = self._connection.execute(
                "SELECT project, namespace, current_revision_id FROM memories WHERE memory_id = ?", (memory_id,)
            ).fetchone()
            if memory is None or memory["current_revision_id"] is None:
                raise MemoryNotFoundError("memory is unavailable in the requested scope")
            scope = MemoryScope(str(memory["project"]), str(memory["namespace"]))
            rows = self._connection.execute(
                "SELECT * FROM revisions WHERE memory_id = ? ORDER BY revision_number ASC", (memory_id,)
            ).fetchall()
        return scope, tuple(_row_to_revision(row, scope) for row in rows), str(memory["current_revision_id"])

    def retracted_history(self, scope: MemoryScope, memory_id: str) -> tuple[MemoryRevision, ...]:
        """Every revision of a retracted memory, the retraction last; only for forgetting it completely (v0.4.4).

        A retraction hides a memory but keeps what it said in its earlier revisions. Raises
        :class:`MemoryNotFoundError` unless the memory is in ``scope`` and retracted."""
        memory_id = validate_memory_id(memory_id)
        _validate_scope(scope)
        with self._read_transaction():
            current = self._current_row(scope, memory_id)
            if current["kind"] != RevisionKind.RETRACTION.value:
                raise MemoryNotFoundError("memory is not retracted")
            rows = self._connection.execute(
                "SELECT * FROM revisions WHERE memory_id = ? ORDER BY revision_number ASC",
                (memory_id,),
            ).fetchall()
            return tuple(_row_to_revision(row, scope) for row in rows)

    def list_retracted(self, scope: MemoryScope, *, limit: int = 100,
                       offset: int = 0) -> tuple[RetractedMemory, ...]:
        """Retracted memories in one exact scope, the latest retraction first, each with what it said last.

        Only so that the user can find a retracted memory and forget it completely (v0.4.4); search and every host
        tool keep ignoring retracted memories."""
        _validate_scope(scope)
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValidationError("limit must be an integer from 1 to 500")
        if type(offset) is not int or offset < 0:
            raise ValidationError("offset must be a non-negative integer")
        with self._read_transaction():
            rows = self._connection.execute(
                """SELECT last.*, retraction.recorded_at AS retracted_at
                   FROM memories AS m
                   JOIN revisions AS retraction ON retraction.revision_id = m.current_revision_id
                   JOIN revisions AS last ON last.revision_id = retraction.previous_revision_id
                   WHERE m.project = ? AND m.namespace = ? AND retraction.kind = 'retraction'
                   ORDER BY retraction.recorded_at DESC, m.memory_id ASC
                   LIMIT ? OFFSET ?""",
                (scope.project, scope.namespace, limit, offset),
            ).fetchall()
            return tuple(RetractedMemory(_row_to_revision(row, scope), str(row["retracted_at"])) for row in rows)

    def count_retracted(self, scope: MemoryScope) -> int:
        """How many memories in one exact scope are retracted (they can be forgotten completely)."""
        _validate_scope(scope)
        with self._read_transaction():
            row = self._connection.execute(
                """SELECT COUNT(*) FROM memories AS m
                   JOIN revisions AS r ON r.revision_id = m.current_revision_id
                   WHERE m.project = ? AND m.namespace = ? AND r.kind = 'retraction'""",
                (scope.project, scope.namespace),
            ).fetchone()
        return int(row[0])

    def list_current(
        self,
        scope: MemoryScope,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[MemoryRevision, ...]:
        """List current, non-retracted rows in one exact scope.

        Expired and not-yet-valid rows remain visible here so a user can manage
        them. Temporal filtering is reserved for search with an explicit
        ``valid_at`` instant.
        """
        _validate_scope(scope)
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValidationError("limit must be an integer from 1 to 500")
        if type(offset) is not int or offset < 0:
            raise ValidationError("offset must be a non-negative integer")
        with self._read_transaction():
            rows = self._connection.execute(
                """SELECT r.*
                   FROM memories AS m
                   JOIN revisions AS r ON r.revision_id = m.current_revision_id
                   WHERE m.project = ? AND m.namespace = ?
                     AND r.kind IN ('assertion', 'revision')
                   ORDER BY m.updated_at DESC, m.memory_id COLLATE BINARY ASC
                   LIMIT ? OFFSET ?""",
                (scope.project, scope.namespace, limit, offset),
            ).fetchall()
            revisions = tuple(_row_to_revision(row, scope) for row in rows)
        if revisions:
            self._verify_active_snapshot(
                scope,
                tuple((revision.memory_id, revision.revision_id) for revision in revisions),
            )
        return revisions

    def count_current(self, scope: MemoryScope) -> int:
        """Count current, non-retracted rows in one exact scope."""
        _validate_scope(scope)
        with self._read_transaction():
            row = self._connection.execute(
                """SELECT COUNT(*)
                   FROM memories AS m
                   JOIN revisions AS r ON r.revision_id = m.current_revision_id
                   WHERE m.project = ? AND m.namespace = ?
                     AND r.kind IN ('assertion', 'revision')""",
                (scope.project, scope.namespace),
            ).fetchone()
        return int(row[0])

    def data_version(self) -> int:
        """Observe other connections' commits. Only compare readings on this same open connection."""
        with self._lock:
            self._ensure_open()
            return int(self._connection.execute("PRAGMA data_version").fetchone()[0])

    def change_mark(self) -> tuple[int, str]:
        """Where the memories file stands now, for :meth:`current_changed_since`: the newest revision row and the time.

        D-164 follow-up (owner 2026-12-06): a save looks for the same and similar texts before it takes the write lock,
        and inside the lock checks only the memories that changed after this mark."""
        with self._read_transaction():
            row = self._connection.execute("SELECT COALESCE(MAX(rowid), 0) FROM revisions").fetchone()
        return int(row[0]), utc_now()

    def current_changed_since(self, mark: tuple[int, str], scopes: Sequence[MemoryScope], *,
                              title_matches: Callable[[str], bool] = lambda _title: True,
                              slack_seconds: float = 10.0) -> list[MemoryRevision]:
        """The current, non-retracted memories in ``scopes`` that changed after ``mark`` (:meth:`change_mark`) and
        whose title passes ``title_matches``.

        Changed means a revision row written after the mark (a new memory, a change, an undo) or ``updated_at`` no
        earlier than ``slack_seconds`` before the mark's time (a move between spaces writes no revision; the slack
        covers a clock set back a little). Reads the new rows by rowid and the recent ones through the
        memories_scope_updated index, titles first and whole revisions only for titles that pass: no table, column or
        index is added. Oldest change first."""
        last_row, at = mark
        since = (datetime.fromisoformat(at) - timedelta(seconds=slack_seconds)).isoformat(timespec="microseconds")
        wanted = {(scope.project, scope.namespace) for scope in scopes}
        for scope in scopes:
            _validate_scope(scope)
        titles = """SELECT m.memory_id, r.title FROM memories AS m
                    JOIN revisions AS r ON r.revision_id = m.current_revision_id
                    WHERE r.kind IN ('assertion', 'revision') AND """
        with self._read_transaction():
            chosen = {memory_id for memory_id, title in self._connection.execute(
                titles + """m.memory_id IN (SELECT memory_id FROM revisions WHERE rowid > ?)
                         AND (m.project, m.namespace) IN (
                             SELECT json_extract(value, '$[0]'), json_extract(value, '$[1]') FROM json_each(?))""",
                (last_row, json.dumps(sorted(wanted))))
                if title_matches(title)}
            for project, namespace in wanted:
                chosen.update(memory_id for memory_id, title in self._connection.execute(
                    titles + "m.project = ? AND m.namespace = ? AND m.updated_at >= ?", (project, namespace, since))
                    if title_matches(title))
            rows = [self._connection.execute(
                """SELECT r.*, m.project AS m_project, m.namespace AS m_namespace, m.updated_at AS m_updated
                   FROM memories AS m JOIN revisions AS r ON r.revision_id = m.current_revision_id
                   WHERE m.memory_id = ?""", (memory_id,)).fetchone() for memory_id in sorted(chosen)]
        rows = sorted((row for row in rows if row is not None and (row["m_project"], row["m_namespace"]) in wanted),
                      key=lambda row: (row["m_updated"], row["memory_id"]))
        return [_row_to_revision(row, MemoryScope(row["m_project"], row["m_namespace"])) for row in rows]

    def prepare_for_database_replacement(self) -> None:
        """Checkpoint WAL and fail if another connection still holds a snapshot."""
        self._ensure_open()
        if self.read_only:
            raise PermissionError("a read-only store cannot prepare a database replacement")
        with self._lock:
            if self._session is not None:
                done = self._session.checkpoint(self._connection, "TRUNCATE")
            else:
                result = self._connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                done = result is not None and int(result[0]) == 0
        if not done:
            raise RuntimeError("database is in use; close connected readers and retry")

    def purge(self, scope: MemoryScope, memory_ids: list[str] | tuple[str, ...]) -> PurgeResult:
        """Physically delete inbox items, as far as the app can; curated memories are retracted, or erased with
        :meth:`erase` when the user forgets them completely.

        1. One transaction deletes the items' revisions, search rows, and memory rows; secure_delete is on for
           this connection, so the freed space is overwritten.
        2. FTS5 'optimize' merges the search index, so no index segment keeps the deleted words.
        3. A TRUNCATE checkpoint folds the write-ahead log into the file and empties it. Another process that
           holds a snapshot (for example a connected MCP server) can block this; ``checkpointed`` is then False
           and :meth:`checkpoint` must be retried later.
        """
        _validate_scope(scope)
        if not is_inbox_namespace(scope.namespace):
            raise PermissionError("only inbox items (and inbox items kept for an undo) can be physically deleted; "
                                  "curated memories are retracted")
        return self._delete_rows(scope, memory_ids)

    def erase(self, scope: MemoryScope, memory_ids: list[str] | tuple[str, ...]) -> PurgeResult:
        """Forget completely (v0.4.4): physically delete curated memories, the same way :meth:`purge` deletes.

        Only a person asks for this (the desktop app); no host tool reaches it. Inbox items go through
        :meth:`purge`, so each path refuses the other's scopes.
        """
        _validate_scope(scope)
        if is_inbox_namespace(scope.namespace):
            raise PermissionError("inbox items are discarded with purge(); erase() is for curated memories")
        return self._delete_rows(scope, memory_ids)

    def _delete_rows(self, scope: MemoryScope, memory_ids: list[str] | tuple[str, ...]) -> PurgeResult:
        ids = sorted(set(memory_ids))
        deleted = 0
        with self._write_transaction():
            for memory_id in ids:
                row = self._connection.execute(
                    "SELECT 1 FROM memories WHERE memory_id = ? AND project = ? AND namespace = ?",
                    (memory_id, scope.project, scope.namespace),
                ).fetchone()
                if row is None:
                    continue
                self._connection.execute("DELETE FROM revisions WHERE memory_id = ?", (memory_id,))
                self._connection.execute("DELETE FROM memory_fts WHERE memory_id = ?", (memory_id,))
                self._connection.execute("DELETE FROM memories WHERE memory_id = ?", (memory_id,))
                deleted += 1
            if deleted:
                self._connection.execute("INSERT INTO memory_fts(memory_fts) VALUES ('optimize')")
        # An outer together() still owns this transaction. Its caller must
        # checkpoint after COMMIT before reporting a completed deletion.
        return PurgeResult(deleted, not self._together and self.checkpoint())

    def move(self, source: MemoryScope, target: MemoryScope, memory_ids: list[str] | tuple[str, ...]) -> int:
        """Move memories to another space in one transaction; ids, revisions, and history stay as they are.

        Only the memory rows and their search rows change scope. Curated memories stay curated and inbox items stay
        inbox items: a move never changes the stage.
        """
        _validate_scope(source)
        _validate_scope(target)
        kept = (source.namespace.endswith(KEPT_SUFFIX), target.namespace.endswith(KEPT_SUFFIX))
        if any(kept):
            inbox, aside = (source, target) if kept[1] else (target, source)
            if all(kept) or aside != MemoryScope(inbox.project, inbox.namespace + KEPT_SUFFIX) \
                    or not inbox.namespace.endswith(INBOX_SUFFIX):
                raise ValidationError("kept items move only between an inbox and its own kept area")
        elif source.namespace.endswith(INBOX_SUFFIX) != target.namespace.endswith(INBOX_SUFFIX):
            raise ValidationError("a move keeps the stage: curated to curated, inbox to inbox")
        if source == target:
            return 0
        ids = sorted(set(memory_ids))
        moved = 0
        stamp = utc_now()
        with self._write_transaction():
            for memory_id in ids:
                changed = self._connection.execute(
                    "UPDATE memories SET project = ?, namespace = ?, updated_at = ? "
                    "WHERE memory_id = ? AND project = ? AND namespace = ?",
                    (target.project, target.namespace, stamp, memory_id, source.project, source.namespace),
                ).rowcount
                if not changed:
                    continue
                self._connection.execute(
                    "UPDATE memory_fts SET project = ?, namespace = ? WHERE memory_id = ?",
                    (target.project, target.namespace, memory_id),
                )
                moved += 1
        return moved

    def checkpoint(self, *, wait: bool = True) -> bool:
        """TRUNCATE checkpoint; False while another connection still reads an older snapshot. ``wait=False``
        (before a backup) does not wait for the readers: a busy file is just left as it is."""
        self._ensure_open()
        if self.read_only or self.path == ":memory:":
            return True
        with self._lock:
            if self._session is not None:  # D-127: every change to the file is recorded
                return self._session.checkpoint(self._connection, "TRUNCATE", wait=wait)
            if not wait:
                return fold_in(self._connection)
            result = self._connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        return result is not None and int(result[0]) == 0

    def inbox_items(self) -> list[tuple[str, str, str, str]]:
        """(memory_id, project, namespace, created_at) of every current inbox item, in any space."""
        with self._read_transaction():
            rows = self._connection.execute(
                "SELECT memory_id, project, namespace, created_at FROM memories WHERE namespace LIKE ? "
                "AND current_revision_id IS NOT NULL", ("%" + INBOX_SUFFIX,)).fetchall()
        return [(str(r[0]), str(r[1]), str(r[2]), str(r[3])) for r in rows]

    def kept_items(self) -> list[tuple[str, MemoryScope]]:
        """(memory_id, scope) of every current item kept for an undo ("<space>.inbox.kept"), in any space."""
        with self._read_transaction():
            rows = self._connection.execute(
                "SELECT memory_id, project, namespace FROM memories WHERE namespace LIKE ? "
                "AND current_revision_id IS NOT NULL", ("%" + INBOX_SUFFIX + KEPT_SUFFIX,)).fetchall()
        return [(str(r[0]), MemoryScope(str(r[1]), str(r[2]))) for r in rows]

    def location(self, memory_id: str) -> tuple[str, str] | None:
        """(project, namespace) where a memory lives now, or None."""
        with self._read_transaction():
            row = self._connection.execute("SELECT project, namespace FROM memories WHERE memory_id = ?",
                                           (validate_memory_id(memory_id),)).fetchone()
        return (str(row[0]), str(row[1])) if row is not None else None

    def leave_inbox(self, inbox: MemoryScope, curated: MemoryScope, memory_ids: Iterable[str]) -> int:
        """v0.5 migration only (owner 2026-11-24, §5): inbox items become memories of the same space — the same ids,
        revisions and authors; only their stage changes. Kept areas are never touched."""
        _validate_scope(inbox)
        _validate_scope(curated)
        if not inbox.namespace.endswith(INBOX_SUFFIX) or inbox.namespace.endswith(KEPT_SUFFIX) \
                or curated != MemoryScope(inbox.project, inbox.namespace[: -len(INBOX_SUFFIX)]):
            raise ValidationError("leave_inbox moves an inbox item to its own space only")
        moved = 0
        stamp = utc_now()
        with self._write_transaction():
            for memory_id in sorted(set(memory_ids)):
                if self._connection.execute(
                        "UPDATE memories SET namespace = ?, updated_at = ? WHERE memory_id = ? AND project = ? "
                        "AND namespace = ?",
                        (curated.namespace, stamp, memory_id, inbox.project, inbox.namespace)).rowcount:
                    self._connection.execute("UPDATE memory_fts SET namespace = ? WHERE memory_id = ?",
                                             (curated.namespace, memory_id))
                    moved += 1
        return moved

    def marked_sensitive(self, scope: MemoryScope) -> set[str]:
        """Current memories in one scope whose source names sensitive labels (an import marks them, v0.4.3)."""
        _validate_scope(scope)
        with self._read_transaction():
            rows = self._connection.execute(
                """SELECT m.memory_id, r.source_metadata_json FROM memories AS m
                   JOIN revisions AS r ON r.revision_id = m.current_revision_id
                   WHERE m.project = ? AND m.namespace = ? AND r.kind IN ('assertion', 'revision')
                     AND r.source_metadata_json LIKE '%"sensitive"%'""",
                (scope.project, scope.namespace)).fetchall()
        found = set()
        for memory_id, metadata in rows:
            try:
                if json.loads(metadata).get("sensitive"):
                    found.add(str(memory_id))
            except (ValueError, AttributeError):
                continue
        return found

    def kept_locations(self, memory_ids: Iterable[str]) -> dict[str, MemoryScope]:
        """Where each of ``memory_ids`` is kept, for those in some space's kept area ("<space>.inbox.kept"); the
        others are left out. Kept items stay in the space they were kept in when their memory moves (v0.4.5 V4)."""
        ids = sorted({str(memory_id) for memory_id in memory_ids})
        found: dict[str, MemoryScope] = {}
        with self._read_transaction():
            for start in range(0, len(ids), 500):
                chunk = ids[start:start + 500]
                rows = self._connection.execute(
                    f"SELECT memory_id, project, namespace FROM memories WHERE memory_id IN "
                    f"({', '.join('?' for _ in chunk)}) AND namespace LIKE ? AND current_revision_id IS NOT NULL",
                    (*chunk, "%" + INBOX_SUFFIX + KEPT_SUFFIX)).fetchall()
                found.update({str(row[0]): MemoryScope(str(row[1]), str(row[2])) for row in rows})
        return found

    def kept_claims(self) -> dict[str, dict]:
        """memory_id -> source metadata of every current, non-retracted revision, in any space (inbox and kept areas
        included), whose metadata may name inbox items kept for it ("kept", or the "merged_from" / "from_inbox" of
        a suggestion result approved before "kept" was recorded). Read-only; the caller decides what names what."""
        with self._read_transaction():
            rows = self._connection.execute(
                """SELECT m.memory_id, r.source_metadata_json FROM memories AS m
                   JOIN revisions AS r ON r.revision_id = m.current_revision_id
                   WHERE r.kind IN ('assertion', 'revision')
                     AND (r.source_metadata_json LIKE '%"kept"%' OR r.source_metadata_json LIKE '%"suggestion"%')"""
            ).fetchall()
        claims: dict[str, dict] = {}
        for memory_id, metadata in rows:
            try:
                value = json.loads(metadata)
            except ValueError:
                continue
            if isinstance(value, dict):
                claims[str(memory_id)] = value
        return claims

    def created_dates(self, scope: MemoryScope) -> dict[str, str]:
        """memory_id -> when the memory was first saved, for one scope (exports use the first save day)."""
        _validate_scope(scope)
        with self._read_transaction():
            rows = self._connection.execute(
                "SELECT memory_id, created_at FROM memories WHERE project = ? AND namespace = ?",
                (scope.project, scope.namespace)).fetchall()
        return {str(row[0]): str(row[1]) for row in rows}

    def imported_with(self, batch_id: str) -> list[tuple[str, int | None]]:
        """(memory_id, line_no) of every memory whose first revision an import batch saved (read only).

        The batch row in control.sqlite3 is written after each chunk commits here, so a crash in between leaves
        items that carry the batch id but that the row does not name; this finds them from the saved source.
        """
        with self._read_transaction():
            rows = self._connection.execute(
                """SELECT r.memory_id, r.source_metadata_json FROM revisions AS r
                   JOIN memories AS m ON m.memory_id = r.memory_id
                   WHERE r.revision_number = 1 AND r.source_metadata_json LIKE ?""",
                (f'%"batch_id":"{batch_id}"%',)).fetchall()  # SourceProvenance.to_json: compact separators
        found = []
        for memory_id, metadata in rows:
            try:
                data = json.loads(metadata)
            except ValueError:
                continue
            if isinstance(data, dict) and data.get("batch_id") == batch_id:
                line = data.get("line_no")
                found.append((str(memory_id), int(line) if isinstance(line, int) else None))
        return found

    def made_by(self, scope: MemoryScope, source_ref: str) -> list[tuple[str, str]]:
        """(memory_id, revision_id) of every revision in ``scope`` written with ``source_ref``, oldest first.

        Read only. A review approval writes its revision with the review item as its source ref; after a crash
        before the item was marked approved, this tells that the change is already there (DAY 2026-11-19).
        """
        _validate_scope(scope)
        with self._read_transaction():
            rows = self._connection.execute(
                """SELECT r.memory_id, r.revision_id FROM revisions AS r
                   JOIN memories AS m ON m.memory_id = r.memory_id
                   WHERE m.project = ? AND m.namespace = ? AND r.source_ref = ?
                   ORDER BY r.recorded_at, r.revision_number""",
                (scope.project, scope.namespace, source_ref)).fetchall()
        return [(str(row[0]), str(row[1])) for row in rows]

    def inventory(self) -> list[tuple[str, str, str]]:
        """Every memory's (memory_id, project, namespace), for restore bookkeeping."""
        with self._read_transaction():
            rows = self._connection.execute("SELECT memory_id, project, namespace FROM memories").fetchall()
        return [(str(row[0]), str(row[1]), str(row[2])) for row in rows]

    def read_many(
        self,
        scope: MemoryScope,
        memory_ids: Sequence[str],
    ) -> tuple[MemoryRevision, ...]:
        """Read 1-100 current memories and reject any snapshot stale at final check.

        The data snapshot is established by the first current-row SELECT.
        A second read transaction validates every selected revision immediately
        before returning. A concurrent revision or retraction committed before
        that final validation fails the whole read closed.
        """
        _validate_scope(scope)
        if isinstance(memory_ids, (str, bytes)) or not isinstance(memory_ids, Sequence):
            raise ValidationError("memory_ids must be a sequence of IDs")
        if not 1 <= len(memory_ids) <= 100:
            raise ValidationError("read_many requires between 1 and 100 memory IDs")
        resolved_ids = tuple(validate_memory_id(memory_id) for memory_id in memory_ids)
        with self._read_transaction():
            revisions: list[MemoryRevision] = []
            for memory_id in resolved_ids:
                current = self._current_row(scope, memory_id)
                if current["kind"] == RevisionKind.RETRACTION.value:
                    raise MemoryNotFoundError("memory is unavailable in the requested scope")
                revisions.append(_row_to_revision(current, scope))
        self._verify_active_snapshot(
            scope,
            tuple((revision.memory_id, revision.revision_id) for revision in revisions),
        )
        return tuple(revisions)

    def search(
        self,
        scope: MemoryScope,
        query: str,
        *,
        limit: int = 10,
        valid_at: str | datetime | None = None,
        exclude: Collection[str] = (),
    ) -> tuple[SearchHit, ...]:
        """``exclude`` (v1.2): memory ids left out before the limit (see ``FTS5Retriever.search``)."""
        _validate_scope(scope)
        if not isinstance(query, str) or len(query) > 8192:
            raise ValidationError("query must be text of at most 8192 characters")
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValidationError("limit must be an integer from 1 to 50")
        timestamp = normalize_timestamp(valid_at, "valid_at") or utc_now()
        with self._read_transaction():
            hits = FTS5Retriever(self._connection).search(
                scope, query, limit=limit, valid_at=timestamp, exclude=frozenset(map(str, exclude))
            )
        if hits:
            self._verify_active_snapshot(
                scope,
                tuple((hit.memory_id, hit.revision_id) for hit in hits),
            )
        return hits

    def search_by_scope(
        self,
        scopes: Sequence[MemoryScope],
        query: str,
        *,
        limit: int,
        valid_at: str | datetime | None = None,
        exclude: Collection[str] = (),
    ) -> tuple[tuple[MemoryScope, SearchHit], ...]:
        """Rank independently in each supplied scope, retaining first-occurrence scope order."""
        requested = tuple(scopes)
        for scope in requested:
            _validate_scope(scope)
        if not isinstance(query, str) or len(query) > 8192:
            raise ValidationError("query must be text of at most 8192 characters")
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValidationError("limit must be an integer from 1 to 50")
        if not requested:
            return ()
        timestamp = normalize_timestamp(valid_at, "valid_at") or utc_now()
        with self._read_transaction():
            found = FTS5Retriever(self._connection).search_by_scope(
                requested, query, limit=limit, valid_at=timestamp, exclude=frozenset(map(str, exclude))
            )
        self._verify_scoped_hits(found)
        return found

    def search_scopes(
        self,
        scopes: Sequence[MemoryScope],
        query: str,
        *,
        limit: int = 10,
        valid_at: str | datetime | None = None,
        exclude: Collection[str] = (),
    ) -> tuple[tuple[MemoryScope, SearchHit], ...]:
        """``search`` over several scopes, ranked together in one query (v1.2; see ``FTS5Retriever.search_scopes``).
        Each hit comes with its scope."""
        for scope in scopes:
            _validate_scope(scope)
        if not isinstance(query, str) or len(query) > 8192:
            raise ValidationError("query must be text of at most 8192 characters")
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValidationError("limit must be an integer from 1 to 50")
        timestamp = normalize_timestamp(valid_at, "valid_at") or utc_now()
        with self._read_transaction():
            found = FTS5Retriever(self._connection).search_scopes(
                tuple(scopes), query, limit=limit, valid_at=timestamp, exclude=frozenset(map(str, exclude))
            )
        self._verify_scoped_hits(found)
        return found

    def _verify_scoped_hits(self, found: Sequence[tuple[MemoryScope, SearchHit]]) -> None:
        by_scope: dict[MemoryScope, list[tuple[str, str]]] = {}
        for scope, hit in found:
            by_scope.setdefault(scope, []).append((hit.memory_id, hit.revision_id))
        for scope, pairs in by_scope.items():
            self._verify_active_snapshot(scope, tuple(pairs))

    def count_matches(
        self,
        scope: MemoryScope,
        query: str,
        *,
        valid_at: str | datetime | None = None,
        exclude: Collection[str] = (),
    ) -> int:
        """How many current memories of ``scope`` ``search`` would find for ``query``, without a limit (v1.2)."""
        _validate_scope(scope)
        if not isinstance(query, str) or len(query) > 8192:
            raise ValidationError("query must be text of at most 8192 characters")
        timestamp = normalize_timestamp(valid_at, "valid_at") or utc_now()
        with self._read_transaction():
            return FTS5Retriever(self._connection).count(
                scope, query, valid_at=timestamp, exclude=frozenset(map(str, exclude))
            )

    def search_many(
        self,
        scope: MemoryScope,
        queries: Sequence[str],
        *,
        limit: int = 10,
        valid_at: str | datetime | None = None,
    ) -> list[tuple[SearchHit, ...]]:
        """``search`` for each query, in one read transaction at one time; the same hits, in the same order.

        For many queries at once (the import preview, DAY 2026-11-19 item C): each search word is looked up once
        for all of them instead of once per query.
        """
        _validate_scope(scope)
        queries = list(queries)
        if any(not isinstance(query, str) or len(query) > 8192 for query in queries):
            raise ValidationError("query must be text of at most 8192 characters")
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValidationError("limit must be an integer from 1 to 50")
        timestamp = normalize_timestamp(valid_at, "valid_at") or utc_now()
        with self._read_transaction():
            results = FTS5Retriever(self._connection).search_many(scope, queries, limit=limit, valid_at=timestamp)
        active = tuple(dict.fromkeys((hit.memory_id, hit.revision_id) for hits in results for hit in hits))
        if active:
            self._verify_active_snapshot(scope, active)
        return results

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                if self._session is not None:  # D-127 a: a normal close leaves no -wal behind (recorded)
                    self._session.checkpoint(self._connection, "TRUNCATE", wait=False)
                self._connection.close()
                self._closed = True
                if self._session is not None:
                    self._session.end()

    def __enter__(self) -> "SQLiteMemoryStore":
        self._ensure_open()
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()

    @contextmanager
    def together(self) -> Iterator[None]:
        """Several changes as one transaction: all of them are committed, or none (DAY 2026-11-19 item B).

        Writes and reads inside the block join it. An exception rolls back every change made inside it; so does
        a crash before the block ends, since nothing is committed until then.
        """
        with self._write_transaction():
            self._together = getattr(self, "_together", 0) + 1
            try:
                yield
            finally:
                self._together -= 1

    @contextmanager
    def _write_transaction(self) -> Iterator[None]:
        # D-114 a: a serious SQLite error here is recorded (error code, the files' sizes and times; no text).
        with watched(self.path, "memories.write"), self._lock:
            self._ensure_open()
            if self.read_only:
                raise PermissionError("memory store was opened read-only")
            if getattr(self, "_together", 0):
                yield  # part of an outer together(): it commits or rolls back
                return
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                yield
                self._connection.commit()
            except BaseException:
                # A failed COMMIT may leave pending revisions and a reserved
                # writer lock on a long-lived desktop handle.
                if self._connection.in_transaction:
                    try:
                        self._connection.rollback()
                    except BaseException:
                        self._connection.close()
                        raise
                raise
            if self._session is not None:
                self._session.after_commit(self._connection)

    @contextmanager
    def _read_transaction(self) -> Iterator[None]:
        with watched(self.path, "memories.read"), self._lock:
            self._ensure_open()
            if getattr(self, "_together", 0):
                yield  # reads inside together() see its own uncommitted changes
                return
            self._connection.execute("BEGIN")
            try:
                yield
            except Exception:
                self._connection.rollback()
                raise
            else:
                self._connection.commit()

    def _current_row(self, scope: MemoryScope, memory_id: str) -> sqlite3.Row:
        row = self._connection.execute(
            """SELECT r.* FROM memories AS m
               JOIN revisions AS r ON r.revision_id = m.current_revision_id
               WHERE m.memory_id = ? AND m.project = ? AND m.namespace = ?""",
            (memory_id, scope.project, scope.namespace),
        ).fetchone()
        if row is None:
            raise MemoryNotFoundError("memory is unavailable in the requested scope")
        return row

    def _verify_active_snapshot(
        self,
        scope: MemoryScope,
        expected_revisions: Sequence[tuple[str, str | None]],
    ) -> None:
        """Fail closed if selected content changed or became unavailable.

        The first SELECT in this validation transaction is the read operation's
        final freshness linearization point. A write committed before it is
        observed here; a write committed afterward is ordered after this read.
        """
        with self._read_transaction():
            for memory_id, expected_revision_id in expected_revisions:
                try:
                    current = self._current_row(scope, memory_id)
                except MemoryNotFoundError as exc:
                    raise SnapshotChangedError(
                        "memory changed during read; retry the request"
                    ) from exc
                if current["kind"] == RevisionKind.RETRACTION.value:
                    raise SnapshotChangedError(
                        "memory changed during read; retry the request"
                    )
                if (
                    expected_revision_id is not None
                    and str(current["revision_id"]) != expected_revision_id
                ):
                    raise SnapshotChangedError(
                        "memory changed during read; retry the request"
                    )

    def _assert_expected_active(self, current: sqlite3.Row, expected_revision_id: str) -> None:
        if str(current["revision_id"]) != expected_revision_id:
            raise RevisionConflictError("expected revision is stale")
        if current["kind"] == RevisionKind.RETRACTION.value:
            raise MemoryNotFoundError("memory is unavailable in the requested scope")

    def _insert_revision(
        self,
        values: dict[str, object],
        scope: MemoryScope,
        revision_id: str,
    ) -> None:
        self._connection.execute(
            """INSERT INTO revisions(
                   revision_id, memory_id, revision_number, kind, title, content,
                   source_type, source_ref, source_metadata_json, recorded_at,
                   valid_from, valid_until, previous_revision_id
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                revision_id,
                values["memory_id"],
                values["revision_number"],
                values["kind"],
                values["title"],
                values["content"],
                values["source_type"],
                values["source_ref"],
                values["source_metadata_json"],
                values["recorded_at"],
                values["valid_from"],
                values["valid_until"],
                values["previous_revision_id"],
            ),
        )
        if values["content"] is not None:
            self._connection.execute(
                "INSERT INTO memory_fts(memory_id, revision_id, project, namespace, title, content) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    values["memory_id"], revision_id, scope.project, scope.namespace,
                    values["title"], values["content"],
                ),
            )

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("memory store is closed")


def is_inbox_namespace(namespace: str) -> bool:
    """An inbox ("<space>.inbox") or the items kept aside from one ("<space>.inbox.kept"); else curated."""
    return namespace.endswith(INBOX_SUFFIX) or namespace.endswith(INBOX_SUFFIX + KEPT_SUFFIX)


def _validate_scope(scope: MemoryScope) -> None:
    if not isinstance(scope, MemoryScope):
        raise ValidationError("scope must be a MemoryScope")


def _validate_interval(start: str | None, end: str | None) -> None:
    if start is not None and end is not None and end <= start:
        raise ValidationError("valid_until must be later than valid_from")


def _revision_id(values: dict[str, object]) -> str:
    canonical = json.dumps(
        values, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return "rev_" + hashlib.sha256(canonical).hexdigest()


def _row_to_revision(row: sqlite3.Row, scope: MemoryScope) -> MemoryRevision:
    source = SourceProvenance(
        source_type=str(row["source_type"]),
        source_ref=str(row["source_ref"]),
        metadata=json.loads(row["source_metadata_json"]),
    )
    return MemoryRevision(
        memory_id=str(row["memory_id"]),
        revision_id=str(row["revision_id"]),
        revision_number=int(row["revision_number"]),
        kind=RevisionKind(str(row["kind"])),
        scope=scope,
        title=str(row["title"]),
        content=None if row["content"] is None else str(row["content"]),
        source=source,
        recorded_at=str(row["recorded_at"]),
        valid_from=None if row["valid_from"] is None else str(row["valid_from"]),
        valid_until=None if row["valid_until"] is None else str(row["valid_until"]),
        previous_revision_id=(
            None if row["previous_revision_id"] is None else str(row["previous_revision_id"])
        ),
    )


__all__ = ["INBOX_SUFFIX", "KEPT_SUFFIX", "PurgeResult", "RetractedMemory", "RevisionMeta", "SQLiteMemoryStore",
           "is_inbox_namespace"]
