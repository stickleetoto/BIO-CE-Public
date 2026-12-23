# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""In-process review of proposed project state. No persistence, IPC, or automatic approval.

One queue belongs to one trusted login. The host may only *propose*. Only a trusted
reviewer may edit and request a decision. The view callback must read authoritative
permissions for both parties and the current revision, or return None. A future writer
must check them again and compare-and-swap under its own locks. An approval is not a write.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import Enum, auto
from hashlib import sha256
import math
from threading import RLock
import time
from uuid import UUID, uuid4

from bio_ce.project_state import Change, Evidence, ProjectState, changes


class Decision(Enum):
    APPROVE = auto()
    REJECT = auto()


class Reason(Enum):
    UNAVAILABLE = auto()
    EXPIRED = auto()
    DENIED = auto()
    CONFLICT = auto()
    UNKNOWN = auto()  # Trusted owner only. Commit may have succeeded.


class Unavailable(Exception):
    """A local status for the reviewer. Untrusted callers get no further detail."""

    def __init__(self, reason: Reason = Reason.UNAVAILABLE) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True, repr=False)
class Binding:
    principal: str
    repository: str
    space: str
    connection: str
    session: str
    server: str
    app: str
    permission_epoch: int

    def valid(self) -> bool:
        return (type(self.permission_epoch) is int and self.permission_epoch >= 0
                and all(type(key) is str and 0 < len(key) <= 128 and key.strip() == key
                        for key in (self.principal, self.repository, self.space, self.connection,
                                    self.session, self.server, self.app)))


@dataclass(frozen=True, slots=True, repr=False)
class View:
    binding: Binding
    revision: str | None
    current: ProjectState | None
    sources: frozenset[Evidence]  # readable, current and unflagged, pending a trusted review
    filtered: bool = False  # a validated base exists but has no displayable state
    withdrawn: bool = False


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class Ticket:
    request_id: UUID = field(default_factory=uuid4)


@dataclass(frozen=True, slots=True, repr=False)
class Review:
    ticket: Ticket
    binding: Binding
    base_revision: str | None
    proposed: ProjectState
    diff: tuple[Change, ...]
    generation: int
    deadline: float
    filtered: bool = False
    withdrawn: bool = False


@dataclass(frozen=True, slots=True, repr=False)
class Approval:
    ticket: Ticket
    binding: Binding
    base_revision: str | None
    original_digest: bytes
    generation: int
    deadline: float
    payload: bytes


@dataclass(slots=True, repr=False)
class _Pending:
    review: Review
    original_digest: bytes
    payload: bytes
    base: ProjectState | None
    deciding: bool = False


