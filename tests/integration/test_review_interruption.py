# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Real owner, wire, evidence and synthetic DB. The in-memory channel fails only the reply."""

from dataclasses import replace
from hashlib import sha256
import json
from threading import Event
from types import SimpleNamespace

import pytest

from bio_ce import handoff_runtime as runtime, handoff_wire as wire
from bio_ce.core.models import SourceProvenance
from bio_ce.project_state import Evidence
from tests.integration.test_project_session import project  # noqa: F401 - synthetic database pair
from tests.unit.test_native_review import Controls


class Pin:
    def __init__(self, identity):
        self.identity = identity
        self.closed = False

    def check(self):
        if self.closed:
            raise runtime.Unavailable()

    def clone(self):
        self.check()
        return Pin(self.identity)

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class Interrupted:
    def __init__(self, request, peer, desk):
        self.request, self.peer, self.desk = request, peer, desk
        self.ready = self.failed_status = self.slot = self.guard = None

    def pin(self):
        return self.peer.clone()

    def receive(self):
        req = self.request
        if self.ready is None:
            return wire._encode(wire._hello(req.request_id, req.sequence, req.deadline_ms, "c" * 32))
        return wire._encode(wire._operation(self.ready, req))

    def guard_reply(self, check):
        self.guard = check

    def send(self, raw):
        frame = json.loads(raw)
        if frame["kind"] == "READY":
            self.ready = frame
            return
        if self.guard is not None:
            assert self.guard()
        self.failed_status = frame.get("status", frame["kind"])
        self.slot = self.desk._pending.get(self.request.request_id)
        raise OSError("synthetic disconnected recipient")


@pytest.fixture
def reviews(project, monkeypatch):
    p = project
    local = dict(user_sid="synthetic", logon_sid="test", session=1, created=123)
    gui = SimpleNamespace(**local, role="gui", pid=10, image="gui")
    peer = Pin(SimpleNamespace(**local, role="mcp", pid=11, image="mcp"))
    monkeypatch.setattr(runtime, "local_identity", lambda *_: gui)
    forms, reports = [], []

    def controls(events):
        form = Controls(events, lambda text: text)
        forms.append(form)
        return form

    controls.stopped = Event()
    timers = SimpleNamespace(at=lambda *_: SimpleNamespace(cancel=lambda: None))
    other = p.control.create_space("Independent")
    source = p.store.add(p.space.curated, title="Synthetic source", content="Sensitive evidence body",
                         source=SourceProvenance("user-entered", "fixture"))
    ref = Evidence(p.sid, source.memory_id, source.revision_id)
    state = replace(p.state, items=(replace(p.note, source=ref),))

    def submit(value, key):
        body = value.encode()
        binding = runtime._binding(p.path, p.cid, value.space, peer.identity, gui, 17)
        return wire.Request("SUBMIT", key * 32, 1, binding, runtime._ms() + 120_000, None,
                            sha256(body).hexdigest(), body)

    target = submit(state, "a")
    independent = submit(replace(p.state, space=other.space_id), "b")
    with runtime.DesktopReviews(p.path, None, controls, timers, report=reports.append) as desk:
        assert desk.dispatch(independent, peer).status == "PENDING"
        survivor = desk._pending[independent.request_id]
        assert not forms[0].approval
        forms[0].events.confirmed()
        assert forms[0].approval
        yield SimpleNamespace(**locals())


@pytest.mark.parametrize("phase", ["submit", "poll", "decision"])
def test_failed_reply_retires_just_its_review_without_waiting_for_the_next_tick(reviews, phase):
    r = reviews
    req = r.target
    if phase != "submit":
        assert r.desk.dispatch(req, r.peer).status == "PENDING"
        assert "Sensitive evidence body" in r.forms[-1].document
        if phase == "decision":
            assert not r.forms[-1].approval
            r.forms[-1].events.confirmed()
            assert r.forms[-1].approval
            r.forms[-1].events.approve()
        req = runtime._next(req, "POLL")

    channel = Interrupted(req, r.peer, r.desk)
    with pytest.raises(wire.WireError):
        runtime.receive_review(channel, r.desk)
    assert channel.failed_status == ("APPROVED" if phase == "decision" else "PENDING")
    slot = channel.slot
    assert slot is not None
    # No tick, sleep or process teardown before these checks.
    assert set(r.desk._pending) == {r.independent.request_id}
    assert req.binding not in r.desk._sessions and not r.desk._flow.contains(slot.ticket)
    assert slot.pin.closed and slot.session._closed and slot.answer is None
    assert r.forms[-1].closed and not r.forms[-1].document and not r.forms[-1].approval
    assert not r.survivor.pin.closed and r.forms[0].approval and not r.desk.stopped.is_set()
    assert r.desk.dispatch(runtime._next(r.independent, "POLL"), r.peer).status == "PENDING"
    assert r.desk.dispatch(runtime._next(req, "POLL"), r.peer).status == "UNAVAILABLE"
    assert r.desk.dispatch(r.target, r.peer).status == "UNAVAILABLE"
    assert r.reports == (["UNKNOWN"] if phase == "decision" else [])
    assert r.p.read() is None


def test_failed_denial_with_an_existing_id_cannot_cancel_a_different_binding(reviews):
    r = reviews
    conflicting = replace(r.target, request_id=r.independent.request_id)
    channel = Interrupted(conflicting, r.peer, r.desk)
    with pytest.raises(wire.WireError):
        runtime.receive_review(channel, r.desk)
    assert channel.failed_status == "UNAVAILABLE"
    assert r.desk._pending[r.independent.request_id] is r.survivor
    assert not r.survivor.pin.closed and r.forms[0].approval
    assert r.desk.dispatch(runtime._next(r.independent, "POLL"), r.peer).status == "PENDING"
    assert not r.reports
