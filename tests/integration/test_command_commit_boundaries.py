# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Synthetic failure boundaries for desktop undo, MCP space creation and control commits."""

import asyncio
from contextlib import closing, nullcontext
import sqlite3
from types import SimpleNamespace

import pytest

from bio_ce import mcp_server
from bio_ce.control_store import ControlStore, MODE_AUTO_MEMORY, control_database_for
from bio_ce.desktop import DesktopMemoryService
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


SPACE = {"name": "Orchard", "description": "Weekly plans for the orchard."}
PRIVATE = "synthetic internal detail"


@pytest.fixture
def desk(tmp_path):
    path = tmp_path / "memories.sqlite3"
    with closing(DesktopMemoryService(path)) as app, ControlStore(control_database_for(path)) as control:
        grant, token = control.create_grant("codex", mode=MODE_AUTO_MEMORY)
        yield SimpleNamespace(path=path, app=app, control=control, cid=grant.connection_id, token=token)


@pytest.mark.parametrize("fault", ["single_history", "second_history", "bulk_audit"])
def test_failed_undo_keeps_positions_and_original_move_history_together(desk, monkeypatch, fault):
    p = desk
    ensure_schema(p.app._store, initialize=True)
    with p.control.held_write():
        p.control.install_flag_cutover()
    source = p.control.space("general").curated
    target = p.control.create_space("Planning").curated
    ids = [p.app.add(title=title, content=title + " notes", source_ref="synthetic").memory_id
           for title in ("Calendar", "Budget")]
    with p.control.held_write(), p.app._store.together():
        assert p.app._store.move(source, target, ids) == len(ids)
        moves = [p.control.record_space_move(memory_id=key, source=source, target=target, connection_id=p.cid)
                 for key in ids]
    plan = p.app.bulk_move_preview(p.control, p.cid, "2000-01-01T00:00:00Z", "2100-01-01T00:00:00Z")
    assert [item["action"] for item in plan.items] == ["undo", "undo"]
    before = [p.control.space_moves_of(key) for key in ids]
    history, audit = p.control.record_space_move, p.control.record
    attempts = []

    def fail_history(**kwargs):
        new_id = history(**kwargs)
        attempts.append(kwargs["undoes"])
        if fault == "single_history" or (fault == "second_history" and len(attempts) == 2):
            raise sqlite3.OperationalError(PRIVATE)
        return new_id

    def fail_audit(**kwargs):
        if fault == "bulk_audit" and kwargs["action"] == "move-undo":
            raise sqlite3.OperationalError(PRIVATE)
        return audit(**kwargs)

    monkeypatch.setattr(p.control, "record_space_move", fail_history)
    monkeypatch.setattr(p.control, "record", fail_audit)
    with pytest.raises(sqlite3.OperationalError, match=PRIVATE):
        if fault == "single_history":
            p.app.undo_space_move(p.control, moves[0])
        else:
            p.app.bulk_move_apply(p.control, plan)
    assert len(attempts) == (1 if fault == "single_history" else 2)
    assert not p.control._connection.in_transaction and not p.app._store._connection.in_transaction
    with SQLiteMemoryStore(p.path, read_only=True) as reader:
        assert [reader.location(key) for key in ids] == [(target.project, target.namespace)] * len(ids)
    assert [p.control.space_moves_of(key) for key in ids] == before
    assert not p.control._connection.execute("SELECT 1 FROM audit_log WHERE action='move-undo'").fetchone()


