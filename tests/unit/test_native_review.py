# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Only synthetic controls and a real volatile ReviewFlow. Never initialize a desktop or a CLR."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest

from bio_ce.handoff_flow import Outcome, ReviewFlow
from bio_ce.native_review import NativeReview
from bio_ce.project_state import Task
from bio_ce.state_drafts import Unavailable

from .test_handoff_flow import Access, BIND, DRAFT, REF, Timers


def reviewed_sources():
    from bio_ce.storage.project_session import ReviewedSource

    return (ReviewedSource(ref=REF, title="Sample policy", body="A synthetic source.", author="user_app",
                           ai_written=False, revision_number=1),)


class Controls:
    def __init__(self, events, transform):
        self.events = events
        self.transform = transform
        self.approval = False
        self.document = ""
        self.closed = False
        self.active = True
        self.on_read = None

    def show(self, document, edits, exclusions):
        assert not self.approval
        self.document = self.transform(document)
        self.edits = dict(edits)
        self.exclusions = tuple(exclusions)

    def read(self):
        if self.on_read:
            callback, self.on_read = self.on_read, None
            callback()
        return self.document if self.active and not self.closed else None

    def enable_approval(self, enabled):
        self.approval = enabled

    def erase(self):
        self.closed = True
        self.approval = False
        self.document = ""
        self.edits = {}
        self.exclusions = ()


class Lab:
    def __init__(self):
        self.access, self.clock = Access(), Timers()
        self.forms, self.results = [], []
        self.transform = lambda text: text
        self.final = None
        self.ui = NativeReview(self.factory, self.record)
        self.flow = ReviewFlow(self.access, self.ui.surface, self.ui.user, self.clock, clock=lambda: self.clock.now)
        self.draft = replace(DRAFT, tasks=(Task("work", "Review", "blocked"),),
                             items=(DRAFT.items[0], replace(DRAFT.items[1], task="work",
                                                          body="first\n<Review>e\u0301\u3164\ufe0f  ")))
        self.ticket = self.flow.submit(BIND, None, self.draft)

    def record(self, ticket, outcome):
        if outcome is Outcome.APPROVED:
            self.final = self.ui.final_page(ticket)
        self.results.append((ticket, outcome))

    def factory(self, events):
        control = Controls(events, self.transform)
        self.forms.append(control)
        return control

    def show(self):
        return self.ui.show(self.flow, self.ticket, BIND, evidence=reviewed_sources)

    def unavailable(self):
        with pytest.raises(Unavailable):
            self.flow.claim(self.ticket, BIND)
        assert all(outcome is not Outcome.APPROVED for _, outcome in self.results)
        assert all(form.closed and not form.document and not form.approval for form in self.forms)


def test_complete_comparison_requires_confirmation_then_separate_approval():
    lab = Lab()
    page = lab.show()
    form, = lab.forms
    assert not form.approval and not lab.results
    form.events.approve()
    assert not lab.results and not form.closed
    form.events.confirmed()
    assert form.approval and not lab.results
    assert all(piece in form.document for piece in (
        BIND.connection, BIND.space, REF.memory_id, REF.revision_id, "blocked", "work", "decision",
        "observation", "U+3164", "U+FE0F", "Escaped after", "\\u0301", "first",
    ))
    assert "\u3164" not in form.document and "\ufe0f" not in form.document
    assert form.edits == {"trial": lab.draft.items[1].body}
    assert set(form.exclusions) == {"storage", "trial"}
    assert not hasattr(lab.ui.surface, "take") and not hasattr(lab.ui.user, "render")
    assert not hasattr(page, "ticket") and not hasattr(page, "approve")
    form.events.approve()
    assert lab.results == [(lab.ticket, Outcome.APPROVED)]
    assert lab.flow.claim(lab.ticket, BIND).payload == lab.draft.encode()
    assert form.closed and not form.document and not form.edits
    form.events.approve()
    assert len(lab.results) == 1


@pytest.mark.parametrize("modify", [lambda text: text[:-1], lambda text: text.replace("e\u0301", "é"),
                                    lambda text: text.replace("blocked", "done"), lambda text: text + " "])
