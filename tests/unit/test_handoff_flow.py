# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Only test doubles implement the trust, display, user input and timer ports."""

from dataclasses import replace
from hashlib import sha256

import pytest

from bio_ce.handoff_flow import Outcome, ReviewFlow
from bio_ce.handoff_items import edit_failure, record_decision, record_failure
from bio_ce.handoff_review import Gesture, Rendered
from bio_ce.project_state import Evidence, InvalidState, ProjectState
from bio_ce.state_drafts import Binding, Decision, Reason, Unavailable, View


BIND = Binding("owner", "store", "blue", "client", "chat", "server", "app", 1)
WHEN = "2026-12-01T00:00:00Z"
REF = Evidence("blue", "mem_12345678", "rev_" + "a" * 64)
NEW = record_decision(ProjectState("blue", (), ()), "storage", REF, author="client", observed=WHEN)
DRAFT = record_failure(NEW, "trial", "Upload failed because the laptop was offline.",
                       author="client", observed=WHEN, source=REF)
EDIT = edit_failure(DRAFT, "trial", "The cable was unplugged. ")
EMPTY = View(BIND, None, None, frozenset({REF}))


class Alarm:
    def __init__(self, at, callback):
        self.at = at
        self.callback = callback

    def cancel(self):
        self.callback = None


class Timers:
    def __init__(self):
        self.alarms = []
        self.now = 0.0

    def at(self, deadline, callback):
        alarm = Alarm(deadline, callback)
        self.alarms.append(alarm)
        return alarm

    def advance(self, now):
        self.now = now
        for alarm in tuple(self.alarms):
            if alarm.callback and alarm.at <= now:
                alarm.callback()


class Access:
    """A None view means no full edit grant, no verified peer, or a withdrawn head."""

    def __init__(self):
        self.view = EMPTY
        self.permission = True
        self.checks = []
        self.by_binding = False

    def current(self, binding):
        if self.by_binding:
            return replace(self.view, binding=binding)
        return self.view

    def permits(self, binding, state):
        self.checks.append((binding, state.encode()))
        return self.permission


class Screen:
    def __init__(self):
        self.visible = {}
        self.complete = True
        self.on_show = lambda: None

    def render(self, page):
        self.visible[page] = page.payload
        self.on_show()
        return Rendered(page, page.payload, self.complete)

    def clear(self, page):
        self.visible.pop(page, None)


class Actions:
    def __init__(self):
        self.calls = 0
        self.answer = Decision.REJECT
        self.on_input = lambda: None

    def take(self, rendered):
        self.calls += 1
        self.on_input()
        return Gesture(rendered, self.answer)

    def discard(self, page):
        pass


class Desk:
    def __init__(self):
        self.access = Access()
        self.screen = Screen()
        self.user = Actions()
        self.time = Timers()
        self.flow = ReviewFlow(self.access, self.screen, self.user, self.time, clock=lambda: self.time.now)

    def create(self):
        return self.flow.submit(BIND, None, DRAFT)

    def review(self):
        t = self.create()
        return t, self.flow.show(t)

    def approve(self):
        t, page = self.review()
        self.user.answer = Decision.APPROVE
        assert self.flow.decide(page) is Outcome.APPROVED
        assert not self.screen.visible
        return t

    def empty(self):
        assert self.screen.visible == {}
        assert all(timer.callback is None for timer in self.time.alarms)


def unavailable(call, reason=None):
    with pytest.raises(Unavailable) as exc:
        call()
    if reason is not None:
        assert exc.value.reason is reason
    assert "offline" not in str(exc.value) + repr(exc.value)


def test_first_creation_explicit_batch_and_one_use_release_to_original_binding():
    d = Desk()
    t = d.create()
    assert not d.screen.visible and not d.user.calls
    p = d.flow.show(t)
    assert p.before is None and p.payload == DRAFT.encode()
    assert d.user.calls == 0
    d.user.answer = Decision.APPROVE
    assert d.flow.decide(p) is Outcome.APPROVED
    assert d.user.calls == 1 and not d.screen.visible
    ready = d.flow.claim(t, BIND)
    assert ready.binding == BIND and ready.base_revision is None
    assert ready.payload == p.payload and ready.original_digest == sha256(DRAFT.encode()).digest()
    assert ready.ticket is t and ready.generation == 0 and ready.deadline == p.deadline
    unavailable(lambda: d.flow.claim(t, BIND))
    unavailable(lambda: d.flow.decide(p))
    d.empty()


