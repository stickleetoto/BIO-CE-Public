# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Volatile review lifecycle for one trusted login on a serialized owner event loop.

All adapters are required. No default peer, UI, scheduler, transport, storage or writer.
Calls must be short and nonblocking. UserInput consumes an action already received by
the trusted owner. Never export this controller or its receipts to a host or renderer.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import Enum, auto
from hashlib import sha256
import math
from threading import current_thread
import time
from typing import Protocol

from bio_ce.handoff_items import edit_failure, exclude_item
from bio_ce.handoff_review import (
    Page, Rendered, Surface, UserInput, confirm_action, project_page, require_complete,
)
from bio_ce.project_state import InvalidState, ProjectState, changes
from bio_ce.state_drafts import (
    Approval, Binding, Decision, DraftQueue, Reason, Review, Ticket, Unavailable, View,
)


class Authority(Protocol):
    """Trusted local boundary. Never satisfy this interface with host assertions.

    current authenticates BOTH live peers and the original connection before reading
    anything. Return only the full read/write intersection and exact current, confirmed,
    visible evidence. A withdrawn head, partial access, uncertain generation or unknown
    peer returns None. Only verified first creation may return a view with no head.
    permits checks policy, provenance, limits and brakes, without rewriting content.
    """

    def current(self, binding: Binding) -> View | None: ...
    def permits(self, binding: Binding, proposed: ProjectState) -> bool: ...


class Alarm(Protocol):
    def cancel(self) -> None: ...


class Timers(Protocol):
    """Schedule an owner-loop callback in the same monotonic clock domain."""

    def at(self, deadline: float, callback: Callable[[], None]) -> Alarm: ...


class Outcome(Enum):
    REFUSED = auto()
    UNCHANGED = auto()
    APPROVED = auto()


@dataclass(slots=True, repr=False)
class _Slot:
    review: Review
    before: ProjectState | None
    base_bytes: bytes | None
    original_digest: bytes
    deadline: float
    alarm: Alarm | None = None
    page: Page | None = None
    shown: Rendered | None = None
    approval: Approval | None = None
    deciding: bool = False