def test_render_readback_must_be_complete_and_exact(modify):
    lab = Lab()
    lab.transform = modify
    with pytest.raises(Unavailable):
        lab.show()
    lab.unavailable()


@pytest.mark.parametrize("change", ["tamper", "hidden", "dirty", "expired", "locked", "closed", "revoked"])
def test_changed_or_interrupted_display_never_authorizes(change):
    lab = Lab()
    lab.show()
    form, = lab.forms
    form.events.confirmed()
    assert form.approval
    if change == "tamper":
        form.document = form.document.replace("storage", "changed", 1)
    elif change == "hidden":
        form.active = False
    elif change == "dirty":
        form.events.dirty()
        assert not form.approval
    elif change == "expired":
        lab.clock.advance(900)
    elif change == "locked":
        form.events.interrupt()
    elif change == "closed":
        form.events.close()
    else:
        lab.access.permission = False
        form.events.refresh()
    form.events.approve()
    lab.unavailable()


def test_edit_and_exclude_use_fresh_pages_and_preserve_provenance():
    lab = Lab()
    start = lab.show()
    old = lab.forms[-1]
    old.events.confirmed()
    assert old.approval
    old.events.dirty()
    assert not old.approval
    old.events.edit("trial", "Changed reason.\nEnd. ")
    edited = lab.forms[-1]
    assert old.closed and not old.document and not edited.approval
    assert "Changed reason." in edited.document and "first" not in edited.document
    old.events.approve()
    assert not lab.results
    edited.events.confirmed()
    assert edited.approval
    edited.events.exclude("storage")
    final = lab.forms[-1]
    assert edited.closed and not edited.document and "storage" not in final.document
    edited.events.approve()
    assert not lab.results
    assert not final.approval
    final.events.confirmed()
    assert final.approval
    final.events.approve()
    approval = lab.flow.claim(lab.ticket, BIND)
    expected = replace(lab.draft, items=(replace(lab.draft.items[1], body="Changed reason.\nEnd. "),))
    assert approval.payload == expected.encode() and approval.generation == start.generation + 2
    assert lab.final.generation == approval.generation and lab.final.payload == approval.payload
    with pytest.raises(Unavailable):
        lab.ui.final_page(lab.ticket)


@pytest.mark.parametrize("key,body", [("storage", "changed"), ("trial", " "), ("trial", "x" * 513)])
def test_invalid_edits_retire_the_old_form(key, body):
    lab = Lab()
    lab.show()
    old = lab.forms[-1]
    old.events.edit(key, body)
    old.events.approve()
    lab.unavailable()


def test_rejection_and_reentrant_invalidation_do_not_leave_receipts():
    lab = Lab()
    lab.show()
    lab.forms[-1].events.reject()
    assert lab.results == [(lab.ticket, Outcome.REFUSED)]
    lab.unavailable()
    lab = Lab()
    lab.show()
    form = lab.forms[-1]
    form.events.confirmed()
    form.on_read = lab.ui.interrupt
    form.events.approve()
    lab.unavailable()


def test_only_owner_thread_may_touch_controls_or_decide():
    lab = Lab()
    lab.show()
    form, = lab.forms
    with ThreadPoolExecutor(max_workers=1) as pool:
        with pytest.raises(Unavailable):
            pool.submit(form.events.confirmed).result(timeout=3)
        assert not form.approval
        form.events.confirmed()
        with pytest.raises(Unavailable):
            pool.submit(form.events.focus_lost).result(timeout=3)
        with pytest.raises(Unavailable):
            pool.submit(form.events.approve).result(timeout=3)
    assert not lab.results and form.approval
    lab.ui.interrupt()
    lab.unavailable()


