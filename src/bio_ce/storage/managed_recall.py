# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Request-local, read-only authority for the managed MCP current-memory tools."""

from __future__ import annotations

from collections.abc import Iterable
import sqlite3

from bio_ce.control_store import ControlStoreError

from bio_ce.core.models import MemoryScope, SnapshotChangedError, utc_now
from bio_ce.project_state import Evidence
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.storage.current_recall import CurrentRecall
from bio_ce.storage.replacement_store import ReplacementStore
from bio_ce.supersession import RankStatus, Rights


def current_for_move(store, space, revision):
    """Check just the candidate under the caller's space and writer locks.

    Never call the ordinary request access checker from a control transaction.
    The enclosing move has already checked both spaces, the token and flags.
    """
    ref = Evidence(space.space_id, revision.memory_id, revision.revision_id)
    rights = Rights(0, frozenset((ref,)), frozenset())
    links = ReplacementStore(store, lambda: rights, scope_of={space.space_id: space.curated}.__getitem__)
    result = links.current_checked((ref,))
    if result.status is not RankStatus.COMPLETE:
        raise SnapshotChangedError()
    return bool(result.rows)


class PeerCommit(SnapshotChangedError):
    """A different data version. Only a completed side-effect-free read may be compared again."""


class ReadFence:
    """Bind reply formatting and any question receipt to one pair of open handles."""

    def __init__(self, store, control, connection_id):
        self._store = store
        self._control = control
        self._connection_id = connection_id
        self._stamp = control.access_stamp() if control is not None else None
        self._version = store.data_version()
        self._question = None
        self.compare_again = self.comparing = False
        self._continuity = None
        self._targets = []
        self._boundary = None

    def validate(self):
        if (self._store.data_version() != self._version
                or (self._control is not None and self._control.access_stamp() != self._stamp)):
            raise PeerCommit()

    def watch_read(self):
        """Additional vetoes for a second observation, never a substitute for live authorization."""
        if self._control is None or self._connection_id is None:
            return
        control, cid = self._control, self._connection_id
        with control._lock:
            db = control._connection

            def rows(sql, args=()):
                return tuple(map(tuple, db.execute(sql, args)))

            # Explicit Personal access has no persistent permission generation. A loss and
            # restoration could otherwise look identical. Decline the optional comparison.
            grants = rows("SELECT space_id,can_read,can_write FROM connection_spaces "
                          "WHERE connection_id=? ORDER BY space_id", (cid,))
            if any(key == PERSONAL_SPACE.space_id for key, _, _ in grants):
                return
            authority = (
                grants,
                rows("SELECT all_projects,updated_at FROM connection_settings WHERE connection_id=?", (cid,)),
                rows("SELECT space_id,project,display_name,archived_at FROM spaces ORDER BY space_id"),
                rows("SELECT key,value,updated_at FROM app_settings "
                     "WHERE key='personal_enabled' OR key GLOB 'archive.*' ORDER BY key"),
                rows("SELECT seq FROM sqlite_sequence WHERE name='memory_flags'"),
                rows("SELECT flag_id FROM memory_flags WHERE status='open' ORDER BY flag_id"),
                rows("SELECT MAX(rowid) FROM space_moves"),
            )
        self._started = utc_now()
        self._continuity = authority
        self.validate()

    def observe(self, rows):
        """Bind only the returned IDs to their authorized scopes before formatting."""
        if self._continuity is None:
            return
        grouped = {}
        for scope, revision in rows:
            grouped.setdefault(scope, {})[revision.memory_id] = revision.revision_id
            for bound in (revision.valid_from, revision.valid_until):
                if bound and bound > self._started and (not self._boundary or bound < self._boundary):
                    self._boundary = bound
        if not grouped:
            return
        # Moving out and back retains the revision ID and may have no control history.
        # Fence the metadata read itself so a late move cannot become the baseline.
        self.validate()
        with self._store._read_transaction():
            for scope, expected in grouped.items():
                keys = list(expected)
                for start in range(0, len(keys), 500):
                    batch = keys[start:start + 500]
                    marks = ",".join("?" for _ in batch)
                    sql = ("SELECT memory_id,current_revision_id,updated_at FROM memories "
                           f"WHERE project=? AND namespace=? AND memory_id IN ({marks})")
                    params = (scope.project, scope.namespace, *batch)
                    heads = {key: (rev, moved) for key, rev, moved in self._store._connection.execute(sql, params)}
                    for key in batch:
                        head = heads.get(key)
                        if head is None or head[0] != expected[key]:
                            raise SnapshotChangedError()
                        self._targets.append((scope, key, *head))
        self.validate()

    def allow_comparison(self):
        if self._continuity is None or self.comparing or self._question is not None:
            raise SnapshotChangedError()
        self.compare_again = True

    def compare(self, first, *, complete=False):
        now = utc_now()
        if (self._continuity is None or self._continuity != first._continuity
                or self._store is not first._store or self._control is not first._control
                or self._stamp[:2] != first._stamp[:2] or now < first._started
                or (first._boundary and now >= first._boundary)
                or (complete and self._targets != first._targets)):
            raise SnapshotChangedError()
        self.comparing = True

    def matching_notices(self, result, names, marks, current=None):
        """Keep the duplicate refusal. Do not recommend an obsolete, marked or inaccessible record."""
        def safe(row):
            key = row["memory_id"]
            location = self._store.location(key)
            if not location:
                return False
            scope = MemoryScope(*location)
            if scope not in names or key in marks or (current is not None and not current(scope, key)):
                return False
            latest = self._store.read(scope, key)
            return ((row.get("existing_space", row.get("space")) == names[scope])
                    and (row.get("revision_id", latest.revision_id) == latest.revision_id)
                    and (row.get("title", latest.title), row.get("content", latest.content))
                    == (latest.title, latest.content))

        response = dict(result)
        if result.get("status") == "already_exists" and ("memory_id" not in result or not safe(result)):
            response = {"status": "already_exists",
                        "next_step": "An earlier record matched. Review its history in BIO CE."}
        elif result.get("similar"):
            response["similar"] = [row for row in result["similar"] if safe(row)]
            if not response["similar"]:
                response.pop("similar")
                response.pop("next_step", None)
        self.validate()
        return response

    def noting(self, flag_id):
        self._question = flag_id

    def finish(self, asked):
        """Mark a question only after formatting. Account for exactly one local control write."""
        self.validate()
        if self._question is None:
            return
        handle, count, version = self._stamp
        try:
            self._control.mark_flag_asked(self._question, self._connection_id)
        except (ControlStoreError, sqlite3.Error):
            # A failed advisory write must not conceal an unrelated change.
            self.validate()
        else:
            self._stamp = (handle, count + 1, version)
            self.validate()
        asked.append(self._question)


