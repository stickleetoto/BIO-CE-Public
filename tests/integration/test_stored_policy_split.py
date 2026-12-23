# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Owner management, admission and AI disclosure have different policy boundaries."""

import asyncio
from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from bio_ce import mcp_server, memory_policy, project_state
from bio_ce.core.models import SourceProvenance
from bio_ce.handoff_payload import decode_state
from bio_ce.native_state import Selection, run_state_review
from bio_ce.project_handoff import valid_proposal
from bio_ce.project_state import Evidence, InvalidState, Item
from bio_ce.state_drafts import Unavailable
from bio_ce.storage.project_session import ProjectReader
from bio_ce.storage.state_ledger import StateLedger, StateUnavailable
from tests.integration.test_native_state import Screen
from tests.integration.test_project_session import STAMP, project  # noqa: F401


MARKER = "SyntheticArchivedPhrase"
APPROVAL = dict(author="codex", editor="user_app", confirmed_by="user_app")
USER = SourceProvenance("user-entered", "synthetic")


def stricter(monkeypatch, detector):
    """Record calls without retaining any state text. Preserve all existing rejections."""
    calls = []

    def observed(name, original):
        def check(*values):
            hit = any(MARKER in (value or "") for value in values)
            calls.append((name, hit))
            if hit and name == detector:
                return ("synthetic",) if name == "detect_secrets" else True
            return original(*values)
        return check

    for name in ("detect_secrets", "detect_injection"):
        check = observed(name, getattr(memory_policy, name))
        monkeypatch.setattr(memory_policy, name, check)
        if hasattr(project_state, name):
            monkeypatch.setattr(project_state, name, check)
    return calls


def original(p, *, with_ref=False):
    items = [replace(p.note, body=MARKER)]
    if with_ref:
        row = p.store.add(p.space.curated, title="Reference", content="Synthetic basis", source=USER)
        ref = Evidence(p.sid, row.memory_id, row.revision_id)
        items.append(Item("decision", "decision", "user_confirmed", "codex", STAMP, source=ref))
    return replace(p.state, items=tuple(items))


def append(p, value, base=None):
    with p.store.together():
        return StateLedger(p.store, p.sid).append(base, value, **APPROVAL)


def owner_review(p, screen, trusted=lambda: True):
    owner = SimpleNamespace(InvokeRequired=False, IsDisposed=False, IsHandleCreated=True)
    return run_state_review(owner, p.store, p.control, enabled=True, trusted=trusted, factory=lambda _: screen)


def lookup(p, cid, token):
    reader = ProjectReader(p.path, cid, token)
    server, close = mcp_server.create_mcp_server(p.path, connection_id=cid, token=token, handoff=reader)
    try:
        result = asyncio.run(server.call_tool("bio_memory_project_state", {"space": "Atlas"}))
        assert json.loads(result.content[0].text) == result.structured_content
        return result.structured_content
    finally:
        close()


@pytest.mark.parametrize("detector", ["detect_secrets", "detect_injection"])
def test_local_history_and_withdrawal_do_not_call_content_detectors(project, monkeypatch, detector):
    p = project
    body = original(p, with_ref=True)
    previous = append(p, body)
    rev = append(p, replace(body, tasks=()), previous)
    calls = stricter(monkeypatch, detector)
    screen = Screen(p.sid)
    assert owner_review(p, screen) == "CLOSED"
    assert [e.revision for e in screen.entries] == [rev, previous]
    assert all(e.document and e.action != "unavailable" for e in screen.entries)
    view_calls = tuple(calls)
    calls.clear()
    screen = Screen(p.sid, Selection("withdraw", rev))
    assert owner_review(p, screen) == "WITHDRAWN"
    assert len(screen.confirmations) == 1 and rev in screen.confirmations[0][1]
    assert not view_calls and not calls
    assert p.store._connection.execute(
        "SELECT action,parent FROM state_revision JOIN state_head USING(rev) WHERE state_head.space=?",
        (p.sid,)).fetchone()[:] == ("withdraw", rev)


def test_new_approval_screens_the_replacement_without_rescreening_old_text(project, monkeypatch):
    p = project
    rev = append(p, original(p))
    wire = p.state.encode()
    calls = stricter(monkeypatch, "detect_injection")
    fresh = append(p, p.state, rev)
    assert calls and not any(hit for _, hit in calls)
    assert StateLedger(p.store, p.sid).head().revision == fresh
    assert ProjectReader(p.path, p.cid, p.token).read(p.cid, p.sid)["payload"] == json.loads(wire)
    assert decode_state(wire).encode() == wire


