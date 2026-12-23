# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A single desktop owner meters first displays, not pages, polls or acknowledgements."""

from contextlib import contextmanager, nullcontext
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from bio_ce import handoff_runtime as rt
from bio_ce.control_store import MODE_AUTO_MEMORY, MODE_PAUSED
from tests.integration.test_handoff_consumption import _pin, _request
from tests.integration.test_handoff_runtime import SyntheticForm
from tests.integration.test_project_session import project  # noqa: F401


@pytest.fixture
def login(project, monkeypatch):
    p = project
    gui = _pin("gui", 20)
    clock = SimpleNamespace(ms=100_000)
    monkeypatch.setattr(rt, "_ms", lambda: clock.ms)
    monkeypatch.setattr(rt, "local_identity", lambda *_: gui.identity)
    forms, reports = [], []

    @contextmanager
    def desktop():
        class Display(SyntheticForm):
            def show(self, document, edits, exclusions):
                self.shown_at = clock.ms
                forms.append(self)
                super().show(document, edits, exclusions)

        def create(events):
            return Display(events)

        create.stopped = Event()
        timers = SimpleNamespace(at=lambda *_: SimpleNamespace(cancel=lambda: None))
        with rt.DesktopReviews(p.path, None, create, timers, report=reports.append) as desk:
            yield desk

    def submit(desk, *, space=None, cid=None, pid=21, body="Synthetic issue.", epoch=7):
        pin = _pin("mcp", pid)
        pin.close = Mock()
        pin.clone = lambda: nullcontext(pin)
        binding = rt._binding(p.path, cid or p.cid, space or p.sid, pin.identity, gui.identity, epoch)
        state = replace(p.state, space=binding.space, items=(replace(p.note, body=body),))
        request = _request(binding, state)
        result = desk.dispatch(request, pin)
        return SimpleNamespace(request=request, pin=pin, result=result)

    return SimpleNamespace(**locals())


def _denied(desk, attempt):
    assert attempt.result == rt.Reply("UNAVAILABLE")
    assert attempt.request.request_id not in desk._pending
    assert attempt.request.binding not in desk._sessions
    attempt.pin.close.assert_called_once_with()


@pytest.mark.parametrize("end", ["reject", "close", "cancel"])
def test_first_display_starts_interval_and_decline_does_not_extend_or_reset_it(login, end):
    a = login
    with a.desktop() as desk:
        first = a.submit(desk)
        assert first.result.status == "PENDING"
        a.clock.ms += 5_000
        if end == "cancel":
            assert desk.dispatch(rt._next(first.request, "CANCEL"), first.pin).status == "ACK"
        else:
            getattr(a.forms[-1].events, end)()
        first.pin.close.assert_called_once_with()
        _denied(desk, a.submit(desk))
        a.clock.ms += 24_999
        _denied(desk, a.submit(desk, pid=33, body="A different proposal.", epoch=11))
        assert len(a.forms) == 1 and not desk._pending and not desk._sessions
        a.clock.ms += 1
        assert a.submit(desk).result.status == "PENDING"
        assert len(a.forms) == 2 and not a.reports


def test_five_first_displays_across_connections_use_a_rolling_minute(login):
    a = login
    another = a.p.control.create_grant("codex", mode=MODE_AUTO_MEMORY)[0].connection_id
    spaces = [a.p.control.create_space(f"Desk {i}").space_id for i in range(5)]
    with a.desktop() as desk:
        # Both the same space on another grant and another space on the first grant are independent.
        for i, (cid, sid) in enumerate([(a.p.cid, a.p.sid), (another, a.p.sid),
                                        (a.p.cid, spaces[0]), (another, spaces[1]), (a.p.cid, spaces[2])]):
            a.clock.ms = 100_000 + i * 1_000
            assert a.submit(desk, cid=cid, space=sid, pid=40 + i).result.status == "PENDING"
            a.forms[-1].events.reject()
        a.clock.ms = 159_999
        _denied(desk, a.submit(desk, cid=another, space=spaces[3]))
        assert len(a.forms) == 5
        a.clock.ms += 1
        assert a.submit(desk, cid=another, space=spaces[3]).result.status == "PENDING"
        a.forms[-1].events.close()
        _denied(desk, a.submit(desk, space=spaces[4]))
        a.clock.ms += 1_000
        assert a.submit(desk, space=spaces[4]).result.status == "PENDING"
        assert len(a.forms) == 7
    with a.desktop() as again:
        assert a.submit(again, space=spaces[4]).result.status == "PENDING"


