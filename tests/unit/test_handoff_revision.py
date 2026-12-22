# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Regression probes for disposal order and a freshly reconstructed authoritative base."""

from dataclasses import replace

import pytest

from bio_ce.handoff_flow import Outcome, ReviewFlow
from bio_ce.handoff_review import Gesture, Rendered
from bio_ce.project_state import Item, ProjectState
from bio_ce.state_drafts import Binding, Decision, Unavailable, View


ORIGIN = Binding("owner", "store", "blue", "origin", "chat", "worker", "screen", 1)
OLD = Item("trial", "failed", "observation", "origin", "2026-12-01T09:00:00Z", "The lid was stuck.")
PROPOSED = ProjectState("blue", (), (replace(OLD, body="The lid was jammed.  "),))


class FreshViews:
    """Every read reconstructs the same bytes without sharing an item or state object."""

    def __init__(self):
        self.granted = True

    def current(self, binding):
        if not self.granted:
            return None
        return View(ORIGIN, "head1", ProjectState("blue", (), (replace(OLD),)), frozenset())

    def permits(self, binding, state):
        return self.granted


class Surface:
    def __init__(self):
        self.visible = None
        self.on_render = lambda page: None

    def render(self, page):
        self.visible = page
        self.on_render(page)
        return Rendered(page, page.payload, True)

    def clear(self, page):
        if self.visible is page:
            self.visible = None


class Input:
    def __init__(self):
        self.pending = None
        self.on_input = lambda page: None

    def take(self, rendered):
        self.on_input(rendered.page)
        return Gesture(rendered, Decision.APPROVE)

    def discard(self, page):
        if self.pending is page:
            self.pending = None


class Timer:
    def __init__(self):
        self.callback = None
        self.on_cancel = lambda: None

    def at(self, deadline, callback):
        self.callback = callback
        return self

    def cancel(self):
        self.callback = None
        self.on_cancel()


class Desk:
    def __init__(self):
        self.views = FreshViews()
        self.display = Surface()
        self.user = Input()
        self.timer = Timer()
        self.flow = ReviewFlow(self.views, self.display, self.user, self.timer, clock=lambda: 5)
        self.ticket = self.flow.submit(ORIGIN, "head1", PROPOSED)

    def assert_closed(self):
        assert self.display.visible is None and self.user.pending is None
        assert self.timer.callback is None
        with pytest.raises(Unavailable):
            self.flow.claim(self.ticket, ORIGIN)


@pytest.mark.parametrize("event", ["revocation", "cancellation", "expiry", "shutdown"])
def test_timer_adapter_cannot_observe_retired_content_or_input(event):
    d = Desk()
    page = d.flow.show(d.ticket)
    d.user.pending = page
    observed = []
    d.timer.on_cancel = lambda: observed.append((d.display.visible is page, d.user.pending is page))
    if event == "revocation":
        d.views.granted = False
        d.flow.refresh()
    elif event == "cancellation":
        d.flow.cancel(d.ticket)
    elif event == "expiry":
        d.timer.callback()
    else:
        d.flow.close()
    d.assert_closed()
    assert observed == [(False, False)]


def test_disposal_still_stops_the_timer_if_the_renderer_reports_a_cleanup_failure():
    d = Desk()
    d.flow.show(d.ticket)
    clear = d.display.clear
    observed = []

    def fail(page):
        clear(page)
        raise RuntimeError("Synthetic cleanup failure")

    d.display.clear = fail
    d.timer.on_cancel = lambda: observed.append(d.display.visible is None)
    with pytest.raises(Unavailable):
        d.flow.cancel(d.ticket)
    assert observed == [True]
    d.assert_closed()


def change_before(page):
    object.__setattr__(page.before.items[0], "body", "Different original value.")


@pytest.mark.parametrize("phase", ["render", "input", "claim"])
def test_mutated_prior_snapshot_is_denied_even_when_new_reads_match_the_original_bytes(phase):
    d = Desk()
    baseline = d.views.current(ORIGIN).current
    if phase == "render":
        d.display.on_render = change_before
        with pytest.raises(Unavailable):
            d.flow.show(d.ticket)
    else:
        page = d.flow.show(d.ticket)
        assert page.before is not baseline and page.before.encode() == baseline.encode()
        if phase == "input":
            d.user.on_input = change_before
            with pytest.raises(Unavailable):
                d.flow.decide(page)
        else:
            assert d.flow.decide(page) is Outcome.APPROVED
            change_before(page)
            with pytest.raises(Unavailable):
                d.flow.claim(d.ticket, ORIGIN)
    assert d.views.current(ORIGIN).current.encode() == baseline.encode()
    d.assert_closed()


def test_mutating_the_shared_difference_cannot_relabel_the_original_position():
    d = Desk()
    d.display.on_render = lambda page: object.__setattr__(page.diff[0], "before_index", 7)
    with pytest.raises(Unavailable):
        d.flow.show(d.ticket)
    d.assert_closed()


def test_distinct_but_equal_reloads_still_release_the_exact_edited_bytes():
    d = Desk()
    first = d.flow.show(d.ticket)
    edited = d.flow.edit_failure(first, "trial", "고정 핀이 걸렸습니다.  ")
    assert edited.before.encode() == d.views.current(ORIGIN).current.encode()
    assert d.flow.decide(edited) is Outcome.APPROVED
    approval = d.flow.claim(d.ticket, ORIGIN)
    assert approval.base_revision == "head1" and approval.generation == 1
    assert approval.payload == edited.payload == edited.proposed.encode()
    assert approval.payload != first.payload
    d.assert_closed()