@pytest.mark.parametrize("detector", ["detect_secrets", "detect_injection"])
def test_old_approval_cannot_reenter_as_a_proposal_or_pass_a_late_policy_change(project, monkeypatch, detector):
    p = project
    value = original(p)
    payload = value.encode()
    assert valid_proposal(payload.decode(), p.sid, None)
    with p.session(value) as writer:
        def confirm():
            stricter(monkeypatch, detector)
            return True

        with pytest.raises(Unavailable):
            writer.commit_review(payload, generation=0, confirm=confirm)
    assert StateLedger(p.store, p.sid).head() is None
    assert not valid_proposal(payload.decode(), p.sid, None)
    with pytest.raises(InvalidState):
        decode_state(payload)


@pytest.mark.parametrize("detector", ["detect_secrets", "detect_injection"])
def test_another_host_and_mcp_never_receive_the_old_filtered_body(project, monkeypatch, detector):
    p = project
    rev = append(p, original(p))
    assert p.read()["revision"] == rev
    assert lookup(p, p.other.connection_id, p.secret)["status"] == "ready"
    calls = stricter(monkeypatch, detector)
    assert p.read() is None and (detector, True) in calls
    calls.clear()
    assert lookup(p, p.other.connection_id, p.secret) == {"status": "unavailable"}
    assert (detector, True) in calls
    assert lookup(p, p.cid, p.token) == {"status": "filtered", "revision": rev}


@pytest.mark.parametrize("event", ["revoke", "deny", "move", "revise", "flag", "archive"])
def test_ineligible_target_reveals_neither_body_nor_filtered_revision(project, monkeypatch, event):
    p = project
    value = original(p, with_ref=True)
    ref, = value.sources
    rev = append(p, value)
    reader = ProjectReader(p.path, p.cid, p.token)
    stricter(monkeypatch, "detect_secrets")
    assert reader.filtered_revision(p.cid, p.sid) == rev
    if event == "revoke":
        p.control.revoke(p.cid)
    elif event == "deny":
        p.control.set_connection_settings(p.cid, all_projects=False)
    elif event == "move":
        other = p.control.create_space("Separate")
        assert p.store.move(p.space.curated, other.curated, [ref.memory_id]) == 1
    elif event == "revise":
        p.store.revise(p.space.curated, ref.memory_id, expected_revision_id=ref.revision_id,
                       title="Changed", content="Revised basis", source=USER)
    elif event == "flag":
        p.control.flag_wrong(ref.memory_id, ref.revision_id, project=p.space.project,
                             namespace=p.space.curated.namespace)
    else:
        p.control.archive_space(p.sid)
    assert reader.read(p.cid, p.sid) is None
    assert reader.filtered_revision(p.cid, p.sid) is None
    if event in ("move", "revise", "flag"):
        assert lookup(p, p.cid, p.token) == {"status": "unavailable"}
        assert p.read() is None


@pytest.mark.parametrize("failure", ["wrong_revision", "lost_trust", "wrong_space", "malformed"])
def test_owner_withdrawal_still_requires_an_intact_target_and_live_authority(project, monkeypatch, failure):
    p = project
    rev = append(p, original(p))
    stricter(monkeypatch, "detect_injection")
    chosen = "s" + "d" * 32 + "-0-0" if failure == "wrong_revision" else rev
    screen = Screen(p.sid, Selection("withdraw", chosen))
    trusted = [True]
    if failure == "wrong_space":
        screen.space = p.control.create_space("Separate").space_id
    elif failure == "lost_trust":
        screen.during = lambda: trusted.clear()
    elif failure == "malformed":
        with p.store.together():
            p.store._connection.execute("UPDATE state_part SET fragment=x'7b7d' WHERE section='tasks'")
        with pytest.raises(StateUnavailable), p.store.together():
            StateLedger(p.store, p.sid).withdraw(rev)
    assert owner_review(p, screen, trusted=lambda: bool(trusted)) == "UNAVAILABLE"
    assert p.store._connection.execute("SELECT rev FROM state_head WHERE space=?", (p.sid,)).fetchone()[0] == rev
    assert p.store._connection.execute("SELECT COUNT(*) FROM state_revision").fetchone()[0] == 1


@pytest.mark.parametrize("hidden", ["\u200b", "\u202e", "\x00", "\r"])
def test_invisible_characters_are_not_admitted_or_sent_to_another_ai(project, hidden):
    p = project
    body = json.loads(p.state.encode())
    body["items"][0]["body"] = "Synthetic" + hidden + "text"
    wire = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    assert not valid_proposal(wire, p.sid, None)
    with pytest.raises(InvalidState):
        decode_state(wire.encode())
    rev = append(p, p.state)
    fragment = json.dumps(body["items"][0], sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    with p.store.together():
        p.store._connection.execute("UPDATE state_part SET fragment=? WHERE section='items'", (fragment,))
    assert p.read() is None
    assert lookup(p, p.other.connection_id, p.secret) == {"status": "unavailable"}
    screen = Screen(p.sid)
    owner_review(p, screen)
    assert all("Synthetic" + hidden + "text" not in (entry.document or "") for entry in screen.entries)
    assert p.store._connection.execute("SELECT rev FROM state_head WHERE space=?", (p.sid,)).fetchone()[0] == rev
