# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""The trusted reviewer in these tests is synthetic. No UI or IPC."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event

import pytest

from bio_ce.project_state import Evidence, Item, ProjectState
from bio_ce.state_drafts import Binding, Decision, DraftQueue, Reason, Unavailable, View


BINDING = Binding("owner", "database", "blue", "connection", "session", "server", "app", 1)
SOURCE = Evidence("blue", "mem_12345678", "rev_" + "f" * 64)
ITEM = Item("job", "next", "proposal", "assistant", "2026-12-01T00:00:00Z", "Review the outline.")
STATE = ProjectState("blue", (), (ITEM,))
EDITED = replace(STATE, items=(replace(ITEM, body="Review the new outline.", author="owner"),))
EMPTY = View(BINDING, None, None, frozenset())


class Desk:
    def __init__(self):
        self.now = 0
        self.view = EMPTY
        self.decision = Decision.REJECT
        self.seen = []
        self.queue = DraftQueue(self.read, self.ask, clock=lambda: self.now)

    def read(self, binding):
        return self.view

    def ask(self, review):
        self.seen.append(review)
        return self.decision


def unavailable(call, reason=None):
    with pytest.raises(Unavailable) as err:
        call()
    if reason is not None:
        assert err.value.reason is reason
    assert ITEM.body not in repr(err.value)


def test_no_implicit_approval_and_only_the_last_review_is_accepted():
    d = Desk()
    ticket = d.queue.propose(BINDING, STATE)
    assert d.seen == [] and ITEM.body not in repr(ticket)
    old = d.queue.review(ticket)
    latest = d.queue.edit(old, EDITED)
    assert latest.generation == old.generation + 1 and latest.deadline == old.deadline
    assert latest.diff[0].after == EDITED.items[0]
    assert d.seen == []
    d.decision = Decision.APPROVE
    unavailable(lambda: d.queue.decide(old))
    unavailable(lambda: d.queue.decide(replace(latest, proposed=STATE)))
    assert d.seen == []
    approved = d.queue.decide(latest)
    assert approved.payload == EDITED.encode() and approved.binding == BINDING
    assert approved.base_revision is None and d.seen == [latest]
    assert "outline" not in repr(approved) + repr(latest) + repr(d.queue)
    unavailable(lambda: d.queue.decide(latest))
    unavailable(lambda: d.queue.review(ticket))


@pytest.mark.parametrize("answer", [Decision.REJECT, False, True, "approve", None])
def test_refusal_and_untrusted_flags_never_yield_an_approval(answer):
    d = Desk()
    d.decision = answer
    ticket = d.queue.propose(BINDING, STATE)
    assert d.queue.decide(d.queue.review(ticket)) is None
    unavailable(lambda: d.queue.review(ticket))


def test_expiry_cancel_disconnect_and_shutdown():
    d = Desk()
    ticket = d.queue.propose(BINDING, STATE)
    d.now = 899
    r = d.queue.edit(d.queue.review(ticket), EDITED)
    d.now = 900
    unavailable(lambda: d.queue.decide(r), Reason.EXPIRED)
    assert not d.seen
    for discard in (d.queue.cancel, lambda _: d.queue.disconnect(BINDING), lambda _: d.queue.close()):
        ticket = d.queue.propose(BINDING, STATE)
        discard(ticket)
        unavailable(lambda: d.queue.review(ticket))
    unavailable(lambda: d.queue.propose(BINDING, STATE))


@pytest.mark.parametrize("field", ["principal", "repository", "space", "connection", "session", "server", "app",
                                    "permission_epoch"])
def test_every_binding_component_is_checked_at_decision(field):
    d = Desk()
    d.decision = Decision.APPROVE
    r = d.queue.review(d.queue.propose(BINDING, STATE))
    d.view = replace(EMPTY, binding=replace(BINDING, **{field: 2 if field == "permission_epoch" else "changed"}))
    unavailable(lambda: d.queue.decide(r), Reason.DENIED)
    assert not d.seen
    d.view = EMPTY
    unavailable(lambda: d.queue.decide(r))