def test_removals_prior_origin_and_order_are_explained_before_batch_approval():
    lab = Lab()
    lab.flow.cancel(lab.ticket)
    before = replace(lab.draft, items=(replace(lab.draft.items[1], origin="assessment"), lab.draft.items[0]))
    lab.access.view = replace(lab.access.view, current=before, revision="base-17")
    proposed = replace(lab.draft, items=(lab.draft.items[0],))
    lab.ticket = lab.flow.submit(BIND, "base-17", proposed)
    lab.show()
    form, = lab.forms
    assert all(word in form.document for word in ("base-17", "deletion", "assessment", "1 -> 0", "trial"))
    assert "trial" in form.exclusions and "trial" not in form.edits
    lab.ui.interrupt()
    lab.unavailable()


def test_session_interrupt_between_render_and_owner_dispatch_blocks_final_page():
    from threading import Event

    from bio_ce.native_review import _WinFormsFactory

    lab = Lab()

    class SyntheticFactory(_WinFormsFactory):
        def __init__(self):
            self.stopped = Event()

        def start(self, stop):
            self.callback = stop

        def __call__(self, events):
            return lab.factory(events)

        def dispose(self):
            self.stopped.set()

    factory = SyntheticFactory()
    attempts = []

    def result(ticket, outcome):
        if outcome is Outcome.APPROVED:
            # The worker's cancellation signal is immediate. Its owner-thread callback
            # cannot run until this synchronous result handler returns.
            factory.stopped.set()
            try:
                attempts.append(ui.final_page(ticket))
            except Unavailable:
                attempts.append(None)
                flow.cancel(ticket)

    ui = NativeReview(factory, result)
    flow = ReviewFlow(lab.access, ui.surface, ui.user, lab.clock, clock=lambda: lab.clock.now)
    ticket = flow.submit(BIND, None, lab.draft)
    ui.show(flow, ticket, BIND, evidence=reviewed_sources)
    lab.forms[-1].events.confirmed()
    lab.forms[-1].events.approve()
    assert attempts == [None]
    with pytest.raises(Unavailable):
        flow.claim(ticket, BIND)
    factory.callback()


def test_one_failed_dismissal_callback_does_not_leave_another_window_exposed():
    lab = Lab()
    lab.access.by_binding = True
    second = replace(BIND, connection="second")
    extra = lab.flow.submit(second, None, lab.draft)
    lab.show()
    lab.ui.show(lab.flow, extra, second, evidence=reviewed_sources)

    def broken(*_):
        raise RuntimeError("synthetic callback failure")

    lab.ui._result = broken
    try:
        lab.ui.interrupt()
    except Unavailable:
        pass
    assert len(lab.forms) == 2 and all(form.closed and not form.document for form in lab.forms)
    for ticket in (lab.ticket, extra):
        with pytest.raises(Unavailable):
            lab.flow.claim(ticket, BIND)


def test_review_distinguishes_utf8_size_and_real_line_boundaries_after_edit():
    lab = Lab()
    lab.show()
    form = lab.forms[-1]
    assert f"{len(lab.draft.encode())} bytes" in form.document
    assert "trial [2 lines]" in form.document
    form.events.edit("trial", "한글\ntext\n")
    revised = lab.forms[-1]
    assert "trial [3 lines]" in revised.document
    assert "trial [2 lines]" not in revised.document


def test_confirmation_is_for_one_display_even_when_the_revision_is_unchanged():
    lab = Lab()
    first = lab.show()
    old, = lab.forms
    old.events.confirmed()
    assert old.approval
    again = lab.show()
    form = lab.forms[-1]
    assert again.payload == first.payload and again.generation == first.generation and again is not first
    assert old.closed and not form.approval
    old.events.confirmed()
    old.events.approve()
    form.events.approve()
    assert not form.approval and not lab.results
    form.events.confirmed()
    assert form.approval
    form.events.focus_lost()
    form.events.refresh()
    form.events.approve()
    assert not form.approval and not lab.results and not form.closed
    form.events.confirmed()
    form.events.approve()
    assert lab.results == [(lab.ticket, Outcome.APPROVED)]