class ManagedRecall(ReadFence):
    """One request only. Keep both handles alive through final response formatting."""

    def __init__(self, store, control, connection_id: str, check):
        super().__init__(store, control, connection_id)
        self._check = check
        self._grant = check()
        if not self._grant or not self._grant.can_read or self._grant.connection_id != connection_id:
            raise SnapshotChangedError()
        self._now = utc_now()
        self._boundary = None
        self._spaces = {}
        self._names = {}
        for space in (*control.spaces(), PERSONAL_SPACE):
            if control.space_access(connection_id, space)[0]:
                if space.curated in self._spaces:
                    raise SnapshotChangedError()
                self._spaces[space.curated] = space.space_id
                self._names[space.curated] = space.display_name
        self._flags = {row["memory_id"]: row["revision_id"] for row in control.open_flags()}
        self.validate()

    def validate(self):
        super().validate()
        if self._check() != self._grant:
            raise SnapshotChangedError()
        now = utc_now()
        if now < self._now or (self._boundary and now >= self._boundary):
            raise SnapshotChangedError()

    def _reader(self, scopes: Iterable[MemoryScope], *, memory_id=None, exclude_flags=True):
        self.validate()
        refs = {}
        mapping = {}
        # Collect exact pointers, never titles, previews, metadata or historical bodies.
        # A request-local restricted view cannot alter any durable replacement state.
        with self._store._read_transaction():
            for scope in dict.fromkeys(scopes):
                space_id = self._spaces.get(scope)
                if space_id is None:
                    raise SnapshotChangedError()
                mapping[space_id] = scope
                query = """SELECT m.memory_id, m.current_revision_id, r.valid_from, r.valid_until
                           FROM memories m JOIN revisions r
                           ON m.current_revision_id=r.revision_id AND m.memory_id=r.memory_id
                           WHERE m.project=? AND m.namespace=? AND r.kind IN ('assertion','revision')"""
                params = (scope.project, scope.namespace)
                if memory_id is not None:
                    query += " AND m.memory_id=?"
                    params += (memory_id,)
                for key, revision, start, end in self._store._connection.execute(query, params):
                    if exclude_flags and key in self._flags:
                        continue
                    for bound in (start, end):
                        if bound and bound > self._now and (not self._boundary or bound < self._boundary):
                            self._boundary = bound
                    refs[key] = Evidence(space_id, key, revision)
        self.validate()
        rights = Rights(0, frozenset(refs.values()), frozenset())

        def access():
            self.validate()
            return rights

        links = ReplacementStore(self._store, access, scope_of=mapping.__getitem__)
        return links, refs

    def search(self, scopes, query, limit, *, exclude=()):
        links, _ = self._reader(scopes)
        result = CurrentRecall(self._store, links).search_checked(scopes, query, limit=limit, exclude=exclude)
        if result.status is not RankStatus.COMPLETE:
            raise SnapshotChangedError()
        return result

    def visible_ids(self, scopes):
        links, refs = self._reader(scopes)
        result = links.current_checked(refs.values())
        if result.status is not RankStatus.COMPLETE:
            raise SnapshotChangedError()
        return {ref.memory_id for ref in result.rows}

    def current(self, scope, memory_id):
        # An explicit ID remains available for correcting a flag. Its wrong
        # marker is attached by the read tool. Never redirect a retired ID.
        links, refs = self._reader((scope,), memory_id=memory_id, exclude_flags=False)
        result = links.current_checked(refs.values())
        if result.status is not RankStatus.COMPLETE:
            raise SnapshotChangedError()
        return bool(result.rows)

    def marked(self, scope, memory_id):
        return self._flags.get(memory_id) if scope in self._spaces else None

    def questions(self, flags):
        return {key: flag for key, flag in flags.items()
                if self.current(MemoryScope(flag["project"], flag["namespace"]), key)}

    def notice(self, result):
        return self.matching_notices(result, self._names, self._flags, self.current)


class RecallView:
    """The narrow store interface used by start and prompt rendering, scoped to one request."""

    def __init__(self, store, reader):
        self._store, self._reader = store, reader
        self._ids = {}

    def _visible(self, scope):
        if scope not in self._ids:
            self._ids[scope] = self._reader.visible_ids([scope])
        return self._ids[scope]

    def count_current(self, scope):
        return len(self._visible(scope))

    def list_current(self, scope, *, limit):
        ids = self._visible(scope)
        out = []
        offset = 0
        while len(out) < min(limit, len(ids)):
            page = self._store.list_current(scope, limit=100, offset=offset)
            out.extend(row for row in page if row.memory_id in ids)
            if len(page) < 100:
                break
            offset += len(page)
        return tuple(out[:limit])

    def search(self, scope, terms, *, limit, exclude):
        return [hit for _, hit in self._reader.search([scope], terms, limit, exclude=exclude).rows]

    def read(self, scope, memory_id):
        if memory_id not in self._visible(scope):
            raise SnapshotChangedError()
        return self._store.read(scope, memory_id)

    def revisions_of(self, ids):
        return self._store.revisions_of(ids)
