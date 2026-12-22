# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""One volatile, ordered authority stream for explicitly approved replacements.

This is a current-only reader. Its trusted owner supplies a complete snapshot
per epoch for one repository and connection, including lifecycle invalidations.
Never use request-local search filters as authority updates. No persistence.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
import math
from threading import Lock

from bio_ce.core.models import validate_memory_id, validate_revision_id
from bio_ce.project_state import Evidence
from bio_ce.supersession import Change, Projection, RankResult, RankStatus, Refused, Rights


def _checked(live: Callable[[], Rights]) -> Rights:
    try:
        view = live()
        if (type(view) is not Rights or type(view.epoch) is not int or view.epoch < 0
                or type(view.readable) is not frozenset or type(view.writable) is not frozenset):
            raise Refused()
        for entries in (view.readable, view.writable):
            seen = set()
            for ref in entries:
                if (type(ref) is not Evidence or type(ref.space) is not str or not ref.space
                        or type(ref.memory_id) is not str or type(ref.revision_id) is not str
                        or ref.memory_id in seen):
                    raise Refused()
                validate_memory_id(ref.memory_id)
                validate_revision_id(ref.revision_id)
                seen.add(ref.memory_id)
        if not view.writable <= view.readable:
            raise Refused()
        return view
    except Exception:
        raise Refused() from None


class LatestEvidence:
    def __init__(self, live: Callable[[], Rights], confirm: Callable[[Change], bool]) -> None:
        self._live = live
        self._accepted: Rights | None = _checked(live)
        self._updates = Lock()
        self._displaced: set[Evidence] = set()
        self._graph = Projection(self._snapshot, confirm)

    def _snapshot(self) -> Rights:
        # An unconsumed lifecycle change invalidates even a direct-only response.
        accepted = self._accepted
        try:
            current = _checked(self._live)
            if accepted is None or current != accepted or accepted is not self._accepted:
                raise Refused()
            return accepted
        except Exception:
            raise Refused() from None

    @property
    def generation(self) -> int:
        return self._graph.generation

    def advance(self, *, invalidated: tuple[Evidence, ...] = (),
                edits: tuple[tuple[Evidence, Evidence], ...] = ()) -> None:
        """Consume exactly one trusted epoch, even if its visible set is unchanged.

        Supply withdrawn, moved or revoked prior references in invalidated when
        the same interval also restored them. A gap requires reconciliation.
        Only a trusted repository owner can attest an authorized ordinary edit
        with uninterrupted identity, eligibility and membership. Never derive
        edits from matching IDs, host arguments or a pair of snapshots alone.
        Missing attestation retains strict revision matching.
        """
        with self._updates:
            before = self._accepted
            after = _checked(self._live)
            if (before is None or after.epoch != before.epoch + 1
                    or type(invalidated) is not tuple or type(edits) is not tuple
                    or any(type(ref) is not Evidence or ref not in before.readable for ref in invalidated)):
                raise Refused()

            carry: dict[Evidence, Evidence] = {}
            for pair in edits:
                if type(pair) is not tuple or len(pair) != 2:
                    raise Refused()
                old, new = pair
                if (type(old) is not Evidence or type(new) is not Evidence
                        or old not in before.readable or new not in after.readable
                        or old.memory_id != new.memory_id or old.space != new.space or old == new
                        or old in carry or old in invalidated or new in self._displaced):
                    raise Refused()
                carry[old] = new

            # Gate new work before retiring edges. Approval callbacks are never
            # invoked under the update lock. Projection rechecks in-flight work.
            self._accepted = None
            by_id = {ref.memory_id: ref for ref in after.readable}
            retire = {ref.memory_id: ref for ref in invalidated}
            for old in before.readable - after.readable:
                replacement = by_id.get(old.memory_id)
                if replacement is None or replacement.space != old.space:
                    retire[old.memory_id] = old
                else:
                    # A rollback can never count as an ordinary edit.
                    self._displaced.add(old)
                    if replacement in self._displaced:
                        retire[old.memory_id] = old
            for ref in retire.values():
                self._graph.withdraw(ref)
            if carry:
                self._graph._carry_edits(carry)
            self._accepted = after

    def apply(self, request: Change) -> int:
        """Delegate authorization, confirmation, idempotency and whole-graph depth checks."""
        return self._graph.apply(request)

    def current(self, ref: Evidence) -> Evidence | None:
        """An explicit read may never silently switch IDs."""
        if type(ref) is not Evidence:
            return None
        result = self.search(ref.space, lambda: ((ref, 1.0),), limit=1)
        return ref if result == (ref,) else None

    def search(
        self,
        space: str,
        acquire: Callable[[], Iterable[tuple[Evidence, float]]],
        *,
        limit: int = 10,
        budget: int = 200,
        scan_limit: int = 4096,
    ) -> tuple[Evidence, ...]:
        """Compatibility only. Empty rows do not certify absence or a valid grant."""
        return self.search_checked(space, acquire, limit=limit, budget=budget, scan_limit=scan_limit).rows

    def search_checked(
        self,
        space: str,
        acquire: Callable[[], Iterable[tuple[Evidence, float]]],
        *,
        limit: int = 10,
        budget: int = 200,
        scan_limit: int = 4096,
    ) -> RankResult:
        """Resolve a complete bounded stream, then cut. No partial result on overflow.

        The provider must search authorized entry points before any final cut,
        signal incomplete acquisition by raising and supply higher-is-better
        scores. Only eligible rows spend budget. A separate absolute scan
        limit protects against a faulty provider that never stops yielding.
        """
        if (type(space) is not str or not space or type(limit) is not int or not 1 <= limit <= 50
                or type(budget) is not int or budget <= 0
                or type(scan_limit) is not int or scan_limit <= 0):
            return RankResult(RankStatus.UNAVAILABLE)
        try:
            initial = self._snapshot()
            generation = self.generation
            candidates = []
            for index, (ref, value) in enumerate(acquire()):
                if (index >= scan_limit or type(ref) is not Evidence or type(ref.space) is not str
                        or type(ref.memory_id) is not str or type(ref.revision_id) is not str):
                    return RankResult(RankStatus.UNAVAILABLE)
                if ref.space != space or ref not in initial.readable:
                    continue
                if len(candidates) >= budget or type(value) not in (int, float) or not math.isfinite(value):
                    return RankResult(RankStatus.UNAVAILABLE)
                candidates.append((ref, value))
            if self._snapshot() is not initial or self.generation != generation:
                return RankResult(RankStatus.INVALIDATED)
            ranked = self._graph.rank_checked(candidates, limit=limit)
            if self._snapshot() is not initial or self.generation != generation:
                return RankResult(RankStatus.INVALIDATED)
            return ranked
        except Exception:
            return RankResult(RankStatus.UNAVAILABLE)