class DraftQueue:
    def __init__(self, current: Callable[[Binding], View | None], ask_user: Callable[[Review], Decision],
                 *, clock: Callable[[], float] = time.monotonic) -> None:
        self._current = current
        self._ask_user = ask_user
        self._clock = clock
        self._lock = RLock()
        self._pending: dict[Ticket, _Pending] = {}
        self._closed = False
        self._last = -math.inf

    def _now(self) -> float:
        now = self._clock()
        if not math.isfinite(now) or now < self._last:
            self.close()
            raise Unavailable()
        self._last = now
        return now

    def expire(self) -> None:
        """Called by the owner on its timer and on submission. Every use checks its own deadline."""
        with self._lock:
            now = self._now()
            for key, pending in tuple(self._pending.items()):
                if now >= pending.review.deadline:
                    del self._pending[key]

    def _view(self, binding: Binding, proposed: ProjectState) -> View:
        if type(proposed) is not ProjectState or proposed.space != binding.space:
            raise Unavailable(Reason.DENIED)
        try:
            view = self._current(binding)
        except Exception:
            view = None
        if (type(view) is not View or type(view.binding) is not Binding or not view.binding.valid()
                or view.binding != binding or type(view.sources) is not frozenset
                or type(view.filtered) is not bool or type(view.withdrawn) is not bool
                or (view.withdrawn and not view.filtered)
                or view.filtered != (view.current is None and view.revision is not None)
                or (view.current is not None and view.revision is None)
                or (view.revision is not None and (type(view.revision) is not str or not view.revision))
                or not view.sources.issuperset(proposed.sources)):
            raise Unavailable(Reason.DENIED)
        if view.current is not None and (type(view.current) is not ProjectState
                                         or view.current.space != binding.space
                                         or not view.sources.issuperset(view.current.sources)):
            raise Unavailable(Reason.DENIED)
        return view

    def _check_capacity(self, binding: Binding) -> None:
        if self._closed or type(binding) is not Binding or not binding.valid():
            raise Unavailable()
        active = [p.review.binding for p in self._pending.values()]
        if (len(active) >= 8 or sum(b.connection == binding.connection for b in active) >= 2
                or sum(b.server == binding.server for b in active) >= 2
                or any((b.connection, b.space) == (binding.connection, binding.space) for b in active)):
            raise Unavailable()

    def propose(self, binding: Binding, proposed: ProjectState) -> Ticket:
        with self._lock:
            self.expire()
            self._check_capacity(binding)
            view = self._view(binding, proposed)
            ticket = Ticket()
            payload = proposed.encode()
            review = Review(ticket, binding, view.revision, proposed, changes(view.current, proposed),
                            0, self._now() + 900, filtered=view.filtered, withdrawn=view.withdrawn)
            # Both the view and clock may reenter under the recursive lock.
            self._check_capacity(binding)
            self._pending[ticket] = _Pending(review, sha256(payload).digest(), payload, view.current)
            return ticket

    def _checked(self, ticket: Ticket, expected: Review | None = None) -> _Pending:
        entry = self._pending.get(ticket)
        if entry is None or (expected is not None and expected is not entry.review):
            raise Unavailable()
        r = entry.review
        try:
            if self._now() >= r.deadline:
                raise Unavailable(Reason.EXPIRED)
            view = self._view(r.binding, r.proposed)
            if (view.revision != r.base_revision or view.current != entry.base
                    or view.withdrawn != r.withdrawn):
                raise Unavailable(Reason.CONFLICT)
            if r.proposed.encode() != entry.payload or self._pending.get(ticket) is not entry:
                raise Unavailable()
            if self._now() >= r.deadline:
                raise Unavailable(Reason.EXPIRED)
            return entry
        except Unavailable:
            if self._pending.get(ticket) is entry:
                self._pending.pop(ticket)
            raise

    def review(self, ticket: Ticket) -> Review:
        with self._lock:
            return self._checked(ticket).review

    def edit(self, review: Review, proposed: ProjectState) -> Review:
        with self._lock:
            entry = self._checked(review.ticket, review)
            try:
                view = self._view(review.binding, proposed)
                if self._pending.get(review.ticket) is not entry:
                    raise Unavailable()
                if (view.revision != review.base_revision or view.current != entry.base
                        or view.withdrawn != review.withdrawn):
                    raise Unavailable(Reason.CONFLICT)
            except Unavailable:
                if self._pending.get(review.ticket) is entry:
                    self.cancel(review.ticket)
                raise
            updated = replace(review, proposed=proposed, diff=changes(entry.base, proposed),
                              generation=review.generation + 1)
            self._pending[review.ticket] = _Pending(updated, entry.original_digest, proposed.encode(), entry.base)
            return self._checked(review.ticket, updated).review

    def decide(self, review: Review) -> Approval | None:
        """Ask once for this exact review. A replacement edit requires a new user action."""
        with self._lock:
            entry = self._checked(review.ticket, review)
            if entry.deciding:
                raise Unavailable()
            entry.deciding = True
        # Never hold a queue or database lock while a person reviews a change.
        try:
            answer = self._ask_user(review)
        except Exception:
            with self._lock:
                if self._pending.get(review.ticket) is entry:
                    self.cancel(review.ticket)
            raise Unavailable() from None
        with self._lock:
            self._checked(review.ticket, review)
            del self._pending[review.ticket]
            if answer is not Decision.APPROVE:
                return None
            # Only one review of this base can win in the queue, even from different connections.
            for key, peer in tuple(self._pending.items()):
                b = peer.review.binding
                if ((b.repository, b.space) == (review.binding.repository, review.binding.space)
                        and peer.review.base_revision == review.base_revision):
                    del self._pending[key]
            return Approval(review.ticket, review.binding, review.base_revision, entry.original_digest,
                            review.generation, review.deadline, entry.payload)

    def cancel(self, ticket: Ticket) -> None:
        with self._lock:
            self._pending.pop(ticket, None)

    def disconnect(self, binding: Binding) -> None:
        with self._lock:
            for key, entry in tuple(self._pending.items()):
                b = entry.review.binding
                if (b.session, b.connection, b.server) == (binding.session, binding.connection, binding.server):
                    del self._pending[key]

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._pending.clear()
