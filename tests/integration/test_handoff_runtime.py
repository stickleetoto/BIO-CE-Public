# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Two local Windows processes and a real managed MCP. Synthetic images and user input only."""

import asyncio
import json
import multiprocessing
import os
from pathlib import Path
import secrets
from types import SimpleNamespace
import sys
import time
from threading import Event
from unittest.mock import patch

import pytest

from bio_ce.control_store import ControlStore, MODE_AUTO_MEMORY, control_database_for
from bio_ce.mcp_server import create_mcp_server
from bio_ce.project_state import Item, ProjectState, Task
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows named pipes")


def trusted(identity):
    return any(os.path.samefile(identity.image, file)
               for file in {sys.executable, getattr(sys, "_base_executable", sys.executable)})


class SyntheticForm:
    def __init__(self, events):
        self.events = events
        self.enabled = False
        self.document = ""

    def show(self, document, edits, exclusions):
        assert not self.enabled
        self.document = document

    def read(self):
        return self.document

    def enable_approval(self, value):
        self.enabled = value

    def erase(self):
        self.document, self.enabled = "", False


def gui(database, name, ready, presented, proceed, stop, saved, action):
    from bio_ce import handoff_pipe as pipe
    from bio_ce.handoff_runtime import DesktopReviews, receive_review

    forms = []

    def create(events):
        forms.append(SyntheticForm(events))
        return forms[-1]

    create.stopped = Event()
    timers = SimpleNamespace(at=lambda deadline, callback: SimpleNamespace(cancel=lambda: None))
    delivered = False
    with patch.object(pipe, "_pipe_name", return_value=name):
        with DesktopReviews(Path(database), trusted, create, timers,
                            report=lambda result: saved.set() if result == "SAVED" else None) as desk:
            with pipe.PipeServer(trusted) as listener:
                ready.set()
                end = time.monotonic() + 25
                while not stop.is_set() and time.monotonic() < end:
                    try:
                        with listener.accept(timeout=.3) as channel:
                            receive_review(channel, desk)
                    except pipe.PipeError:
                        continue
                    if not forms or delivered:
                        continue
                    presented.set()
                    if not proceed.is_set():
                        continue
                    delivered = True
                    form = forms[-1]
                    assert not form.enabled
                    if action == "exit":
                        return
                    if action in ("restart", "decline-restart"):
                        assert "The previous state was withdrawn" in form.document
                        assert "Retired synthetic decision" not in form.document
                    if action in ("reject", "decline-restart"):
                        form.events.reject()
                    elif action == "tamper":
                        form.events.confirmed()
                        assert form.enabled
                        form.document += "changed"
                        form.events.approve()
                    elif action == "revoke":
                        form.events.refresh()
                    else:
                        assert "Original synthetic marker" in form.document
                        form.events.confirmed()
                        assert form.enabled
                        if action == "evidence":
                            assert "Agreed data format" in form.document
                            assert "Keep UTF-8 for exports." in form.document
                            assert "AI-written" in form.document and "claude" in form.document
                        form.events.dirty()
                        assert not form.enabled
                        form.events.edit("step", "User edited this reason.")
                        assert not forms[-1].enabled and "User edited this reason." in forms[-1].document
                        forms[-1].events.confirmed()
                        assert forms[-1].enabled
                        forms[-1].events.approve()
                        if action == "interrupt":
                            create.stopped.set()
                assert delivered


def invoke(server, name, **kwargs):
    reply = asyncio.run(server.call_tool(name, kwargs))
    assert json.loads(reply.content[0].text) == reply.structured_content
    return reply.structured_content


@pytest.mark.parametrize("action", ["approve", "evidence", "reject", "revoke", "tamper", "exit", "offline",
                                     "interrupt", "restart", "decline-restart"])
