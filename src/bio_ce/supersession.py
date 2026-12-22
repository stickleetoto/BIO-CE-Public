# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Volatile projection of explicitly approved replacements. Never changes memory content.

The authority supplies exact, current, valid, unflagged and authorized revisions from one
repository. Only the trusted lifecycle owner reports withdrawals. No database or host API.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum, auto
import math
from threading import RLock

from bio_ce.project_state import Evidence


MAX_EDGES = 32


class Refused(Exception):
    """The same result for unavailable data and disallowed relationships."""


class Action(Enum):
    LINK = auto()
    REPLACE = auto()
    CANCEL = auto()
    REACTIVATE = auto()
    RECONFIRM = auto()


class RankStatus(Enum):
    COMPLETE = auto()
    INVALIDATED = auto()
    UNAVAILABLE = auto()


@dataclass(frozen=True, slots=True, repr=False)
class RankResult:
    """Internal only. Only a COMPLETE empty result represents a verified miss."""

    status: RankStatus
    rows: tuple[Evidence, ...] = ()


@dataclass(frozen=True, slots=True, repr=False)
class Rights:
    epoch: int
    readable: frozenset[Evidence]
    writable: frozenset[Evidence]


@dataclass(frozen=True, slots=True, repr=False)
class Change:
    request_id: str
    expected: int
    action: Action
    sources: tuple[Evidence, ...]
    target: Evidence | None = None
    previous: Evidence | None = None


@dataclass(frozen=True, slots=True, repr=False)
class _Edge:
    source: Evidence
    target: Evidence

    def connects(self, source: Evidence, target: Evidence) -> bool:
        # Repair addresses an existing pair. Authorization and approval still
        # bind the exact live revisions, never a caller-supplied historical row.
        return (self.source.space == source.space and self.source.memory_id == source.memory_id
                and self.target.space == target.space and self.target.memory_id == target.memory_id)


def _check_depth(edges: dict[str, _Edge]) -> None:
    # Include all predecessors, not just the changed tail. No traversal may skip an edge.
    for start in edges:
        key = start
        visited = set()
        while key in edges:
            if key in visited or len(visited) >= MAX_EDGES:
                raise Refused()
            visited.add(key)
            key = edges[key].target.memory_id


