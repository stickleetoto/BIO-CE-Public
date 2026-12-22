# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Current replacement events in one already migrated memories repository.

The trusted owner supplies one authority epoch (including mapping, policy and
grant changes), never a request's search subset. The same owner coordinates
control-side authorization across commit. Neither a host argument nor a saved
event grants authority. No schema creation or historical reconstruction here.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from contextlib import contextmanager
import math
import re
import secrets
from uuid import uuid4

from bio_ce.core.models import MemoryScope, normalize_timestamp, utc_now
from bio_ce.latest_evidence import _checked
from bio_ce.project_state import Evidence
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from bio_ce.supersession import (
    MAX_EDGES, Action, Change, RankResult, RankStatus, Refused, Rights, _Edge, _check_depth,
)


_ACTORS = ("user_app", "codex", "claude")
_OPERATION = re.compile(r"[0-9a-f]{32}")


class _Changed(Exception):
    pass


class _View:
    """A short-lived projection over one SQLite snapshot. Never cache it across calls."""

    def __init__(self, store, rights, scope_of):
        self.db = store._connection
        self.rights = rights
        self.scope_of = scope_of
        self.now = utc_now()
        self.boundary = None
        self._valid = {}
        self._edges = {}

    def eligible(self, ref: Evidence) -> bool:
        if type(ref) is not Evidence or ref not in self.rights.readable:
            return False
        if ref not in self._valid:
            scope = self.scope_of(ref.space)
            if type(scope) is not MemoryScope:
                raise Refused()
            row = self.db.execute(
                """SELECT r.valid_from, r.valid_until FROM memories m
                   JOIN revisions r ON r.revision_id=m.current_revision_id AND r.memory_id=m.memory_id
                   WHERE m.memory_id=? AND m.project=? AND m.namespace=? AND r.revision_id=?
                     AND r.kind IN ('assertion','revision')""",
                (ref.memory_id, scope.project, scope.namespace, ref.revision_id)).fetchone()
            self._valid[ref] = False
            if row is not None:
                start, end = (normalize_timestamp(value, "validity") for value in row)
                for bound in (start, end):
                    if bound and self.now < bound and (not self.boundary or bound < self.boundary):
                        self.boundary = bound
                self._valid[ref] = (not start or start <= self.now) and (not end or self.now < end)
        return self._valid[ref]

    def check_time(self):
        now = utc_now()
        if now < self.now or (self.boundary and now >= self.boundary):
            raise _Changed()

    def edge(self, key: str):
        """None means independent. An empty pair is a durable stop, never a terminal."""
        if key in self._edges:
            return self._edges[key]
        row = self.db.execute(
            """SELECT c.event_seq, c.dst, c.usable, e.src, e.src_rev, e.dst AS target, e.dst_rev,
                      e.action, e.space, e.recorded_at, e.effective_at, e.actor, e.confirmed_by, e.link
               FROM replacement_current c LEFT JOIN replacement_event e ON e.seq=c.event_seq
               WHERE c.src=?""", (key,)).fetchone()
        if row is None:
            last = self.db.execute(
                "SELECT action FROM replacement_event WHERE src=? ORDER BY seq DESC LIMIT 1", (key,)
            ).fetchone()
            if last is not None and last[0] != "reactivate":
                raise Refused()
        elif row["event_seq"] is not None:
            if (row["src"] != key or row["target"] != row["dst"] or not row["dst_rev"]
                    or row["action"] not in ("link", "reconfirm") or not row["link"]
                    or row["actor"] not in _ACTORS or row["confirmed_by"] != "user_app"
                    or normalize_timestamp(row["recorded_at"], "recorded") > self.now
                    or normalize_timestamp(row["effective_at"], "effective") > self.now):
                raise Refused()
            if self.db.execute("SELECT 1 FROM replacement_event WHERE src=? AND seq>? LIMIT 1",
                               (key, row["event_seq"])).fetchone():
                raise Refused()
        elif row["usable"] or row["dst"] is not None:
            raise Refused()
        self._edges[key] = row
        return row

    def terminal(self, entry: Evidence, exclude=frozenset()) -> Evidence | None:
        current = entry
        visited = set()
        while current.memory_id not in exclude and self.eligible(current):
            key = current.memory_id
            if key in visited:
                raise Refused()
            edge = self.edge(key)
            if edge is None:
                return current
            if (not edge["usable"] or edge["space"] != entry.space
                    or edge["src_rev"] != current.revision_id):
                return None
            if len(visited) >= MAX_EDGES:
                raise Refused()
            visited.add(key)
            current = Evidence(entry.space, edge["dst"], edge["dst_rev"])
        return None

    def ranked(self, hits, budget, exclude=frozenset()):
        best = {}
        eligible = 0
        for ref, score in hits:
            if type(ref) is not Evidence:
                raise Refused()
            endpoint = self.terminal(ref, exclude)
            if endpoint is None:
                continue
            eligible += 1
            if ((budget is not None and eligible > budget)
                    or type(score) not in (int, float) or not math.isfinite(score)):
                raise Refused()
            # Opt-in proposal: best permitted route, direct match first on a tie.
            order = (-score, endpoint != ref, endpoint.memory_id)
            if endpoint not in best or order < best[endpoint]:
                best[endpoint] = order
        return [(ref, -best[ref][0]) for ref in sorted(best, key=best.__getitem__)]