def test_mcp_and_desktop_with_real_pipe_and_synthetic_decision(tmp_path, action):
    from bio_ce import handoff_pipe as pipe
    from bio_ce.handoff_runtime import HandoffClient
    from bio_ce.storage.project_schema import ensure_schema
    from bio_ce.storage.project_session import ProjectReader

    db = tmp_path / "memories.sqlite3"
    with SQLiteMemoryStore(db) as store, ControlStore(control_database_for(db)) as ctl:
        space = ctl.create_space("Atlas")
        sid = space.space_id
        grant, token = ctl.create_grant("codex", mode=MODE_AUTO_MEMORY)
        other, secret = ctl.create_grant("claude")
        cid = grant.connection_id
        ensure_schema(store, initialize=True)
        with ctl.held_write():
            ctl.install_flag_cutover()
        restarted = action in ("restart", "decline-restart")
        base = None
        if restarted:
            from bio_ce.storage.state_ledger import StateLedger
            with store.together():
                ledger = StateLedger(store, sid)
                old = ProjectState(sid, (Task("retired", "Retired synthetic decision", "done"),), ())
                revision = ledger.append(None, old, author="codex", editor="user_app", confirmed_by="user_app")
                base = ledger.withdraw(revision)
        if action == "evidence":
            from bio_ce.core.models import SourceProvenance
            from bio_ce.project_state import Evidence
            source = SourceProvenance("ai-auto-memory", "claude:fixture",
                                      {"evidence": "user_confirmed", "host": "claude"})
            entry = store.add(space.curated, title="Agreed data format", content="Keep UTF-8 for exports.",
                              source=source)
            ref = Evidence(sid, entry.memory_id, entry.revision_id)

    name = "\\\\.\\pipe\\BIO-CE-review-" + secrets.token_hex(16)
    ctx = multiprocessing.get_context("spawn")
    ready, presented, proceed, stop, saved = (ctx.Event() for _ in range(5))
    child = ctx.Process(target=gui, args=(str(db), name, ready, presented, proceed, stop, saved, action))
    note = Item("step", "failed", "observation", "codex", "2026-12-10T08:00:00Z", "Original synthetic marker")
    items = (note,)
    if action == "evidence":
        items += (Item("topic", "decision", "user_confirmed", "codex", note.observed, source=ref),)
    body = ProjectState(sid, (Task("one", "Audit", "blocked"),), items).encode().decode()
    with patch.object(pipe, "_pipe_name", return_value=name):
        if action != "offline":
            child.start()
        try:
            if action != "offline":
                deadline = time.monotonic() + 12
                while not ready.wait(.1):
                    assert child.is_alive() and time.monotonic() < deadline, "synthetic review server did not start"
            with HandoffClient(db, cid, token, trusted) as client:
                server, close = create_mcp_server(db, connection_id=cid, token=token, handoff=client)
                try:
                    if restarted:
                        assert invoke(server, "bio_memory_project_state", space="Atlas") == {
                            "status": "withdrawn", "revision": base}
                    result = invoke(server, "bio_memory_propose_state", space="Atlas", payload=body,
                                    **({"base_revision": base} if restarted else {}))
                    if action == "offline":
                        assert result == {"status": "unavailable"}
                    else:
                        assert result == {"status": "pending"} and presented.wait(6)
                        assert not saved.is_set()
                        with SQLiteMemoryStore(db, read_only=True) as active:
                            assert active._connection.execute("SELECT count(*) FROM state_revision").fetchone()[0] == (
                                2 if restarted else 0)
                        for path in tmp_path.iterdir():
                            if path.is_file():
                                assert b"Original synthetic marker" not in path.read_bytes()
                        if action == "revoke":
                            with ControlStore(control_database_for(db)) as ctl:
                                ctl.revoke(cid)
                        proceed.set()
                        assert client.wait_idle(14)
                        if action in ("approve", "evidence", "restart"):
                            assert saved.wait(5)
                finally:
                    close()
        finally:
            stop.set()
            proceed.set()
            if action != "offline":
                child.join(8)
                if child.is_alive():
                    child.terminate()
                    child.join(4)
                code = child.exitcode
                child.close()
                assert code == 0

    reader = ProjectReader(db, other.connection_id, secret)
    server, close = create_mcp_server(db, connection_id=other.connection_id, token=secret, handoff=reader)
    try:
        response = invoke(server, "bio_memory_start", space="Atlas")
        if action in ("approve", "evidence", "restart"):
            assert response["project_state"]["payload"]["items"][0]["body"] == "User edited this reason."
            assert "Original synthetic marker" not in str(response)
            if action == "evidence":
                assert response["project_state"]["payload"]["items"][1]["source"]["revision_id"] == ref.revision_id
        else:
            assert "project_state" not in response and not saved.is_set()
    finally:
        close()
    with SQLiteMemoryStore(db, read_only=True) as store:
        assert store._connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        expected = (2 if restarted else 0) + int(action in ("approve", "evidence", "restart"))
        assert store._connection.execute("SELECT COUNT(*) FROM state_revision").fetchone()[0] == expected
        assert store.count_current(space.curated) == int(action == "evidence")


def test_canceled_review_releases_its_slot_while_authority_remains_current(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from bio_ce import handoff_runtime as runtime
    from bio_ce.state_drafts import Ticket

    monkeypatch.setattr(runtime, "local_identity", lambda *_: object())
    controls = Mock(stopped=Event())
    pin, session = Mock(), Mock()
    request = SimpleNamespace(binding="binding", deadline_ms=runtime._ms() + 30000)
    with runtime.DesktopReviews(tmp_path, None, controls, None, report=Mock()) as desk:
        ticket = Ticket()
        desk._pending["pending"] = runtime._Slot(request, pin, session, runtime._ms(), ticket)
        desk._sessions[request.binding] = session
        desk._flow.cancel(ticket)
        desk.tick()
        assert not desk._pending and not desk._sessions
        pin.close.assert_called_once_with()
        session.close.assert_called_once_with()


def test_interrupt_during_final_peer_check_blocks_the_approved_frame(monkeypatch):
    from contextlib import nullcontext
    from unittest.mock import Mock
    from bio_ce import handoff_runtime as runtime, handoff_pipe as pipe

    stopped = Event()
    desk = SimpleNamespace(stopped=stopped, dispatch=lambda *_: runtime.Reply("APPROVED"))
    channel = pipe.Channel(123, None, None, time.monotonic() + 5)
    monkeypatch.setattr(channel, "pin", nullcontext)
    monkeypatch.setattr(channel, "_check", stopped.set)
    write = Mock()
    monkeypatch.setattr(pipe, "_write", write)

    def deliver(channel, dispatch):
        assert dispatch(SimpleNamespace(deadline_ms=runtime._ms() + 30000)).status == "APPROVED"
        channel.send(b"decision")

    monkeypatch.setattr(runtime, "serve_once", deliver)
    with pytest.raises(pipe.PipeError):
        runtime.receive_review(channel, desk)
    write.assert_not_called()