@pytest.mark.parametrize("fault", ["rotate", "revoke", "description", "audit", "fields", "compact"])
def test_space_creation_authority_rollback_and_post_commit_response(desk, monkeypatch, fault):
    p = desk
    server, close = mcp_server.create_mcp_server(p.path, connection_id=p.cid, token=p.token)
    writer, record = mcp_server._Access.writer, ControlStore.record
    injected = []

    def intervene(access, *args, **kwargs):
        result = writer(access, *args, **kwargs)
        # The normal entry check has already succeeded, but no write lock is held yet.
        if fault == "rotate":
            p.control.reissue_token(p.cid)
        else:
            p.control.revoke(p.cid)
        injected.append(fault)
        return result

    def fail(*args, **kwargs):
        injected.append(fault)
        raise sqlite3.OperationalError(PRIVATE)

    def audit(control, **kwargs):
        if kwargs["action"] == "space-create" and kwargs["outcome"] == "created":
            fail()
        return record(control, **kwargs)

    try:
        if fault in ("rotate", "revoke"):
            monkeypatch.setattr(mcp_server._Access, "writer", intervene)
        elif fault == "description":
            monkeypatch.setattr(ControlStore, "set_space_description", fail)
        elif fault == "audit":
            monkeypatch.setattr(ControlStore, "record", audit)
        elif fault == "fields":
            monkeypatch.setattr(mcp_server, "_space_fields", fail)
        else:
            monkeypatch.setattr(mcp_server, "_compact", fail)
        error = None
        try:
            asyncio.run(server.call_tool("bio_space_create", SPACE.copy()))
        except Exception as exc:
            error = exc
    finally:
        close()

    assert injected == [fault]
    committed = fault in ("fields", "compact")
    spaces = [space for space in p.control.spaces() if space.display_name == SPACE["name"]]
    assert len(spaces) == int(committed)
    created = p.control.spaces_created_by(p.cid, "2000-01-01T00:00:00Z", "2100-01-01T00:00:00Z")
    assert created == tuple(space.space_id for space in spaces)
    assert isinstance(error, mcp_server.ToolError)
    message = str(error).lower()
    assert PRIVATE not in message
    if committed:
        assert spaces[0].description == SPACE["description"]
        assert "may have been saved" in message and "nothing was changed" not in message
        assert any(word in message for word in ("check", "review", "confirm", "verify"))
    elif fault in ("description", "audit"):
        assert "nothing was changed" in message


@pytest.mark.parametrize("held", [False, True])
def test_failed_control_commit_releases_the_writer_and_discards_uncommitted_rows(desk, held):
    control = desk.control
    db = control._connection
    rejected = []

    def deny_commit(operation, argument, *_):
        if operation == sqlite3.SQLITE_TRANSACTION and argument == "COMMIT":
            rejected.append(argument)
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    # Exercise an actual failed COMMIT, not an exception from inside the transaction body.
    db.set_authorizer(deny_commit)
    try:
        with pytest.raises(sqlite3.DatabaseError):
            with control.held_write() if held else nullcontext():
                control.create_space("Interrupted")
    finally:
        db.set_authorizer(None)
    assert rejected == ["COMMIT"]
    assert not db.in_transaction and not control._held
    assert "Interrupted" not in {space.display_name for space in control.spaces()}
    with closing(sqlite3.connect(control.path, timeout=0, isolation_level=None)) as peer:
        peer.execute("BEGIN IMMEDIATE")
        peer.rollback()
    assert control.create_space("Next").display_name == "Next"


@pytest.mark.parametrize("held", [False, True])
def test_failed_memory_commit_releases_the_desktop_writer_without_a_partial_row(desk, held):
    store = desk.app._store
    db = store._connection
    rejected = []

    def deny_commit(operation, argument, *_):
        if operation == sqlite3.SQLITE_TRANSACTION and argument == "COMMIT":
            rejected.append(argument)
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    before = store.change_mark()[0]
    db.set_authorizer(deny_commit)
    try:
        with pytest.raises(sqlite3.DatabaseError):
            with store.together() if held else nullcontext():
                desk.app.add(title="Interrupted", content="A synthetic rejected entry.", source_ref="fixture")
    finally:
        db.set_authorizer(None)
    assert rejected == ["COMMIT"]
    assert not db.in_transaction and store.change_mark()[0] == before
    with closing(sqlite3.connect(desk.path, timeout=0, isolation_level=None)) as peer:
        peer.execute("BEGIN IMMEDIATE")
        peer.rollback()
    row = desk.app.add(title="Next", content="A synthetic confirmed entry.", source_ref="fixture")
    assert store.read(row.scope, row.memory_id).title == "Next"