class Projection:
    def __init__(self, rights: Callable[[], Rights], confirm: Callable[[Change], bool]) -> None:
        self._rights = rights
        self._confirm = confirm
        self._edges: dict[str, _Edge] = {}
        self._retired: set[str] = set()
        self._withdrawn: set[str] = set()
        # A removed destination can be explicitly repaired only in its original
        # space. This is never a traversable edge or a source of read authority.
        self._repairable: dict[str, tuple[str, str]] = {}
        self._receipts: dict[str, tuple[Change, int]] = {}
        self._lock = RLock()
        self._generation = 0

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    def _snapshot(self) -> Rights:
        try:
            rights = self._rights()
        except Exception:
            raise Refused() from None
        if (type(rights) is not Rights or type(rights.epoch) is not int or rights.epoch < 0
                or type(rights.readable) is not frozenset or type(rights.writable) is not frozenset):
            raise Refused()
        return rights

    def _authorize(self, request: Change, rights: Rights) -> None:
        if (type(request) is not Change or type(request.request_id) is not str
                or not 1 <= len(request.request_id) <= 128 or type(request.expected) is not int
                or type(request.action) is not Action or type(request.sources) is not tuple or not request.sources):
            raise Refused()
        ends = request.sources + tuple(x for x in (request.target, request.previous) if x is not None)
        if any(type(e) is not Evidence or e not in rights.readable or e not in rights.writable for e in ends):
            raise Refused()
        if len({e.space for e in ends}) != 1 or len({e.memory_id for e in ends}) != len(ends):
            raise Refused()

    def _plan(self, request: Change) -> tuple[dict[str, _Edge], set[str], set[str]]:
        if request.expected != self._generation:
            raise Refused()
        edges = self._edges.copy()
        retired = self._retired.copy()
        withdrawn = self._withdrawn.copy()
        action, target, previous = request.action, request.target, request.previous
        if (target is not None) != (action in (Action.LINK, Action.REPLACE, Action.RECONFIRM)):
            raise Refused()
        if (previous is not None) != (action in (Action.REPLACE, Action.CANCEL)):
            raise Refused()
        for source in request.sources:
            key = source.memory_id
            edge = edges.get(key)
            renewing = action is Action.RECONFIRM and edge is not None
            if target is not None and target.memory_id in retired:
                # An existing intermediate may retain its predecessor. Never
                # create a new link to a suppressed or withdrawn destination.
                if not renewing or target.memory_id not in edges:
                    raise Refused()
            if previous is not None:
                if edge is None or not edge.connects(source, previous):
                    raise Refused()
                del edges[key]
            elif renewing:
                if not edge.connects(source, target) or edge == _Edge(source, target):
                    raise Refused()
            elif edge is not None:
                raise Refused()
            elif action is Action.RECONFIRM:
                if self._repairable.get(key) != (target.space, target.memory_id):
                    raise Refused()
            if action is Action.REACTIVATE:
                if key not in retired:
                    raise Refused()
                retired.remove(key)
                withdrawn.discard(key)
                continue
            if key in withdrawn or (key in retired and action is Action.LINK):
                raise Refused()
            if action is Action.RECONFIRM and key not in retired:
                raise Refused()
            retired.add(key)  # cancellation ends the link, never the suppression
            if target is not None:
                edges[key] = _Edge(source, target)
        _check_depth(edges)
        return edges, retired, withdrawn

    def apply(self, request: Change) -> int:
        """Confirm the whole mutation, then recheck the generation and all endpoints atomically."""
        with self._lock:
            before = self._snapshot()
            self._authorize(request, before)
            prior = self._receipts.get(request.request_id)
            if prior is not None:
                if prior[0] != request:
                    raise Refused()
                return prior[1]
            self._plan(request)
        try:
            accepted = self._confirm(request)
        except Exception:
            raise Refused() from None
        with self._lock:
            if accepted is not True or before != self._snapshot():
                raise Refused()
            edges, retired, withdrawn = self._plan(request)
            self._edges, self._retired, self._withdrawn = edges, retired, withdrawn
            for source in request.sources:
                self._repairable.pop(source.memory_id, None)
            self._generation += 1
            self._receipts[request.request_id] = request, self._generation
            return self._generation

    def withdraw(self, revision: Evidence) -> None:
        """Consume a trusted withdrawal event. A later restore cannot recreate removed edges."""
        self._withdraw_many({revision.memory_id})

    def _withdraw_many(self, keys: set[str]) -> None:
        """Classify all endpoints against the same graph before removing any edges."""
        with self._lock:
            affected = self._retired & keys
            for source, edge in tuple(self._edges.items()):
                target = edge.target
                if target.memory_id in keys:
                    affected.add(target.memory_id)
                    if source not in keys:
                        self._repairable[source] = (target.space, target.memory_id)
                if source in keys or target.memory_id in keys:
                    del self._edges[source]
            for key in affected:
                self._repairable.pop(key, None)
            self._retired.update(affected)
            self._withdrawn.update(affected)
            self._generation += len(keys)

    def _carry_edits(self, edits: dict[Evidence, Evidence]) -> None:
        """Only the trusted lifecycle adapter may supply validated ordinary edits.

        Preserve original approvals in receipts. Exact keys keep an older, already
        broken edge from inheriting a later edit. No link is created or restored.
        """
        with self._lock:
            edges = {
                key: _Edge(edits.get(edge.source, edge.source), edits.get(edge.target, edge.target))
                for key, edge in self._edges.items()
            }
            if edges != self._edges:
                self._edges = edges
                self._generation += 1

    def _terminal(self, start: Evidence, rights: Rights) -> Evidence | None:
        current = start
        visited = set()
        while True:
            if current not in rights.readable or current.memory_id in visited:
                return None
            edge = self._edges.get(current.memory_id)
            if edge is None:
                return None if current.memory_id in self._retired else current
            if (len(visited) >= MAX_EDGES or edge.source != current or edge.target.space != start.space
                    or current.memory_id in self._withdrawn):
                return None
            visited.add(current.memory_id)
            current = edge.target

    def rank(self, hits: Iterable[tuple[Evidence, float]], *, limit: int = 10) -> tuple[Evidence, ...]:
        """Compatibility view. Never infer absence or authorize writes from this tuple."""
        return self.rank_checked(hits, limit=limit).rows

    def rank_checked(
        self, hits: Iterable[tuple[Evidence, float]], *, limit: int = 10, budget: int | None = None,
    ) -> RankResult:
        """Charge each eligible route before deduplication. Never return a partial result."""
        if (type(limit) is not int or not 1 <= limit <= 50
                or (budget is not None and (type(budget) is not int or budget <= 0))):
            return RankResult(RankStatus.UNAVAILABLE)
        eligible = 0
        try:
            with self._lock:
                generation = self._generation
                rights = self._snapshot()
            best: dict[Evidence, tuple[float, bool, str]] = {}
            # Do not block a writer while waiting for an external hit provider.
            for entry, score in hits:
                if type(entry) is not Evidence:
                    return RankResult(RankStatus.UNAVAILABLE)
                if entry not in rights.readable:
                    continue
                with self._lock:
                    if self._generation != generation:
                        return RankResult(RankStatus.INVALIDATED)
                    terminal = self._terminal(entry, rights)
                if terminal is not None:
                    eligible += 1
                    if ((budget is not None and eligible > budget)
                            or type(score) not in (int, float) or not math.isfinite(score)):
                        return RankResult(RankStatus.UNAVAILABLE)
                    order = (-score, terminal != entry, terminal.memory_id)
                    if terminal not in best or order < best[terminal]:
                        best[terminal] = order
            ranked = tuple(sorted(best, key=best.__getitem__)[:limit])
            with self._lock:
                if rights != self._snapshot() or self._generation != generation:
                    return RankResult(RankStatus.INVALIDATED)
                return RankResult(RankStatus.COMPLETE, ranked)
        except Exception:
            return RankResult(RankStatus.UNAVAILABLE)
