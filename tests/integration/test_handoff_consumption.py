# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Real desktop decisions and MCP consumption over a synthetic in-process transport."""

from contextlib import nullcontext
from dataclasses import replace
from hashlib import sha256
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from bio_ce import handoff_runtime as rt
from bio_ce.storage.state_ledger import StateLedger
from tests.integration.test_handoff_runtime import SyntheticForm
from tests.integration.test_project_session import project  # noqa: F401


EDIT = "The reviewer recorded a different failure."
OTHER = "A later, separately edited failure."


def _request(binding, proposal, base=None):
    payload = proposal.encode()
    return rt.Request("SUBMIT", uuid4().hex, 1, binding, rt._ms() + 60000, base,
                      sha256(payload).hexdigest(), payload)


def _edited(p, text):
    return replace(p.state, items=(replace(p.note, body=text),))


def _observed_client(p):
    client = rt.HandoffClient(p.path, p.cid, p.token, None)
    client._consume = Mock(wraps=client._consume)
    return client


def _pin(role, pid):
    identity = SimpleNamespace(role=role, pid=pid, created=pid, image=role, session=1,
                               user_sid="synthetic-user", logon_sid="synthetic-login")
    pin = SimpleNamespace(identity=identity, check=lambda: None, close=lambda: None)
    pin.clone = lambda: nullcontext(pin)
    return pin


@pytest.mark.parametrize("action", ["approve", "reject", "close", "cancel_approved"])
def test_only_the_current_edited_page_can_reach_consumption(project, monkeypatch, action):
    p = project
    gui, mcp = _pin("gui", 21), _pin("mcp", 22)
    monkeypatch.setattr(rt, "local_identity", lambda *_: gui.identity)
    binding = rt._binding(p.path, p.cid, p.sid, mcp.identity, gui.identity, 7)
    request = _request(binding, p.state)
    reports, forms, messages = [], [], []

    def controls(events):
        forms.append(SyntheticForm(events))
        return forms[-1]

    controls.stopped = Event()
    timers = SimpleNamespace(at=lambda *args: SimpleNamespace(cancel=lambda: None))
    with rt.DesktopReviews(p.path, None, controls, timers, report=reports.append) as desk, _observed_client(p) as client:
        with p.session(origin=binding) as session:
            assert desk.dispatch(request, mcp).status == "PENDING"
            stale, = forms
            stale.events.dirty()
            stale.events.edit(p.note.key, EDIT)
            assert len(forms) == 2 and EDIT in forms[-1].document
            stale.events.approve()
            assert not client._decisions and p.read() is None
            current = forms[-1]
            waits = iter((False, False, True))

            def exchange(req, pin):
                assert pin is gui and req.payload is None
                answer = desk.dispatch(req, mcp)
                messages.append((req.kind, req.result, answer.status))
                if len(messages) == 1:
                    assert answer.status == "PENDING"
                    if action == "reject":
                        current.events.reject()
                    elif action == "close":
                        current.events.close()
                    else:
                        current.events.confirmed()
                        current.events.approve()
                        assert desk._pending[request.request_id].answer.status == "APPROVED"
                    assert p.read() is None
                return answer

            client._exchange = exchange
            stop = SimpleNamespace(wait=lambda _: next(waits) or (action == "cancel_approved" and bool(messages)))
            client._review(request, session, gui, stop)
            assert not desk._pending and not desk._sessions
        if action == "approve":
            assert messages[1:] == [("POLL", None, "APPROVED"), ("RESULT", "SAVED", "ACK")]
            assert reports == ["SAVED"]
            client._consume.assert_called_once()
            poll, decision, peer = client._consume.call_args.args
            assert peer is gui and poll.request_id == request.request_id and poll.sequence == 3
            assert decision.generation > 0 and decision.payload == _edited(p, EDIT).encode()
            assert client._decisions == {decision.decision_id: request.deadline_ms}
            assert client._consume(poll, decision, gui) is False
            head = StateLedger(p.store, p.sid).head()
            assert head.state == _edited(p, EDIT) and head.editor == head.confirmed_by == "user_app"
        else:
            assert messages[1:] == ([("CANCEL", None, "ACK")] if action == "cancel_approved"
                                    else [("POLL", None, "UNAVAILABLE")])
            client._consume.assert_not_called()
            assert not reports and not client._decisions and p.read() is None
            assert p.store._connection.execute("SELECT COUNT(*) FROM state_revision").fetchone()[0] == 0