def test_changed_evidence_or_base_disposes_of_the_draft():
    d = Desk()
    goal = replace(ITEM, kind="decision", origin="user_stated", body="", source=SOURCE)
    linked = replace(STATE, items=(goal,))
    unavailable(lambda: d.queue.propose(BINDING, linked), Reason.DENIED)
    d.view = replace(EMPTY, sources=frozenset({SOURCE}))
    ticket = d.queue.propose(BINDING, linked)
    d.view = EMPTY
    unavailable(lambda: d.queue.review(ticket), Reason.DENIED)
    d.view = View(BINDING, "old", STATE, frozenset())
    ticket = d.queue.propose(BINDING, EDITED)
    r = d.queue.review(ticket)
    assert r.diff[0].before == ITEM
    d.view = replace(d.view, revision="new")
    unavailable(lambda: d.queue.decide(r), Reason.CONFLICT)
    unavailable(lambda: d.queue.review(ticket))


@pytest.mark.parametrize("condition", ["expire", "revoke", "cancel", "update", "replace"])
def test_recheck_after_user_action(condition):
    d = Desk()

    def act(r):
        if condition == "expire":
            d.now = 901
        elif condition == "revoke":
            d.view = None
        elif condition == "cancel":
            queue.cancel(r.ticket)
        elif condition == "update":
            d.view = View(BINDING, "new", EDITED, frozenset())
        else:
            queue.edit(r, EDITED)
        return Decision.APPROVE

    queue = DraftQueue(d.read, act, clock=lambda: d.now)
    request = queue.propose(BINDING, STATE)
    review = queue.review(request)
    unavailable(lambda: queue.decide(review))
    unavailable(lambda: queue.decide(review))
    if condition == "replace":
        assert queue.review(request).proposed == EDITED
    else:
        unavailable(lambda: queue.review(request))


def test_slow_reviewer_neither_holds_the_queue_lock_nor_accepts_a_second_click():
    started = Event()
    release = Event()

    def act(_):
        started.set()
        assert release.wait(5)
        return Decision.APPROVE

    queue = DraftQueue(lambda _: EMPTY, act)
    r = queue.review(queue.propose(BINDING, STATE))
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(queue.decide, r)
        assert started.wait(5)
        try:
            unavailable(lambda: queue.decide(r))
        finally:
            release.set()
        assert result.result().payload == STATE.encode()


def test_capacity_same_base_conflict_and_no_recovery_after_restart():
    def read(binding):
        return replace(EMPTY, binding=binding)

    queue = DraftQueue(read, lambda _: Decision.APPROVE)
    first = queue.propose(BINDING, STATE)
    unavailable(lambda: queue.propose(BINDING, STATE))
    requests = [queue.propose(replace(BINDING, connection=f"c{i}", server=f"s{i}"), STATE) for i in range(7)]
    unavailable(lambda: queue.propose(replace(BINDING, connection="full", server="other"), STATE))
    assert queue.decide(queue.review(first)).payload == STATE.encode()
    for pending in requests:
        unavailable(lambda: queue.review(pending))
    new_queue = DraftQueue(read, lambda _: Decision.APPROVE)
    unavailable(lambda: new_queue.review(first))


def test_lost_access_during_edit_invalidates_the_previous_review():
    views = iter([EMPTY, EMPTY, EMPTY, None, EMPTY])
    queue = DraftQueue(lambda _: next(views), lambda _: Decision.APPROVE)
    old = queue.review(queue.propose(BINDING, STATE))
    unavailable(lambda: queue.edit(old, EDITED), Reason.DENIED)
    unavailable(lambda: queue.review(old.ticket))


def test_timer_and_clock_reversal_clear_pending_reviews():
    d = Desk()
    ticket = d.queue.propose(BINDING, STATE)
    d.now = 900
    d.queue.expire()
    unavailable(lambda: d.queue.review(ticket), Reason.UNAVAILABLE)
    later = d.queue.propose(BINDING, STATE)
    d.now = 899
    unavailable(lambda: d.queue.review(later))
    d.now = 905
    unavailable(lambda: d.queue.review(later))


def test_connection_and_server_limits_and_callback_failure():
    def broken(_):
        raise RuntimeError("synthetic reviewer failure")

    queue = DraftQueue(lambda b: replace(EMPTY, binding=b), broken)
    first = queue.propose(BINDING, STATE)
    queue.propose(replace(BINDING, space="green"), replace(STATE, space="green"))
    for change in ({"server": "other"}, {"connection": "other"}):
        unavailable(lambda: queue.propose(replace(BINDING, space="extra", **change), replace(STATE, space="extra")))
    unavailable(lambda: queue.decide(queue.review(first)))
    unavailable(lambda: queue.review(first))
