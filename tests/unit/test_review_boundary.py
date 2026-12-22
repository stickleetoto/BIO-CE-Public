# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Only the owner may act on a review. A proposal never reveals a commit outcome."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest

from bio_ce.handoff_commit import ReviewedFlow
from bio_ce.handoff_proposals import ProposalPort
from bio_ce.state_drafts import Decision, DraftQueue, Unavailable, View

from .test_handoff_commit import PLAN, SESSION, Port, ready


@pytest.mark.parametrize("change", ["revoked", "newer", "lost", "expired"])
def test_owner_needs_confirmation_after_commit_without_retry(change):
    flow, port, _, page = ready()

    def after_commit():
        if change == "lost":
            raise OSError("private commit detail")
        if change == "expired":
            port.now = page.deadline
        elif change == "revoked":
            port.view = None
        else:
            port.view = replace(port.view, revision="newer")

    port.after_commit = after_commit
    with pytest.raises(Unavailable) as error:
        flow.finish(page, SESSION)
    assert error.value.reason.name == "UNKNOWN"
    assert "private" not in str(error.value)
    with pytest.raises(Unavailable) as replay:
        flow.finish(page, SESSION)
    assert replay.value.reason.name != "UNKNOWN"
    assert port.entries == [page.payload]


def test_failed_confirmation_inside_transaction_is_still_a_rollback():
    flow, port, _, page = ready()
    port.on_write = lambda: setattr(port, "view", None)
    with pytest.raises(Unavailable) as error:
        flow.finish(page, SESSION)
    assert error.value.reason.name != "UNKNOWN"
    assert not port.entries


def test_lost_authority_after_commit_discloses_nothing_to_proposal_caller():
    port = Port()
    flow = ReviewedFlow(port, port, port, port, clock=lambda: port.now)
    port.after_commit = lambda: setattr(port, "view", None)

    def notify(ticket):
        flow.finish(flow.show(ticket), SESSION)
        return True

    api = ProposalPort(flow, SESSION, port.current, notify)
    assert api.propose(PLAN.encode().decode(), None) == {"status": "unavailable"}
    assert api.latest() == {"status": "unavailable"}
    assert port.entries == [PLAN.encode()]


@pytest.mark.parametrize("failure", [Unavailable, RuntimeError])
def test_failed_notification_and_alarm_teardown_are_opaque(failure):
    port = Port()
    flow = ReviewedFlow(port, port, port, port, clock=lambda: port.now)
    attempts = []

    def cancel():
        attempts.append(True)
        raise failure()

    port.cancel = cancel
    api = ProposalPort(flow, SESSION, port.current, lambda ticket: False)
    assert api.propose(PLAN.encode().decode(), None) == {"status": "unavailable"}
    assert attempts == [True]
    assert not port.entries


def test_foreign_thread_cannot_submit_even_when_the_binding_is_permitted():
    port = Port()
    flow = ReviewedFlow(port, port, port, port, clock=lambda: port.now)
    with ThreadPoolExecutor(max_workers=1) as worker, pytest.raises(Unavailable):
        worker.submit(flow.submit, SESSION, None, PLAN).result(timeout=5)
    ticket = flow.submit(SESSION, None, PLAN)
    assert flow.show(ticket).payload == PLAN.encode()
    flow.cancel(ticket)


@pytest.mark.parametrize("action", ["show", "edit", "exclude", "decide", "cancel",
                                    "disconnect", "peer_lost", "refresh", "close", "finish"])
def test_foreign_thread_cannot_consume_or_mutate_a_visible_review(action):
    flow, port, ticket, page = ready()
    call = {
        "show": lambda: flow.show(ticket),
        "edit": lambda: flow.edit_failure(page, "try1", "Changed."),
        "exclude": lambda: flow.exclude(page, "try1"),
        "decide": lambda: flow.decide(page),
        "cancel": lambda: flow.cancel(ticket),
        "disconnect": lambda: flow.disconnect(SESSION),
        "peer_lost": lambda: flow.peer_lost(SESSION.app),
        "refresh": flow.refresh,
        "close": flow.close,
        "finish": lambda: flow.finish(page, SESSION),
    }[action]
    with ThreadPoolExecutor(max_workers=1) as worker, pytest.raises(Unavailable):
        worker.submit(call).result(timeout=5)
    assert not port.entries
    assert flow.finish(page, SESSION).name == "SAVED"
    assert port.entries == [page.payload]


def test_foreign_thread_cannot_claim_the_owners_approval():
    flow, _, ticket, page = ready()
    assert flow.decide(page).name == "APPROVED"
    with ThreadPoolExecutor(max_workers=1) as worker, pytest.raises(Unavailable):
        worker.submit(flow.claim, ticket, SESSION).result(timeout=5)
    assert flow.claim(ticket, SESSION).payload == page.payload


@pytest.mark.parametrize("action", ["cancel", "disconnect", "peer_lost"])
def test_foreign_thread_cannot_mark_an_inflight_write_lost(action):
    flow, port, ticket, page = ready()
    call = {"cancel": lambda: flow.cancel(ticket), "disconnect": lambda: flow.disconnect(SESSION),
            "peer_lost": lambda: flow.peer_lost(SESSION.server)}[action]

    def during_append():
        with ThreadPoolExecutor(max_workers=1) as worker, pytest.raises(Unavailable):
            worker.submit(call).result(timeout=5)

    port.on_write = during_append
    assert flow.finish(page, SESSION).name == "SAVED"
    assert port.entries == [page.payload]


@pytest.mark.parametrize("callback", ["current", "clock"])
@pytest.mark.parametrize("limit", ["closed", "space", "server", "connection", "login"])
def test_queue_rechecks_capacity_after_last_reentrant_callback(callback, limit):
    armed = False
    read = False
    winners = []

    def peer(i):
        binding = replace(SESSION, connection=f"c{i}", server=f"s{i}", space=f"space{i}")
        if limit == "space":
            binding = SESSION
        elif limit == "server":
            binding = replace(binding, server=SESSION.server)
        elif limit == "connection":
            binding = replace(binding, connection=SESSION.connection)
        return queue.propose(binding, replace(PLAN, space=binding.space))

    def reenter():
        nonlocal armed
        armed = False
        if limit == "closed":
            queue.close()
        else:
            winners.append(peer(9))

    def current(binding):
        nonlocal read
        if armed:
            read = True
            if callback == "current":
                reenter()
        return View(binding, None, None, frozenset())

    def clock():
        if armed and read and callback == "clock":
            reenter()
        return 10.0

    queue = DraftQueue(current, lambda review: Decision.REJECT, clock=clock)
    for i in range({"login": 7, "connection": 1, "server": 1}.get(limit, 0)):
        peer(i)
    armed = True
    with pytest.raises(Unavailable):
        queue.propose(SESSION, PLAN)
    assert not armed
    if limit == "closed":
        with pytest.raises(Unavailable):
            queue.propose(SESSION, PLAN)
    else:
        assert len(winners) == 1
        assert queue.review(winners[0]).ticket is winners[0]