@pytest.mark.parametrize("step", ["confirm", "approve", "consume"])
def test_focus_loss_during_readback_cannot_rearm_or_authorize(step):
    lab = Lab()
    lab.show()
    form, = lab.forms
    if step == "confirm":
        form.on_read = form.events.focus_lost
        form.events.confirmed()
    else:
        form.events.confirmed()
        assert form.approval
        if step == "consume":
            def on_first_read():
                form.on_read = form.events.focus_lost

            form.on_read = on_first_read
        else:
            form.on_read = form.events.focus_lost
    form.events.approve()
    assert not form.approval and all(result is not Outcome.APPROVED for _, result in lab.results)
    lab.ui.interrupt()
    lab.unavailable()


def test_dirty_editor_cannot_be_rearmed_by_confirmation():
    lab = Lab()
    lab.show()
    form, = lab.forms
    form.events.confirmed()
    form.events.dirty()
    form.events.confirmed()
    assert not form.approval and not lab.results
    form.events.reject()
    assert lab.results == [(lab.ticket, Outcome.REFUSED)]
    lab.unavailable()


@pytest.mark.parametrize("problem", ["tamper", "revoked", "expired"])
def test_confirmation_revalidates_before_enabling_the_button(problem):
    lab = Lab()
    lab.show()
    form, = lab.forms
    if problem == "tamper":
        form.document += " "
    elif problem == "revoked":
        lab.access.permission = False
    else:
        lab.clock.advance(900)
    form.events.confirmed()
    assert not form.approval and form.closed
    lab.unavailable()


def test_native_buttons_are_separate_focused_mouse_actions_without_a_default(monkeypatch):
    import sys
    from threading import Event
    from types import SimpleNamespace
    from unittest.mock import Mock

    from bio_ce.native_review import _WinFormsControls

    class Signal(list):
        def __iadd__(self, callback):
            self.append(callback)
            return self

        def fire(self, *args):
            for callback in self:
                callback(*args)

    class Widget:
        def __init__(self):
            self.Controls = SimpleNamespace(Add=self.add)
            self.Enabled = self.ContainsFocus = True
            for name in ("MouseClick", "Click", "SelectedIndexChanged", "TextChanged", "FormClosing",
                         "Activated", "Deactivate", "Tick"):
                setattr(self, name, Signal())

        def add(self, child):
            child.Parent = self

    monkeypatch.setitem(sys.modules, "System.Drawing", SimpleNamespace(Size=lambda *parts: parts))
    forms = SimpleNamespace(Form=Widget, TextBox=Widget, Button=Widget, ComboBox=Widget, Label=Widget,
                            FlowLayoutPanel=Widget, Timer=Widget, MouseButtons=SimpleNamespace(Left=1),
                            FormStartPosition=SimpleNamespace(CenterParent=1), AutoScaleMode=SimpleNamespace(Dpi=1),
                            ScrollBars=SimpleNamespace(Vertical=1), ComboBoxStyle=SimpleNamespace(DropDownList=1),
                            DockStyle=SimpleNamespace(Top=1, Bottom=2, Fill=3))
    events = Mock()
    factory = SimpleNamespace(forms=forms, stopped=Event())
    ui = _WinFormsControls(factory, events)
    assert ui.form.AcceptButton is None and not ui.approve.Enabled
    assert ui.confirm.Parent.Dock != ui.approve.Parent.Dock
    assert "전체 확인" in ui.confirm.Text
    assert not ui.confirm.Click and not ui.approve.Click
    left = SimpleNamespace(Button=1, Clicks=1)
    ui.approve.MouseClick.fire(ui.approve, left)
    events.approve.assert_not_called()
    for button, callback in ((ui.confirm, events.confirmed), (ui.approve, events.approve)):
        button.Enabled = True
        ui.form.ContainsFocus = False
        button.MouseClick.fire(button, left)
        ui.form.ContainsFocus = True
        button.MouseClick.fire(button, SimpleNamespace(Button=2, Clicks=1))
        button.MouseClick.fire(button, SimpleNamespace(Button=1, Clicks=2))
        callback.assert_not_called()
        button.MouseClick.fire(button, left)
        callback.assert_called_once_with()
    ui.form.Deactivate.fire()
    events.focus_lost.assert_called_once_with()
