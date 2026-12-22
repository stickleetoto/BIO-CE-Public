# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Optional trusted owner loop. The proposal interface never exposes a commit operation."""

from collections.abc import Callable
from contextlib import AbstractContextManager
from enum import Enum, auto
import time
from typing import Protocol

from bio_ce.handoff_flow import Authority, Outcome, ReviewFlow, Timers
from bio_ce.handoff_payload import decode_state
from bio_ce.handoff_review import Page, Surface, UserInput
from bio_ce.project_state import ProjectState
from bio_ce.state_drafts import Approval, Binding, Reason, Ticket, Unavailable, View


class Repository(Authority, Protocol):
    """Authenticate both peers and resolve all sources before returning a complete view.

    Hold authority before state, serialize across processes and roll back staged state on
    every exceptional exit. Never suppress exceptions. Only an exact conditional append
    is supported. An uncertain commit must not be retried with a new approval implicitly.
    """

    def writing(self, binding: Binding) -> AbstractContextManager[None]: ...
    def append(self, binding: Binding, expected: str | None, state: ProjectState) -> str: ...


class Result(Enum):
    REFUSED = auto()
    UNCHANGED = auto()
    SAVED = auto()


class ReviewedFlow(ReviewFlow):
    """One serialized, trusted owner. A caller cannot supply an Approval or an approval flag."""

    def __init__(self, repository: Repository, surface: Surface, user: UserInput, timers: Timers,
                 *, clock: Callable[[], float] = time.monotonic) -> None:
        super().__init__(repository, surface, user, timers, clock=clock)
        self._repository = repository
        self._finishing: Binding | None = None
        self._lost = False
        self._in_flight: Ticket | None = None

    def cancel(self, ticket: Ticket) -> None:
        self._require_owner()
        if self._in_flight is ticket:
            self._lost = True
        super().cancel(ticket)

    def disconnect(self, binding: Binding) -> None:
        self._require_owner()
        b = self._finishing
        if b is not None and (binding.repository, binding.connection) == (b.repository, b.connection):
            self._lost = True
        super().disconnect(binding)

    def peer_lost(self, instance: str) -> None:
        self._require_owner()
        b = self._finishing
        if b is not None and instance in (b.app, b.server):
            self._lost = True
        super().peer_lost(instance)

    def _live(self, receipt: Approval) -> None:
        if self._now() >= receipt.deadline:
            raise Unavailable(Reason.EXPIRED)
        if self._closed or self._lost:
            raise Unavailable()

    def _confirm(self, receipt: Approval, head: str, state: ProjectState) -> None:
        current = self._repository.current(receipt.binding)
        if (type(current) is not View or type(current.binding) is not Binding
                or not current.binding.valid() or current.binding != receipt.binding
                or type(current.revision) is not str or current.revision != head
                or type(current.current) is not ProjectState or current.current.encode() != receipt.payload
                or type(current.sources) is not frozenset or not current.sources.issuperset(state.sources)):
            raise Unavailable()
        self._live(receipt)

    def finish(self, page: Page, origin: Binding) -> Result:
        self._require_owner()
        if self._finishing is not None:
            raise Unavailable()
        slot = self._visible(page)
        ticket = slot.review.ticket
        if type(origin) is not Binding or not origin.valid() or origin != slot.review.binding:
            self.cancel(ticket)
            raise Unavailable()
        self._finishing, self._lost = origin, False
        try:
            return self._finish(page, origin)
        except Unavailable:
            raise
        except Exception:
            # Do not surface a backend exception, include content, or retry on an unknown outcome.
            pass
        finally:
            self._in_flight = None
            self.cancel(ticket)
            self._finishing = None
        raise Unavailable()

    def _finish(self, page: Page, origin: Binding) -> Result:
        slot = self._visible(page)
        ticket, before = slot.review.ticket, slot.base_bytes
        choice = self.decide(page)
        if choice is Outcome.REFUSED:
            return Result.REFUSED
        if choice is Outcome.UNCHANGED:
            return Result.UNCHANGED
        if choice is not Outcome.APPROVED:
            raise Unavailable()
        receipt = self.claim(ticket, origin)
        # claim removes the queue slot. Keep listening until commit and the final response check.
        self._in_flight = ticket
        if (receipt.ticket is not ticket or receipt.binding != origin or receipt.generation != page.generation
                or receipt.base_revision != page.base_revision or receipt.deadline != page.deadline
                or receipt.payload != page.payload or receipt.payload != page.proposed.encode()):
            raise Unavailable()
        # Rebuild from immutable bytes. Never store an object retained by the display.
        state = decode_state(receipt.payload)
        committing = False
        try:
            with self._repository.writing(origin):
                view = self._read(origin, state)
                if (view.revision != receipt.base_revision or (view.current is None) != (before is None)
                        or (view.current is not None and view.current.encode() != before)):
                    raise Unavailable(Reason.CONFLICT)
                if state.encode() != receipt.payload:
                    raise Unavailable()
                self._live(receipt)
                head = self._repository.append(origin, receipt.base_revision, state)
                if type(head) is not str or not head.strip() or head == receipt.base_revision:
                    raise Unavailable()
                self._confirm(receipt, head, state)
                # From context exit onward even a failure may leave a durable revision.
                committing = True
            self._confirm(receipt, head, state)
            return Result.SAVED
        except Exception:
            if not committing:
                raise
        raise Unavailable(Reason.UNKNOWN)