def _poll(p, client, request, decision, *, check=lambda: None):
    """Inject a decision at the authenticated exchange boundary, never replace the commit or confirm callback."""
    messages = []
    pin = SimpleNamespace(check=check)

    def exchange(req, peer):
        assert peer is pin and req.payload is None
        messages.append((req.kind, req.result))
        return decision if req.kind == "POLL" else rt.Reply("ACK")

    client._exchange = exchange
    waits = iter((False, True))
    with p.session(p.state, request.base_revision) as writer:
        client._review(request, writer, pin, SimpleNamespace(wait=lambda _: next(waits)))
    return messages


@pytest.mark.parametrize("fault", ["wrong_user", "missing_id", "expired", "closed", "refused",
                                   "unversioned_edit", "changed_task", "other_evidence"])
def test_a_late_or_unbound_decision_does_not_store_even_when_the_session_is_live(project, monkeypatch, fault):
    p = project
    request = _request(p.binding, p.state)
    answer = rt.Reply("APPROVED", _edited(p, EDIT).encode(), 1, p.binding.principal, uuid4().hex)
    with _observed_client(p) as client:
        if fault == "wrong_user":
            answer = replace(answer, approver="f" * 32)
        elif fault == "missing_id":
            answer = replace(answer, decision_id=None)
        elif fault == "refused":
            answer = rt.Reply("REFUSED")
        elif fault == "unversioned_edit":
            answer = replace(answer, generation=0)
        elif fault == "changed_task":
            changed = replace(p.state, tasks=(replace(p.state.tasks[0], title="Another task"),))
            answer = replace(answer, payload=changed.encode())
        elif fault == "other_evidence":
            answer = replace(answer, evidence_digest="a" * 64)

        def last_peer_check():
            if fault == "expired":
                monkeypatch.setattr(rt, "_ms", lambda: request.deadline_ms)
            elif fault == "closed":
                client.close()

        messages = _poll(p, client, request, answer, check=last_peer_check)
        assert messages == ([("POLL", None)] if fault == "refused"
                            else [("POLL", None), ("RESULT", "UNAVAILABLE")])
        assert client._consume.call_count == int(fault in {"wrong_user", "missing_id", "expired", "closed"})
        assert not client._decisions and p.read() is None
        assert p.store._connection.execute("SELECT COUNT(*) FROM state_revision").fetchone()[0] == 0


def test_a_consumed_id_cannot_authorize_another_valid_edit_on_a_fresh_base(project):
    p = project
    answer = rt.Reply("APPROVED", _edited(p, EDIT).encode(), 1, p.binding.principal, uuid4().hex)
    saved = [("POLL", None), ("RESULT", "SAVED")]
    with _observed_client(p) as client:
        assert _poll(p, client, _request(p.binding, p.state), answer) == saved
        ledger = StateLedger(p.store, p.sid)
        first = ledger.head()
        assert first.state == _edited(p, EDIT)
        different = replace(answer, payload=_edited(p, OTHER).encode())
        retry = _request(p.binding, p.state, first.revision)
        assert _poll(p, client, retry, different) == [("POLL", None), ("RESULT", "UNAVAILABLE")]
        assert client._consume.call_count == 2 and ledger.head() == first
        assert ledger._chain() == [first.revision]
        fresh = replace(different, decision_id=uuid4().hex)
        assert _poll(p, client, _request(p.binding, p.state, first.revision), fresh) == saved
        assert client._consume.call_count == 3 and ledger.head().state == _edited(p, OTHER)
        assert ledger._chain() == [ledger.head().revision, first.revision]