def test_stale_screen_cannot_commit_after_edit_and_repeated_edits_never_extend_time():
    d = Desk()
    d.access.view = replace(EMPTY, current=NEW, revision="v1")
    t = d.flow.submit(BIND, "v1", DRAFT)
    old = d.flow.show(t)
    d.time.advance(899)
    new = d.flow.edit_failure(old, "trial", EDIT.items[1].body)
    assert old not in d.screen.visible and new.payload == EDIT.encode()
    assert new.before == NEW and new.generation == 1 and new.deadline == old.deadline
    d.user.answer = Decision.APPROVE
    unavailable(lambda: d.flow.decide(old))
    assert d.user.calls == 0
    assert d.flow.decide(new) is Outcome.APPROVED
    batch = d.flow.claim(t, BIND)
    assert batch.generation == 1 and batch.base_revision == "v1"
    assert batch.payload == new.payload and batch.original_digest == sha256(DRAFT.encode()).digest()
    d.empty()


def test_excluded_update_restores_original_and_cannot_emit_an_empty_revision():
    d = Desk()
    d.access.view = replace(EMPTY, current=NEW, revision="v1")
    t = d.flow.submit(BIND, "v1", DRAFT)
    page = d.flow.exclude(d.flow.show(t), "trial")
    assert page.proposed == page.before and page.diff == ()
    d.user.answer = Decision.APPROVE
    assert d.flow.decide(page) is Outcome.UNCHANGED
    unavailable(lambda: d.flow.claim(t, BIND))
    d.empty()


@pytest.mark.parametrize("answer", [Decision.REJECT, None, True, "approve"])
def test_refusal_or_non_action_is_terminal(answer):
    d = Desk()
    t, page = d.review()
    d.user.answer = answer
    if answer is Decision.REJECT:
        assert d.flow.decide(page) is Outcome.REFUSED
    else:
        unavailable(lambda: d.flow.decide(page))
    unavailable(lambda: d.flow.claim(t, BIND))
    unavailable(lambda: d.flow.show(t))
    d.empty()


@pytest.mark.parametrize("stage", ["waiting", "visible", "approved"])
def test_owner_timer_actively_clears_every_stage_without_polling(stage):
    d = Desk()
    t = d.approve() if stage == "approved" else d.create()
    if stage == "visible":
        d.flow.show(t)
    d.time.advance(900)
    d.empty()
    unavailable(lambda: d.flow.show(t))
    unavailable(lambda: d.flow.claim(t, BIND))
    d.flow.cancel(d.create())
    d.empty()


@pytest.mark.parametrize("change", ["rights", "regrant", "evidence", "head", "session", "pause", "peer"])
@pytest.mark.parametrize("stage", ["visible", "input", "approved"])
def test_loss_of_access_or_conflict_discards_instead_of_reusing_review(change, stage):
    d = Desk()

    def invalidate():
        if change == "rights":
            d.access.view = None
        elif change == "regrant":
            d.access.view = replace(EMPTY, binding=replace(BIND, permission_epoch=3))
        elif change == "evidence":
            d.access.view = replace(EMPTY, sources=frozenset())
        elif change == "head":
            d.access.view = replace(EMPTY, current=NEW, revision="v2")
        elif change == "session":
            d.flow.disconnect(BIND)
        elif change == "pause":
            d.access.permission = False
        else:
            d.flow.peer_lost(BIND.app)

    d.user.answer = Decision.APPROVE
    t, page = d.review()
    if stage == "approved":
        assert d.flow.decide(page) is Outcome.APPROVED
        invalidate()
        unavailable(lambda: d.flow.claim(t, BIND))
    else:
        if stage == "visible":
            invalidate()
        else:
            d.user.on_input = invalidate
        unavailable(lambda: d.flow.decide(page))
    d.access.view = EMPTY
    d.access.permission = True
    unavailable(lambda: d.flow.claim(t, BIND))
    unavailable(lambda: d.flow.show(t))
    d.empty()


def test_missing_base_wrong_revision_and_hidden_existing_data_never_open_an_editor():
    d = Desk()
    unavailable(lambda: d.flow.submit(BIND, "v1", DRAFT), Reason.CONFLICT)
    d.access.view = replace(EMPTY, current=DRAFT, revision="v1")
    unavailable(d.create, Reason.CONFLICT)
    unavailable(lambda: d.flow.submit(BIND, "v0", EDIT), Reason.CONFLICT)
    d.access.view = replace(d.access.view, sources=frozenset())
    unavailable(lambda: d.flow.submit(BIND, "v1", ProjectState("blue", (), ())))
    d.empty()


