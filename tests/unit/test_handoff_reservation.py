# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A competing submit may yield while a different review wins the same head."""

from dataclasses import replace

import pytest

from bio_ce.handoff_flow import Outcome
from bio_ce.state_drafts import Decision, Unavailable

from .test_handoff_flow import Access, BIND, DRAFT, Desk


@pytest.mark.parametrize("stage", ["policy", "queue"])
def test_approval_during_submit_preserves_the_winners_unclaimed_reservation(stage, monkeypatch):
    peer = replace(BIND, connection="second", session="later", server="peer")
    original = Access.current
    reads = 0
    outcomes = []

    def current(access, binding):
        nonlocal reads
        if binding == peer:
            reads += 1
            # Two reads bracket the policy check. The next opens the queue entry.
            if reads == (1 if stage == "policy" else 3):
                outcomes.append(desk.flow.decide(page))
        return original(access, binding)

    monkeypatch.setattr(Access, "current", current)
    desk = Desk()
    desk.access.by_binding = True
    winner, page = desk.review()
    desk.user.answer = Decision.APPROVE

    with pytest.raises(Unavailable):
        desk.flow.submit(peer, None, DRAFT)
    assert outcomes == [Outcome.APPROVED]
    assert desk.flow.claim(winner, BIND).payload == page.payload
    desk.empty()