class ReviewFlow:
    def __init__(self, authority: Authority, surface: Surface, user: UserInput, timers: Timers,
                 *, clock: Callable[[], float] = time.monotonic) -> None:
        self._owner = current_thread()
        self._authority = authority
        self._surface = surface
        self._user = user
        self._timers = timers
        self._clock = clock
        self._last = -math.inf
        self._slots: dict[Ticket, _Slot] = {}
        self._closed = False
        self._queue = DraftQueue(authority.current, self._action, clock=self._now)

    def _require_owner(self) -> None:
        # Timer and transport adapters must post work to the creating thread.
        # Thread identifiers alone can be reused after an owner exits.
        if current_thread() is not self._owner:
            raise Unavailable()

    def _now(self) -> float:
        try:
            now = self._clock()
            if type(now) in (float, int) and math.isfinite(now) and now >= self._last:
                self._last = now
                return now
        except Exception:
            pass
        self.close()
        raise Unavailable()

    def _read(self, binding: Binding, proposed: ProjectState) -> View:
        try:
            view = self._authority.current(binding)
            if (type(view) is View and type(view.binding) is Binding and view.binding.valid()
                    and view.binding == binding and type(view.sources) is frozenset
                    and view.sources.issuperset(proposed.sources)
                    and (view.current is None or (type(view.current) is ProjectState
                         and view.current.space == binding.space
                         and view.sources.issuperset(view.current.sources)))
                    and self._authority.permits(binding, proposed) is True):
                # The policy adapter can yield to lifecycle or permission changes.
                after = self._authority.current(binding)
                if (type(after) is View and type(after.binding) is Binding and after.binding.valid()
                        and after == view):
                    return view
        except Exception:
            pass
        raise Unavailable(Reason.DENIED)

    def _reserve(self, binding: Binding) -> None:
        # DraftQueue releases a slot on approval. Count unclaimed approvals too.
        slots = tuple(self._slots.values())
        active = [s.review.binding for s in slots]
        if (len(active) >= 8 or sum(b.connection == binding.connection for b in active) >= 2
                or sum(b.server == binding.server for b in active) >= 2
                or any((b.connection, b.space) == (binding.connection, binding.space) for b in active)):
            raise Unavailable()
        for slot in slots:
            b = slot.review.binding
            if slot.approval and (b.repository, b.space) == (binding.repository, binding.space):
                raise Unavailable()

    def submit(self, binding: Binding, expected_revision: str | None, proposed: ProjectState) -> Ticket:
        """Trusted ingress supplies a resolved binding and an explicit base, including absence."""
        self._require_owner()
        if (self._closed or type(binding) is not Binding or not binding.valid()
                or type(proposed) is not ProjectState or proposed.space != binding.space
                or (expected_revision is not None and (type(expected_revision) is not str or not expected_revision))):
            raise Unavailable()
        start = self._now()
        self.refresh()
        self._reserve(binding)
        view = self._read(binding, proposed)
        if view.revision != expected_revision:
            raise Unavailable(Reason.CONFLICT)
        prior = view.current.encode() if view.current is not None else None
        ticket = self._queue.propose(binding, proposed)
        try:
            review = self._queue.review(ticket)
            if review.base_revision != expected_revision:
                raise Unavailable(Reason.CONFLICT)
            deadline = min(review.deadline, start + 900)
            slot = _Slot(review, view.current, prior, sha256(proposed.encode()).digest(), deadline)
            # Authority callbacks may have filled the last slot or approved a
            # competing draft and removed its ticket from the queue.
            self._reserve(binding)
            self._slots[ticket] = slot
            slot.alarm = self._timers.at(deadline, lambda: self.cancel(ticket))
            if not callable(getattr(slot.alarm, "cancel", None)):
                raise Unavailable()
            if self._slots.get(ticket) is not slot:
                # A synchronous expiry may have removed the slot before at() returned.
                self._disarm(slot)
                raise Unavailable()
            self._validate(slot)
            return ticket
        except Exception as exc:
            self.cancel(ticket)
            raise Unavailable(exc.reason if type(exc) is Unavailable else Reason.UNAVAILABLE) from None

    def _alive(self, slot: _Slot) -> None:
        if self._now() >= slot.deadline:
            raise Unavailable(Reason.EXPIRED)
        if self._closed or self._slots.get(slot.review.ticket) is not slot:
            raise Unavailable()

    def _validate(self, slot: _Slot) -> None:
        r = slot.review
        try:
            self._alive(slot)
            if slot.approval is None and self._queue.review(r.ticket) is not r:
                raise Unavailable()
            view = self._read(r.binding, r.proposed)
            prior = view.current.encode() if view.current is not None else None
            if view.revision != r.base_revision or prior != slot.base_bytes:
                raise Unavailable(Reason.CONFLICT)
            # A fresh authoritative read does not check the separate object handed to the renderer.
            displayed = slot.before.encode() if slot.before is not None else None
            if displayed != slot.base_bytes or r.diff != changes(slot.before, r.proposed):
                raise Unavailable()
            page = slot.page
            if page is not None and (page.before is not slot.before or page.proposed is not r.proposed
                                     or page.space != r.binding.space or page.base_revision != r.base_revision
                                     or page.generation != r.generation or page.deadline != slot.deadline
                                     or page.diff != r.diff or page.payload != r.proposed.encode()):
                raise Unavailable()
            if page is not None and slot.shown is not None:
                require_complete(page, slot.shown)
            if slot.approval is not None:
                a = slot.approval
                if (a.ticket is not r.ticket or a.binding != r.binding or a.generation != r.generation
                        or a.deadline != slot.deadline or a.base_revision != r.base_revision
                        or a.original_digest != slot.original_digest or a.payload != r.proposed.encode()):
                    raise Unavailable()
            self._alive(slot)
        except Exception as exc:
            self.cancel(r.ticket)
            raise Unavailable(exc.reason if type(exc) is Unavailable else Reason.UNAVAILABLE) from None

    def _active(self, ticket: Ticket) -> _Slot:
        slot = self._slots.get(ticket)
        if slot is None or slot.approval is not None or slot.deciding:
            raise Unavailable()
        self._validate(slot)
        return slot

    def _visible(self, page: Page) -> _Slot:
        for slot in self._slots.values():
            if slot.page is page and slot.shown is not None:
                active = self._active(slot.review.ticket)
                if active.page is page and active.shown is not None:
                    return active
                break
        raise Unavailable()

    def _clear(self, slot: _Slot) -> None:
        page = slot.page
        slot.page = slot.shown = None
        if page is not None:
            self._erase(page)

    def _erase(self, page: Page) -> None:
        try:
            try:
                self._user.discard(page)
            finally:
                self._surface.clear(page)
        except Exception:
            self.close()
            raise Unavailable() from None

    def show(self, ticket: Ticket) -> Page:
        self._require_owner()
        slot = self._active(ticket)
        try:
            self._clear(slot)
            self._validate(slot)
            page = project_page(slot.review, slot.before, slot.deadline)
            slot.page = page
            try:
                receipt = self._surface.render(page)
            finally:
                # An invalidation may have arrived before the renderer attached its view.
                if slot.page is not page:
                    self._erase(page)
            self._validate(slot)
            if slot.page is not page:
                raise Unavailable()
            slot.shown = require_complete(page, receipt)
            return page
        except Exception as exc:
            self.cancel(ticket)
            raise Unavailable(exc.reason if type(exc) is Unavailable else Reason.UNAVAILABLE) from None

    def _edit(self, page: Page, transform: Callable[[_Slot], ProjectState]) -> Page:
        self._require_owner()
        slot = self._visible(page)
        self._clear(slot)
        try:
            proposed = transform(slot)
            self._read(slot.review.binding, proposed)
            slot.review = self._queue.edit(slot.review, proposed)
            return self.show(slot.review.ticket)
        except InvalidState:
            # Keep the last valid proposal hidden. Only a fresh render can be reviewed.
            raise
        except Exception as exc:
            self.cancel(slot.review.ticket)
            raise Unavailable(exc.reason if type(exc) is Unavailable else Reason.UNAVAILABLE) from None

    def edit_failure(self, page: Page, key: str, body: str) -> Page:
        return self._edit(page, lambda s: edit_failure(s.review.proposed, key, body))

    def exclude(self, page: Page, key: str) -> Page:
        return self._edit(page, lambda s: exclude_item(s.before, s.review.proposed, key))

    def _action(self, review: Review) -> Decision:
        slot = self._slots.get(review.ticket)
        if slot is None or not slot.deciding or slot.review is not review or slot.shown is None:
            raise Unavailable()
        shown = slot.shown
        self._validate(slot)
        gesture = self._user.take(shown)
        self._validate(slot)
        return confirm_action(shown, gesture)

    def decide(self, page: Page) -> Outcome:
        """Consume a distinct trusted user action. No decision flag is accepted here."""
        self._require_owner()
        slot = self._visible(page)
        ticket = slot.review.ticket
        slot.deciding = True
        try:
            if not page.diff and not slot.review.filtered:
                # An unchanged request has no winner and cannot invalidate another editor.
                choice = self._action(slot.review)
                self.cancel(ticket)
                return Outcome.UNCHANGED if choice is Decision.APPROVE else Outcome.REFUSED
            answer = self._queue.decide(slot.review)
            if answer is None:
                self.cancel(ticket)
                return Outcome.REFUSED
            if answer.payload != page.payload or answer.deadline != slot.review.deadline:
                raise Unavailable()
            # The queue has consumed this review. Reserve the head *before*
            # display teardown can trigger a refresh or a competing submit.
            # The deciding guard still forbids claim until final validation.
            slot.approval = replace(answer, deadline=slot.deadline)
            self._clear(slot)
            # DraftQueue also invalidates reviews from competing connections on this head.
            for peer, entry in tuple(self._slots.items()):
                b = entry.review.binding
                if (peer is not ticket and b.repository == answer.binding.repository
                        and b.space == answer.binding.space and entry.review.base_revision == answer.base_revision):
                    self.cancel(peer)
            self._validate(slot)
            slot.deciding = False
            return Outcome.APPROVED
        except Exception as exc:
            self.cancel(ticket)
            raise Unavailable(exc.reason if type(exc) is Unavailable else Reason.UNAVAILABLE) from None

    def claim(self, ticket: Ticket, origin: Binding) -> Approval:
        """Release once to the trusted original owner. This is never a storage result.

        A future writer must reauthenticate and revalidate under its own locks, compare
        the exact head and bytes, and resolve an uncertain result without automatic retry.
        """
        self._require_owner()
        slot = self._slots.get(ticket)
        if slot is None or slot.approval is None or slot.deciding:
            raise Unavailable()
        slot.deciding = True
        try:
            if type(origin) is not Binding or not origin.valid() or origin != slot.review.binding:
                raise Unavailable()
            # Complete any reentrant timer teardown before the final access and expiry check.
            self._disarm(slot)
            self._validate(slot)
            return slot.approval
        finally:
            self.cancel(ticket)

    def refresh(self) -> None:
        """Called on authority changes, activation and owner-loop liveness checks."""
        self._require_owner()
        for slot in tuple(self._slots.values()):
            try:
                self._validate(slot)
            except Unavailable:
                continue

    def _disarm(self, slot: _Slot) -> None:
        alarm, slot.alarm = slot.alarm, None
        if alarm is not None:
            try:
                alarm.cancel()
            except Exception:
                self.close()
                raise Unavailable() from None

    def contains(self, ticket: Ticket) -> bool:
        """Report ownership only. This does not authorize a decision."""
        self._require_owner()
        return not self._closed and ticket in self._slots

    def cancel(self, ticket: Ticket) -> None:
        self._require_owner()
        slot = self._slots.pop(ticket, None)
        self._queue.cancel(ticket)
        if slot is not None:
            # Timer disposal may pump owner events. Retire the display and action first.
            try:
                self._clear(slot)
            finally:
                self._disarm(slot)

    def disconnect(self, binding: Binding) -> None:
        self._require_owner()
        for ticket, slot in tuple(self._slots.items()):
            b = slot.review.binding
            if (b.repository, b.connection) == (binding.repository, binding.connection):
                self.cancel(ticket)

    def peer_lost(self, instance: str) -> None:
        self._require_owner()
        for ticket, slot in tuple(self._slots.items()):
            b = slot.review.binding
            if instance in (b.server, b.app):
                self.cancel(ticket)

    def close(self) -> None:
        self._require_owner()
        self._closed = True
        self._queue.close()
        for ticket in tuple(self._slots):
            try:
                self.cancel(ticket)
            except Unavailable:
                continue