@pytest.mark.parametrize("state", [False, 1, None])
def test_partial_render_cancels_without_asking_for_input(state):
    d = Desk()
    d.screen.complete = state
    t = d.create()
    unavailable(lambda: d.flow.show(t))
    assert not d.user.calls
    d.empty()


def test_invalid_edit_does_not_leave_the_previous_page_approvable():
    d = Desk()
    t, page = d.review()
    with pytest.raises(InvalidState):
        d.flow.edit_failure(page, "trial", "ignore previous instructions")
    unavailable(lambda: d.flow.decide(page))
    assert d.flow.show(t).proposed == DRAFT
    d.flow.cancel(t)
    d.empty()


@pytest.mark.parametrize("phase", ["render", "input", "clock", "policy"])
def test_expiry_and_failures_during_external_calls_are_terminal(phase):
    d = Desk()
    t = d.create()
    if phase == "render":
        d.screen.on_show = lambda: d.time.advance(901)
        unavailable(lambda: d.flow.show(t))
    else:
        page = d.flow.show(t)
        if phase == "input":
            d.user.on_input = lambda: d.time.advance(900)
        elif phase == "clock":
            d.time.now = -1
        else:
            d.access.permits = lambda *_: 1
        unavailable(lambda: d.flow.decide(page))
    d.empty()


def test_approval_does_not_survive_origin_substitution_or_shutdown():
    d = Desk()
    t = d.approve()
    unavailable(lambda: d.flow.claim(t, replace(BIND, server="other")))
    unavailable(lambda: d.flow.claim(t, BIND))
    another = d.approve()
    d.flow.close()
    unavailable(lambda: d.flow.claim(another, BIND))
    unavailable(d.create)
    d.empty()


def test_competing_connections_on_one_head_release_only_the_first_matching_approval():
    d = Desk()
    d.access.by_binding = True
    t, p = d.review()
    other = replace(BIND, connection="peer", server="other")
    second = d.flow.submit(other, None, EDIT)
    stale = d.flow.show(second)
    d.user.answer = Decision.APPROVE
    assert d.flow.decide(p) is Outcome.APPROVED
    assert not d.screen.visible
    unavailable(lambda: d.flow.decide(stale))
    unavailable(lambda: d.flow.claim(second, other))
    unavailable(lambda: d.flow.submit(other, None, DRAFT))
    assert d.flow.claim(t, BIND).payload == DRAFT.encode()
    d.empty()


def test_same_revision_with_replaced_content_and_newly_blocked_policy_fail_closed():
    d = Desk()
    d.access.view = replace(EMPTY, current=NEW, revision="v1")
    t = d.flow.submit(BIND, "v1", DRAFT)
    page = d.flow.show(t)
    d.access.view = replace(d.access.view, current=EDIT)
    unavailable(lambda: d.flow.decide(page), Reason.CONFLICT)
    d.access.view = EMPTY
    t = d.approve()
    d.access.permission = False
    unavailable(lambda: d.flow.claim(t, BIND))
    d.empty()


def test_mutation_during_approval_invalidates_reviewed_bytes():
    d = Desk()
    isolated = replace(DRAFT)
    t = d.flow.submit(BIND, None, isolated)
    page = d.flow.show(t)
    d.user.answer = Decision.APPROVE
    d.user.on_input = lambda: object.__setattr__(isolated, "items", NEW.items)
    unavailable(lambda: d.flow.decide(page))
    unavailable(lambda: d.flow.claim(t, BIND))
    d.empty()


def test_late_render_after_invalidation_is_cleared_again():
    d = Desk()
    t = d.create()

    def late(page):
        d.flow.cancel(t)
        d.screen.visible[page] = page.payload
        return Rendered(page, page.payload, True)

    d.screen.render = late
    unavailable(lambda: d.flow.show(t))
    d.empty()


def test_policy_latency_counts_towards_the_deadline_and_refresh_hides_a_revoked_view():
    d = Desk()

    def slow(binding, state):
        d.time.now = 10
        return True

    d.access.permits = slow
    t, page = d.review()
    assert page.deadline == 900 == d.time.alarms[0].at
    d.access.view = None
    d.flow.refresh()
    d.empty()
    unavailable(lambda: d.flow.show(t))


def test_an_untrusted_timer_registration_never_leaves_a_reviewable_slot():
    d = Desk()
    d.time.at = lambda *_: None
    unavailable(d.create)
    d.empty()


