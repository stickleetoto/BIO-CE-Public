# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Synthetic split commits. A separate interpreter reopens both files read-only."""

import asyncio
from contextlib import contextmanager
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from bio_ce import mcp_server
from bio_ce.control_store import ControlStore
from bio_ce.core.models import SourceProvenance
from bio_ce.project_state import Evidence, Item
from bio_ce.state_drafts import Reason, Unavailable
from bio_ce.storage.project_session import ProjectReader
from tests.integration.test_project_session import STAMP, project  # noqa: F401
from tests.integration.test_write_outcome import REVISED, arguments, assert_uncertain, desk  # noqa: F401


_REOPEN = """
import json, sqlite3, sys
src, path, cid, sid, token, action, mid = json.load(sys.stdin)
sys.path.insert(0, src)
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.storage.project_session import ProjectReader
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

with SQLiteMemoryStore(path, read_only=True) as store, ControlStore(
        control_database_for(path), read_only=True) as control:
    db = store._connection
    space = control.space(sid)
    row = store.read(space.curated, mid)
    audit = control._connection.execute(
        "SELECT COUNT(*) FROM audit_log WHERE connection_id=? AND action=? "
        "AND outcome IN ('created','updated')", (cid, action)).fetchone()[0]
    print(json.dumps(dict(
        version=sqlite3.sqlite_version, audit=audit,
        state=ProjectReader(path, cid, token).read(cid, sid),
        heads=[r[0] for r in db.execute("SELECT rev FROM state_head WHERE space=?", (sid,))],
        approvals=db.execute("SELECT COUNT(*) FROM state_revision").fetchone()[0],
        memories=store.count_current(space.curated),
        revisions=db.execute("SELECT COUNT(*) FROM revisions").fetchone()[0],
        content=row.content, evidence=(row.source.metadata or {}).get("evidence"))))
"""


def reopened(p, sid, mid, action):
    src = Path(mcp_server.__file__).resolve().parents[1]
    data = [str(src), str(p.path), p.cid, sid, p.token, action, mid]
    child = subprocess.run([sys.executable, "-I", "-B", "-c", _REOPEN], input=json.dumps(data),
                           capture_output=True, text=True, timeout=30, check=True)
    result = json.loads(child.stdout)
    assert result["version"] == sqlite3.sqlite_version
    return result


@contextmanager
def reject_commit(db, rejected):
    def authorize(op, arg, *_):
        if op == sqlite3.SQLITE_TRANSACTION and arg == "COMMIT":
            rejected.append(arg)
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    db.set_authorizer(authorize)
    try:
        yield
    finally:
        db.set_authorizer(None)
        assert not db.in_transaction


@pytest.mark.parametrize("fault", ["control_commit", "lost_reply"])
def test_approved_state_reopened_after_uncertain_outcome(project, monkeypatch, fault):
    p = project
    source = SourceProvenance("ai-auto-memory", "synthetic", {"host": "codex", "evidence": "user_stated"})
    row = p.store.add(p.space.curated, title="Reference", content="Synthetic basis", source=source)
    ref = Evidence(p.sid, row.memory_id, row.revision_id)
    item = Item("basis", "decision", "user_stated", "codex", STAMP, source=ref)
    body = replace(p.state, items=(item,))
    events, confirmations = [], []
    read = ProjectReader.read

    def lost_reply(reader, cid, sid):
        snapshot = read(reader, cid, sid)
        events.append(snapshot["revision"])
        raise ConnectionError("synthetic lost reply")

    with p.session(body) as session, p.ProjectSession.for_display(
            p.path, p.binding, body, None, peer_live=lambda: True) as display:
        display.evidence_for_review()
        digest = display.review_digest()

        def confirm():
            confirmations.append(True)
            return True

        def commit():
            return session.commit_review(body.encode(), generation=0, evidence_digest=digest,
                                         confirm=confirm)

        with pytest.raises(Unavailable) as error:
            if fault == "control_commit":
                with reject_commit(session._control._connection, events):
                    commit()
            else:
                with monkeypatch.context() as patch:
                    patch.setattr(ProjectReader, "read", lost_reply)
                    commit()
        assert error.value.reason is Reason.UNKNOWN
        with pytest.raises(Unavailable):
            commit()
    assert confirmations == [True]
    saved = reopened(p, p.sid, ref.memory_id, "project-state")
    assert saved["approvals"] == saved["memories"] == saved["revisions"] == 1
    assert saved["evidence"] == "user_stated"
    assert saved["state"]["payload"] == json.loads(body.encode())
    revision = saved["state"]["revision"]
    assert saved["heads"] == [revision]
    assert events == (["COMMIT"] if fault == "control_commit" else [revision])
    assert saved["audit"] == int(fault == "lost_reply")


def test_mcp_update_survives_actual_control_commit_denial_once(desk, monkeypatch):
    original = ControlStore.held_write
    rejected = []

    @contextmanager
    def denied(control):
        with reject_commit(control._connection, rejected), original(control):
            yield

    server, close = mcp_server.create_mcp_server(desk.path, connection_id=desk.cid, token=desk.token)
    try:
        monkeypatch.setattr(ControlStore, "held_write", denied)
        with pytest.raises(mcp_server.ToolError) as error:
            asyncio.run(server.call_tool("bio_memory_update", arguments(desk, "update")))
    finally:
        close()
    assert_uncertain(str(error.value).lower())
    assert rejected == ["COMMIT"]
    saved = reopened(desk, "general", desk.seed.memory_id, "update")
    assert saved["content"] == REVISED and saved["revisions"] == 2 and saved["memories"] == 1
    assert saved["audit"] == saved["approvals"] == 0
    assert saved["state"] is None and saved["heads"] == []
