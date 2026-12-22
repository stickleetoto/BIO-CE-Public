# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A committed review must already reserve its head when display cleanup yields."""

from dataclasses import replace

import pytest

from bio_ce.handoff_flow import Outcome, ReviewFlow
from bio_ce.handoff_review import Gesture, Rendered
from bio_ce.project_state import Item, ProjectState
from bio_ce.state_drafts import Binding, Decision, Unavailable, View


FIRST = Binding("owner", "catalog", "blue", "left", "first", "worker1", "app", 1)
SECOND = replace(FIRST, connection="right", session="second", server="worker2")
NOTE = Item("trial", "failed", "result", "left", "2026-12-01T00:00:00Z", "Timeout at the relay.")
DRAFT = ProjectState("blue", (), (NOTE,))


class Grants:
    def __init__(self):
        self.revoked = False

    def current(self, binding):
        if not self.revoked:
            return View(binding, None, None, frozenset())

    def permits(self, binding, state):
        return True


class Display:
    def __init__(self):
        self.on_clear = lambda: None
        self.visible = set()

    def render(self, page):
        self.visible.add(page)
        return Rendered(page, page.payload, True)

    def clear(self, page):
        self.visible.discard(page)
        action, self.on_clear = self.on_clear, lambda: None
        action()


class Input:
    def take(self, rendered):
        return Gesture(rendered, Decision.APPROVE)

    def discard(self, page):
        pass


class Timer:
    def at(self, deadline, callback):
        alarm = Timer()
        alarm.callback = callback
        return alarm

    def cancel(self):
        self.callback = None


@pytest.fixture
def desk():
    screen = Display()
    grants = Grants()
    flow = ReviewFlow(grants, screen, Input(), Timer(), clock=lambda: 1)
    ticket = flow.submit(FIRST, None, DRAFT)
    return flow, screen, grants, ticket, flow.show(ticket)


@pytest.mark.parametrize("action", ["refresh", "same-head", "other-head"])
def test_review_winner_survives_reentrant_cleanup_and_keeps_its_reservation(desk, action):
    flow, screen, _, ticket, page = desk
    accepted = []

    def during_clear():
        if action == "refresh":
            flow.refresh()
            return
        binding = SECOND if action == "same-head" else replace(SECOND, space="red")
        try:
            accepted.append(flow.submit(binding, None, replace(DRAFT, space=binding.space)))
        except Unavailable:
            pass

    screen.on_clear = during_clear
    assert flow.decide(page) is Outcome.APPROVED
    assert len(accepted) == (1 if action == "other-head" else 0)
    assert not screen.visible
    assert flow.claim(ticket, FIRST).payload == page.payload
    with pytest.raises(Unavailable):
        flow.claim(ticket, FIRST)
    if accepted:
        assert flow.show(accepted[0]).space == "red"
        flow.cancel(accepted[0])


@pytest.mark.parametrize("action", ["revoke", "close", "disconnect", "restart", "cancel"])
def test_cleanup_cannot_ignore_authority_or_lifecycle_loss(desk, action):
    flow, screen, grants, ticket, page = desk

    def during_clear():
        if action == "revoke":
            grants.revoked = True
        elif action == "close":
            flow.close()
        elif action == "disconnect":
            flow.disconnect(FIRST)
        elif action == "restart":
            flow.peer_lost(FIRST.app)
        else:
            flow.cancel(ticket)

    screen.on_clear = during_clear
    with pytest.raises(Unavailable):
        flow.decide(page)
    assert not screen.visible
    with pytest.raises(Unavailable):
        flow.claim(ticket, FIRST)