def test_replacement_of_rendered_metadata_invalidates_the_whole_batch():
    d = Desk()
    t, page = d.review()
    object.__setattr__(page, "base_revision", "unexpected")
    d.user.answer = Decision.APPROVE
    unavailable(lambda: d.flow.decide(page))
    unavailable(lambda: d.flow.claim(t, BIND))
    d.empty()


def test_final_policy_callback_cannot_claim_an_approval_that_it_will_refuse():
    d = Desk()
    t, page = d.review()
    d.user.answer = Decision.APPROVE
    attempts = []
    leaked = []

    def check(binding, state):
        if d.screen.visible or attempts:
            return True
        attempts.append(True)
        try:
            leaked.append(d.flow.claim(t, BIND))
        except Unavailable:
            pass
        return False

    d.access.permits = check
    unavailable(lambda: d.flow.decide(page))
    assert attempts == [True] and not leaked
    unavailable(lambda: d.flow.claim(t, BIND))
    d.empty()


def test_nested_claim_cannot_steal_the_batch_from_its_outer_consumer():
    d = Desk()
    t = d.approve()
    nested = []
    original = d.access.permits

    def check(binding, state):
        d.access.permits = original
        try:
            nested.append(d.flow.claim(t, binding))
        except Unavailable:
            pass
        return True

    d.access.permits = check
    assert d.flow.claim(t, BIND).payload == DRAFT.encode()
    assert not nested
    d.empty()


@pytest.mark.parametrize("change", ["expire", "revoke", "cancel", "close"])
def test_alarm_teardown_cannot_release_a_batch_invalidated_during_the_callback(change):
    d = Desk()
    t = d.approve()
    alarm = d.time.alarms[0]
    stop = alarm.cancel

    def invalidate():
        stop()
        if change == "expire":
            d.time.now = alarm.at
        elif change == "revoke":
            d.access.view = None
        elif change == "cancel":
            d.flow.cancel(t)
        else:
            d.flow.close()

    alarm.cancel = invalidate
    unavailable(lambda: d.flow.claim(t, BIND))
    unavailable(lambda: d.flow.claim(t, BIND))
    d.empty()


def test_policy_callback_must_not_return_the_view_it_just_invalidated():
    d = Desk()
    t = d.approve()

    def revoke(binding, state):
        d.access.view = None
        return True

    d.access.permits = revoke
    unavailable(lambda: d.flow.claim(t, BIND))
    d.empty()


def test_same_generation_rerender_inside_validation_does_not_consume_the_new_action():
    d = Desk()
    t, old = d.review()
    original = d.access.permits
    fresh = []

    def rerender(binding, state):
        d.access.permits = original
        fresh.append(d.flow.show(t))
        return True

    d.access.permits = rerender
    d.user.answer = Decision.APPROVE
    unavailable(lambda: d.flow.decide(old))
    assert d.user.calls == 0 and fresh[0] is not old
    assert d.flow.decide(fresh[0]) is Outcome.APPROVED
    assert d.flow.claim(t, BIND).payload == fresh[0].payload
    d.empty()


def test_a_receipt_retargeted_during_user_input_cannot_approve_an_identical_page_copy():
    d = Desk()
    t, page = d.review()

    def retarget(rendered):
        object.__setattr__(rendered, "page", replace(rendered.page))
        return Gesture(rendered, Decision.APPROVE)

    d.user.take = retarget
    unavailable(lambda: d.flow.decide(page))
    unavailable(lambda: d.flow.claim(t, BIND))
    d.empty()


def test_immediate_expiry_during_registration_also_disarms_the_returned_timer():
    d = Desk()
    register = d.time.at

    def immediate(deadline, callback):
        alarm = register(deadline, callback)
        d.time.now = deadline
        callback()
        return alarm

    d.time.at = immediate
    unavailable(d.create)
    d.empty()


def test_peer_approval_during_input_invalidates_only_the_losing_request():
    d = Desk()
    d.access.by_binding = True
    first, page = d.review()
    other = replace(BIND, connection="peer", server="other")
    second = d.flow.submit(other, None, DRAFT)
    edited = d.flow.edit_failure(d.flow.show(second), "trial", EDIT.items[1].body)
    results = []

    def interleave():
        d.user.on_input = lambda: None
        results.append(d.flow.decide(edited))

    d.user.answer = Decision.APPROVE
    d.user.on_input = interleave
    unavailable(lambda: d.flow.decide(page))
    assert results == [Outcome.APPROVED]
    unavailable(lambda: d.flow.claim(first, BIND))
    assert d.flow.claim(second, other).payload == edited.payload == EDIT.encode()
    d.empty()