def test_lost_authority_before_show_costs_no_display_and_releases_every_resource(login, monkeypatch):
    a = login
    with a.desktop() as desk:
        submit = desk._flow.submit
        tickets = []

        def revoke(*args):
            ticket = submit(*args)
            tickets.append(ticket)
            a.p.control.set_mode(a.p.cid, MODE_PAUSED)
            return ticket

        with monkeypatch.context() as patch:
            patch.setattr(desk._flow, "submit", revoke)
            _denied(desk, a.submit(desk))
        assert len(tickets) == 1 and not desk._flow.contains(tickets[0]) and not a.forms
        a.p.control.set_mode(a.p.cid, MODE_AUTO_MEMORY)
        assert a.submit(desk).result.status == "PENDING"
        assert len(a.forms) == 1


def test_edits_and_result_do_not_spend_extra_display_slots_or_get_throttled(login):
    a = login
    spaces = [a.p.control.create_space(f"Table {i}").space_id for i in range(5)]
    with a.desktop() as desk:
        for sid in spaces[:4]:
            assert a.submit(desk, space=sid).result.status == "PENDING"
            a.forms[-1].events.reject()
        last = a.submit(desk)
        assert last.result.status == "PENDING"
        for text in ("First correction.", "Second correction."):
            current = a.forms[-1]
            current.events.dirty()
            current.events.edit(a.p.note.key, text)
            assert text in a.forms[-1].document
        a.forms[-1].events.confirmed()
        a.forms[-1].events.approve()
        poll = rt._next(last.request, "POLL")
        answer = desk.dispatch(poll, last.pin)
        assert answer.status == "APPROVED" and b"Second correction." in answer.payload
        assert desk.dispatch(rt._next(poll, "RESULT", "UNAVAILABLE"), last.pin).status == "ACK"
        assert a.reports == ["UNAVAILABLE"] and not desk._pending
        _denied(desk, a.submit(desk, space=spaces[4]))
        assert len(a.forms) == 7


@pytest.mark.parametrize("limit", ["pair", "desktop"])
def test_delayed_render_measures_the_interval_from_the_first_actual_show(login, monkeypatch, limit):
    a = login
    other = [a.p.control.create_space(f"Window {i}").space_id for i in range(5)] if limit == "desktop" else []
    with a.desktop() as desk:
        factory = desk._ui._factory

        def slow_render(events):
            form = factory(events)
            a.clock.ms += 5_000
            return form

        with monkeypatch.context() as patch:
            patch.setattr(desk._ui, "_factory", slow_render)
            assert a.submit(desk).result.status == "PENDING"
        shown = a.clock.ms
        assert shown == 105_000 and a.forms[-1].shown_at == shown
        a.forms[-1].events.reject()
        for sid in other[:4]:
            assert a.submit(desk, space=sid).result.status == "PENDING"
            a.forms[-1].events.close()
        sid = other[-1] if other else a.p.sid
        interval = 60_000 if other else 30_000
        a.clock.ms = shown + interval - 1
        _denied(desk, a.submit(desk, space=sid))
        assert len(a.forms) == (5 if other else 1)
        a.clock.ms += 1
        assert a.submit(desk, space=sid).result.status == "PENDING"
        assert a.forms[-1].shown_at == shown + interval


@pytest.mark.parametrize("event", ["failed", "revoked", "expired"])
def test_failure_or_loss_of_authority_during_render_does_not_show_or_spend_a_slot(login, monkeypatch, event):
    a = login
    with a.desktop() as desk:
        factory = desk._ui._factory
        seen = []

        def interrupt(events):
            seen.append(event)
            if event == "failed":
                raise RuntimeError("synthetic render failure")
            if event == "revoked":
                a.p.control.set_mode(a.p.cid, MODE_PAUSED)
            else:
                a.clock.ms += 60_000
            return factory(events)

        with monkeypatch.context() as patch:
            patch.setattr(desk._ui, "_factory", interrupt)
            _denied(desk, a.submit(desk))
        assert seen == [event] and not a.forms and not desk._ui._views
        if event == "revoked":
            a.p.control.set_mode(a.p.cid, MODE_AUTO_MEMORY)
        assert a.submit(desk).result.status == "PENDING"
        assert len(a.forms) == 1


def test_reentrant_cancel_during_reservation_does_not_show_a_retired_page(login, monkeypatch):
    a = login
    with a.desktop() as desk:
        reserve = desk._reserve_display
        canceled = []

        def cancel(slot):
            desk._flow.cancel(slot.ticket)
            canceled.append(slot.ticket)
            reserve(slot)

        with monkeypatch.context() as patch:
            patch.setattr(desk, "_reserve_display", cancel)
            _denied(desk, a.submit(desk))
        assert len(canceled) == 1 and not a.forms and not desk._ui._views
        assert a.submit(desk).result.status == "PENDING"