class ReplacementStore:
    def __init__(self, store: SQLiteMemoryStore, access: Callable[[], Rights], *,
                 scope_of: Callable[[str], MemoryScope]) -> None:
        ensure_schema(store)
        self._store = store
        self._access = access
        self._scope_of = scope_of
        self._stamp = None
        self._generation = 0

    def _observe(self):
        # Event seq may be reused after erasure. The nonce is valid only on
        # this open repository and authority stream, including local writes.
        rights = _checked(self._access)
        with self._store._lock:
            db = self._store._connection
            stamp = (db, db.total_changes, self._store.data_version(), rights)
            if stamp != self._stamp:
                self._stamp = stamp
                self._generation = secrets.randbits(128)
            return self._generation, rights

    @property
    def generation(self) -> int:
        return self._observe()[0]

    @contextmanager
    def _read_view(self):
        generation, rights = self._observe()
        with self._store._read_transaction():
            view = _View(self._store, rights, self._scope_of)
            yield view
        if generation != self.generation:
            raise _Changed()
        view.check_time()

    def current(self, ref: Evidence) -> Evidence | None:
        result = self.current_checked((ref,))
        return result.rows[0] if result.rows else None

    def current_checked(self, refs: Iterable[Evidence]) -> RankResult:
        """Filter an ordered explicit list without redirecting any ID."""
        try:
            with self._read_view() as view:
                rows = tuple(ref for ref in refs if view.eligible(ref) and view.edge(ref.memory_id) is None)
            return RankResult(RankStatus.COMPLETE, rows)
        except _Changed:
            return RankResult(RankStatus.INVALIDATED)
        except Exception:
            return RankResult(RankStatus.UNAVAILABLE)

    def rank_checked(self, hits: Iterable[tuple[Evidence, float]], *, limit: int = 10,
                     budget: int | None = None) -> RankResult:
        try:
            if (type(limit) is not int or not 1 <= limit <= 50
                    or (budget is not None and (type(budget) is not int or budget <= 0))):
                raise Refused()
            start = self.generation
            entries = tuple(hits)  # external providers run outside the repository lock
            with self._read_view() as view:
                ranked = view.ranked(entries, budget)
            if self.generation != start:
                raise _Changed()
            return RankResult(RankStatus.COMPLETE, tuple(ref for ref, _ in ranked[:limit]))
        except _Changed:
            return RankResult(RankStatus.INVALIDATED)
        except Exception:
            return RankResult(RankStatus.UNAVAILABLE)

    def _plan(self, view, change, actor, confirmed_by):
        if (type(change) is not Change or type(change.request_id) is not str
                or not _OPERATION.fullmatch(change.request_id) or type(change.expected) is not int
                or type(change.action) is not Action or type(change.sources) is not tuple or not change.sources
                or type(actor) is not str or actor not in _ACTORS
                or type(confirmed_by) is not str or confirmed_by != "user_app"):
            raise Refused()
        action, target, previous = change.action, change.target, change.previous
        if ((target is not None) != (action in (Action.LINK, Action.REPLACE, Action.RECONFIRM))
                or (previous is not None) != (action in (Action.REPLACE, Action.CANCEL))):
            raise Refused()
        ends = change.sources + tuple(ref for ref in (target, previous) if ref is not None)
        if (any(type(ref) is not Evidence or ref not in view.rights.writable or not view.eligible(ref)
                for ref in ends) or len({ref.space for ref in ends}) != 1
                or len({ref.memory_id for ref in ends}) != len(ends)):
            raise Refused()

        events = []
        for source in change.sources:
            if previous is not None:
                events.append((source, "cancel", previous))
            if action is not Action.CANCEL:
                events.append((source, "link" if action is Action.REPLACE else action.name.lower(), target))
        prior = view.db.execute(
            """SELECT src, src_rev, action, dst, dst_rev, space, actor, confirmed_by
               FROM replacement_event WHERE operation=? ORDER BY seq""", (change.request_id,)).fetchall()
        if prior:
            if [tuple(row) for row in prior] != [
                    (src.memory_id, src.revision_id, kind, dst.memory_id if dst else None,
                     dst.revision_id if dst else None, src.space, actor, confirmed_by)
                    for src, kind, dst in events]:
                raise Refused()
            return None  # complete, identical receipt, after checking live authorization

        if change.expected != self.generation:
            raise Refused()
        destination = view.edge(target.memory_id) if target else None
        if destination is not None and (action is not Action.RECONFIRM or not destination["usable"]):
            raise Refused()
        graph = {}
        for row in view.db.execute("SELECT src FROM replacement_current WHERE dst IS NOT NULL"):
            edge = view.edge(row[0])
            graph[row[0]] = _Edge(Evidence(edge["space"], row[0], edge["src_rev"]),
                                  Evidence(edge["space"], edge["dst"], edge["dst_rev"]))
        for source in change.sources:
            key = source.memory_id
            edge = view.edge(key)
            if action is Action.LINK:
                if edge is not None:
                    raise Refused()
            elif action is Action.REACTIVATE:
                if edge is None or edge["dst"] is not None:
                    raise Refused()
            else:
                old = graph.get(key)
                if old is None or not old.connects(source, previous or target):
                    raise Refused()
                if action is Action.RECONFIRM and edge["usable"] and old == _Edge(source, target):
                    raise Refused()
            graph.pop(key, None)
            if target:
                graph[key] = _Edge(source, target)
        _check_depth(graph)
        return events

    def apply(self, change: Change, *, actor: str, confirmed_by: str,
              confirm: Callable[[Change], bool]) -> int:
        """The trusted app reviews the entire immutable mutation outside the write lock."""
        try:
            if self._store.read_only or getattr(self._store, "_together", 0):
                raise Refused()
            with self._read_view() as view:
                plan = self._plan(view, change, actor, confirmed_by)
            if plan is None:
                return self.generation
            if confirm(change) is not True:
                raise Refused()
            with self._store._write_transaction():
                generation, rights = self._observe()
                if generation != change.expected or rights != view.rights:
                    raise Refused()
                fresh = _View(self._store, rights, self._scope_of)
                if self._plan(fresh, change, actor, confirmed_by) != plan:
                    raise Refused()
                for source, kind, target in plan:
                    self._record(fresh, change.request_id, source, kind, target, actor, confirmed_by)
                fresh.check_time()
                if _checked(self._access) != rights:
                    raise Refused()
            return self.generation
        except Exception:
            raise Refused() from None

    @staticmethod
    def _record(view, operation, source, kind, target, actor, confirmed_by):
        db = view.db
        key = source.memory_id
        previous = db.execute(
            "SELECT seq, link FROM replacement_event WHERE src=? ORDER BY seq DESC LIMIT 1", (key,)
        ).fetchone()
        link = uuid4().hex if kind == "link" else None
        if kind in ("cancel", "reconfirm"):
            link = previous["link"]
        cursor = db.execute(
            """INSERT INTO replacement_event
               (operation, link, space, src, src_rev, dst, dst_rev, prior, action, recorded_at,
                effective_at, actor, confirmed_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (operation, link, source.space, key, source.revision_id, target.memory_id if target else None,
             target.revision_id if target else None, previous["seq"] if previous else None, kind,
             view.now, view.now, actor, confirmed_by))
        if kind == "reactivate":
            db.execute("DELETE FROM replacement_current WHERE src=?", (key,))
        else:
            live = kind != "cancel"
            db.execute(
                """INSERT INTO replacement_current(src,event_seq,dst,usable) VALUES (?,?,?,?)
                   ON CONFLICT(src) DO UPDATE SET event_seq=excluded.event_seq,
                   dst=excluded.dst,usable=excluded.usable""",
                (key, cursor.lastrowid if live else None, target.memory_id if live else None, int(live)))
