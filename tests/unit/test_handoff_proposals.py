# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""The transport may propose or read. It never owns approvals, grants or review receipts."""

from dataclasses import replace

import pytest

from bio_ce.handoff_items import record_failure
from bio_ce.project_state import Evidence, ProjectState
from bio_ce.state_drafts import Binding, Ticket, View

BIND = Binding("user", "repo", "blue", "host", "session", "owner", "desk", 1)
STATE = record_failure(ProjectState("blue", (), ()), "attempt", "Plan did not fit.",
                       author="host", observed="2026-12-01T00:00:00Z")
ENCODED = STATE.encode().decode()


class Ingress:
    def __init__(self):
        self.pending = []
        self.closed = []
        self.sent = []

    def submit(self, binding, expected_revision, proposed):
        assert binding is BIND
        ticket = Ticket()
        self.pending.append((ticket, expected_revision, proposed))
        return ticket

    def cancel(self, ticket):
        self.closed.append(ticket)


def boundary(flow, *, announce=None, active=True, views=None):
    from bio_ce.handoff_proposals import ProposalPort

    snapshots = iter(views) if views else None
    return ProposalPort(flow, BIND, lambda b: next(snapshots) if snapshots else None,
                        announce or (lambda t: flow.sent.append(t) is None and active))


def test_ticket_and_state_content_do_not_return_to_the_proposer():
    flow = Ingress()
    answer = boundary(flow).propose(ENCODED, "rev-prior")
    assert answer == {"status": "pending"}
    assert flow.pending == [(flow.sent[0], "rev-prior", STATE)]
    assert not flow.closed


@pytest.mark.parametrize("behavior", ["not_connected", "lost", "not_a_receipt"])
def test_failure_to_reach_the_review_surface_preserves_nothing(behavior):
    def notify(ticket):
        if behavior == "lost":
            raise RuntimeError("synthetic drop")
        if behavior == "not_a_receipt":
            return 1
        return False

    flow = Ingress()
    assert boundary(flow, announce=notify).propose(ENCODED, None) == {"status": "unavailable"}
    assert flow.closed == [flow.pending[0][0]]


@pytest.mark.parametrize("text", [
    ENCODED.replace('"blue"', '"red"'),
    ENCODED.replace('"version":1', '"approved":true,"version":1'),
    ENCODED.replace('"author":"host"', '"author":"owner"'),
    ENCODED.replace('"origin":"observation"', '"origin":"user_confirmed"'),
    "[]", 1, "\ud800",
])
def test_malformed_or_spoofed_host_data_never_reaches_the_queue(text):
    flow = Ingress()
    assert boundary(flow).propose(text, None) == {"status": "unavailable"}
    assert not flow.pending and not flow.sent


@pytest.mark.parametrize("how", ["none", "invalid", "epoch", "revision", "missing_source", "source_lost"])
def test_read_rechecks_authority_and_never_names_a_hidden_head(how):
    ref = Evidence("blue", "mem_00000001", "rev_" + "a" * 64)
    current = replace(STATE, items=(replace(STATE.items[0], source=ref),))
    view = View(BIND, "head", current, frozenset({ref}))
    other = {"none": None, "invalid": replace(view, current=None),
             "epoch": replace(view, binding=replace(BIND, permission_epoch=2)),
             "revision": replace(view, revision="newer"),
             "missing_source": replace(view, sources=frozenset()),
             "source_lost": replace(view, sources=frozenset())}[how]
    views = [other, other] if how == "missing_source" else [view, other]
    assert boundary(Ingress(), views=views).latest() == {"status": "unavailable"}


def test_read_returns_only_the_current_approved_snapshot():
    view = View(BIND, "head", STATE, frozenset())
    assert boundary(Ingress(), views=[view, view]).latest() == {
        "status": "ready", "revision": "head", "payload": ENCODED,
    }


def test_bad_connection_context_is_refused_before_notification():
    from bio_ce.handoff_proposals import ProposalPort
    from bio_ce.mcp_server import UNAVAILABLE_MESSAGE

    flow = Ingress()
    for invalid in (replace(BIND, permission_epoch=-1), replace(BIND, session=""), None):
        with pytest.raises(ValueError) as caught:
            ProposalPort(flow, invalid, lambda _: pytest.fail("read"), lambda _: pytest.fail("notify"))
        assert str(caught.value) == UNAVAILABLE_MESSAGE
    assert not flow.pending and not flow.sent and not flow.closed
