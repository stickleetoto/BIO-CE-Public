# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Managed MCP write outcomes with synthetic faults on either side of the memory commit."""

import asyncio
from contextlib import contextmanager
import sqlite3
from types import SimpleNamespace

import pytest

from bio_ce import mcp_server
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import SourceProvenance
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


ORIGINAL = "The user prefers weekly release notes on Monday."
REVISED = "The user prefers weekly release notes on Tuesday."
PRIVATE = "synthetic private diagnostic"


@pytest.fixture
def desk(tmp_path):
    path = tmp_path / "memories.sqlite3"
    with SQLiteMemoryStore(path) as store, ControlStore(control_database_for(path)) as control:
        ensure_schema(store, initialize=True)
        with control.held_write():
            control.install_flag_cutover()
        grant, token = control.create_grant("codex", mode=MODE_AUTO_MEMORY)
        seed = store.add(control.space("general").curated, title="Release notes", content=ORIGINAL,
                         source=SourceProvenance("user-entered", "synthetic"))
        yield SimpleNamespace(path=path, control=control, cid=grant.connection_id, token=token, seed=seed)


def arguments(desk, action):
    values = {"space": "General"}
    if action != "create":
        values.update(memory_id=desk.seed.memory_id, expected_revision_id=desk.seed.revision_id)
    if action != "retract":
        values.update(title="Release notes", content=REVISED, confidence="high", evidence="user_stated")
        if action == "create":
            values["category"] = "preference"
        else:
            values["change_type"] = "correction"
    return values


def call_with_fault(desk, monkeypatch, action, fault):
    server, close = mcp_server.create_mcp_server(
        desk.path, connection_id=desk.cid, replacements=fault == "notice",
        token=desk.token,
    )
    held_write, record = ControlStore.held_write, ControlStore.record
    failures = []

    def fail(*args, **kwargs):
        failures.append(fault)
        raise sqlite3.OperationalError(PRIVATE)

    @contextmanager
    def interrupted(control):
        if fault == "before_lock":
            fail()
        with held_write(control):
            yield
            # Memory changes already committed, control transaction still pending.
            if fault == "control_commit":
                fail()

    def audit(control, **kwargs):
        if kwargs["action"] == action and kwargs["outcome"] in ("created", "updated", "retracted"):
            fail()
        return record(control, **kwargs)

    try:
        if fault == "audit":
            monkeypatch.setattr(ControlStore, "record", audit)
        elif fault in ("before_lock", "control_commit"):
            monkeypatch.setattr(ControlStore, "held_write", interrupted)
        elif fault == "notice":
            monkeypatch.setattr(mcp_server.ManagedRecall, "notice", fail)
        elif fault == "fields":
            monkeypatch.setattr(mcp_server, "_space_fields", fail)
        else:
            assert fault == "compact"
            monkeypatch.setattr(mcp_server, "_compact", fail)
        with pytest.raises(Exception) as error:
            asyncio.run(server.call_tool("bio_memory_" + action, arguments(desk, action)))
        assert failures == [fault]
        return error.value
    finally:
        close()


def assert_persisted(desk, action, *, changed, audited):
    # Independent reader checks the durable head, including retractions hidden by normal reads.
    with SQLiteMemoryStore(desk.path, read_only=True) as reader:
        rows = reader._connection.execute(
            """SELECT m.memory_id, r.revision_id, r.kind, r.content, r.previous_revision_id
               FROM memories m JOIN revisions r ON r.revision_id=m.current_revision_id
               AND r.memory_id=m.memory_id""").fetchall()
        assert reader._connection.execute("SELECT COUNT(*) FROM revisions").fetchone()[0] == 1 + int(changed)
        heads = {row[0]: tuple(row[1:]) for row in rows}
        seed = heads.pop(desk.seed.memory_id)
        if not changed or action == "create":
            assert seed == (desk.seed.revision_id, "assertion", ORIGINAL, None)
        else:
            assert seed[0] != desk.seed.revision_id
            assert seed[1:] == ("revision" if action == "update" else "retraction",
                                REVISED if action == "update" else None, desk.seed.revision_id)
        if changed and action == "create":
            assert len(heads) == 1 and next(iter(heads.values()))[1:] == ("assertion", REVISED, None)
        else:
            assert not heads
    count = desk.control._connection.execute(
        "SELECT COUNT(*) FROM audit_log WHERE connection_id=? AND action=? "
        "AND outcome IN ('created','updated','retracted')", (desk.cid, action)).fetchone()[0]
    assert count == int(audited)


@pytest.mark.parametrize("action", ["create", "update", "retract"])
@pytest.mark.parametrize("fault", ["before_lock", "audit", "control_commit", "fields", "compact"])
def test_write_error_matches_the_actual_commit_boundary(desk, monkeypatch, action, fault):
    error = call_with_fault(desk, monkeypatch, action, fault)
    # Require the same pre-commit audit guarantee for all three operations.
    changed = fault not in ("before_lock", "audit")
    assert_persisted(desk, action, changed=changed, audited=fault in ("fields", "compact"))
    assert isinstance(error, mcp_server.ToolError)
    message = str(error).lower()
    assert PRIVATE not in message
    if changed:
        assert_uncertain(message)
    else:
        assert "nothing was changed" in message and "may have been saved" not in message


def assert_uncertain(message):
    assert "may have been saved" in message and "nothing was changed" not in message
    assert any(word in message for word in ("check", "verify", "review", "confirm"))
    assert "memory changed during the request; retry" not in message and PRIVATE not in message


def test_failed_similar_notice_does_not_invite_a_retry_after_create(desk, monkeypatch):
    error = call_with_fault(desk, monkeypatch, "create", "notice")
    assert_persisted(desk, "create", changed=True, audited=True)
    assert isinstance(error, mcp_server.ToolError)
    assert_uncertain(str(error).lower())
