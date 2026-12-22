# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A nested authority callback may fill the last available draft slot."""

from dataclasses import replace

import pytest

from bio_ce.state_drafts import Unavailable

from .test_handoff_flow import Access, BIND, DRAFT, Desk


@pytest.mark.parametrize("same_space", [True, False])
def test_submit_rechecks_the_connection_limit_after_a_nested_proposal(monkeypatch, same_space):
    other = BIND if same_space else replace(BIND, space="red")
    nested = DRAFT if same_space else replace(DRAFT, space="red", items=())
    original = Access.current
    reads = 0
    first = []

    def current(access, binding):
        nonlocal reads
        reads += 1
        # The outer request has checked capacity and is reading its queue base.
        if reads == 3:
            first.append(desk.flow.submit(other, None, nested))
        return original(access, binding)

    monkeypatch.setattr(Access, "current", current)
    desk = Desk()
    desk.access.by_binding = True
    if same_space:
        with pytest.raises(Unavailable):
            desk.create()
    else:
        outer = desk.create()
        assert desk.flow.show(outer).payload == DRAFT.encode()
        desk.flow.cancel(outer)
    assert len(first) == 1
    assert desk.flow.show(first[0]).payload == nested.encode()
    desk.flow.cancel(first[0])
    desk.empty()


@pytest.mark.parametrize("capacity", ["login", "connection", "server", "independent"])
def test_last_slot_is_reserved_once_and_rejected_proposals_leave_no_ticket(monkeypatch, capacity):
    original = Access.current
    reads = 0
    winners = []
    peer = replace(BIND, connection="peer", server="peer-worker")
    if capacity == "connection":
        peer = replace(peer, connection=BIND.connection, space="red")
    if capacity == "server":
        peer = replace(peer, server=BIND.server)
    proposal = replace(DRAFT, space=peer.space, items=())

    def current(access, binding):
        nonlocal reads
        if binding == BIND:
            reads += 1
            if reads == 3:
                winners.append(desk.flow.submit(peer, None, proposal))
        return original(access, binding)

    monkeypatch.setattr(Access, "current", current)
    desk = Desk()
    desk.access.by_binding = True
    occupied = []
    for i in range(7 if capacity == "login" else 1):
        binding = replace(BIND, connection=f"c{i}", server=f"s{i}", space=f"space{i}")
        if capacity == "connection":
            binding = replace(binding, connection=BIND.connection)
        if capacity == "server":
            binding = replace(binding, server=BIND.server)
        occupied.append(desk.flow.submit(binding, None, replace(DRAFT, space=binding.space, items=())))

    if capacity == "independent":
        # Different connections may review the same space until one wins approval.
        outer = desk.create()
        assert desk.flow.show(outer).payload == DRAFT.encode()
        desk.flow.cancel(outer)
    else:
        with pytest.raises(Unavailable):
            desk.create()
    assert len(winners) == 1
    assert desk.flow.show(winners[0]).payload == proposal.encode()
    desk.flow.cancel(winners[0])

    # A leaked queue entry for the rejected outer request would block this retry.
    retry = desk.create()
    desk.flow.cancel(retry)
    for ticket in occupied:
        desk.flow.cancel(ticket)
    desk.empty()
