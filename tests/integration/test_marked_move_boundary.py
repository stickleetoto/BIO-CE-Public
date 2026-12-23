# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Synthetic stores and real MCP handlers. Interleave one peer commit at a deterministic boundary."""

from contextlib import contextmanager
import asyncio
import sqlite3
from types import SimpleNamespace

import pytest

from bio_ce.control_store import ControlStore, MODE_AUTO_MEMORY, MODE_PAUSED, control_database_for
from bio_ce.core.models import MemoryNotFoundError, SourceProvenance
from bio_ce.flags import in_force
from bio_ce.mcp_server import ToolError, create_mcp_server
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


@pytest.fixture
def pair(tmp_path):
    database = tmp_path / "memories.sqlite3"
    with ControlStore(control_database_for(database)) as peer, SQLiteMemoryStore(database) as reader:
        source = peer.create_space("Quartz")
        target = peer.create_space("Cedar")
        grant, token = peer.create_grant("codex", mode=MODE_AUTO_MEMORY)
        cid = grant.connection_id
        rows = [reader.add(source.curated, title=title, content=text, source=SourceProvenance("user-entered", "test"))
                for title, text in (("Quartz editing", "Use the synthetic quartz editor."),
                                    ("Build schedule", "Run the synthetic build on Fridays."))]
        server, close = create_mcp_server(database, connection_id=cid, token=token)

        def move(*items):
            arguments = {"memory_ids": [r.memory_id for r in items],
                         "space": source.display_name, "to_space": target.display_name}
            try:
                result = asyncio.run(server.call_tool("bio_memory_move", arguments))
            except ToolError:
                return None
            return result.structured_content

        def mark():
            peer.flag_wrong(rows[0].memory_id, rows[0].revision_id,
                            project=source.curated.project, namespace=source.curated.namespace)

        try:
            yield SimpleNamespace(peer=peer, reader=reader, source=source, target=target, cid=cid,
                                  rows=rows, move=move, mark=mark)
        finally:
            close()


def before_control_lock(monkeypatch, pair, change):
    # The peer has its own handle. Commit before the server acquires BEGIN IMMEDIATE,
    # never by changing what an authorization or flag check returns.
    original = ControlStore.held_write
    committed = []

    @contextmanager
    def intervening(control):
        if control is not pair.peer and not committed:
            change()
            committed.append(True)
        with original(control):
            yield

    monkeypatch.setattr(ControlStore, "held_write", intervening)
    return committed


def location(pair, row):
    found = []
    for name, space in (("source", pair.source), ("target", pair.target)):
        try:
            current = pair.reader.read(space.curated, row.memory_id)
        except MemoryNotFoundError:
            continue
        assert current.revision_id == row.revision_id and current.content == row.content
        found.append(name)
    return found, len(pair.peer.space_moves_of(row.memory_id))


def test_peer_wrong_mark_cannot_be_detached_by_a_move(monkeypatch, pair):
    row = pair.rows[0]
    committed = before_control_lock(monkeypatch, pair, pair.mark)
    answer = pair.move(row)
    assert committed
    assert pair.peer.open_flags()[0]["memory_id"] == row.memory_id
    # Merely checking that the control row survived would miss a move that
    # silently restored recall by leaving the flag in the old scope.
    assert (location(pair, row), row.memory_id in in_force(pair.peer, pair.reader)) == ((["source"], 0), True)
    assert answer is None or not answer.get("moved")


@pytest.mark.parametrize("event", ["pause", "revoke", "replace_token", "deny_projects", "archive_from", "archive_to"])
def test_move_rechecks_current_connection_and_both_spaces_under_lock(monkeypatch, pair, event):
    changes = {
        "pause": lambda: pair.peer.set_mode(pair.cid, MODE_PAUSED),
        "revoke": lambda: pair.peer.revoke(pair.cid),
        "replace_token": lambda: pair.peer.reissue_token(pair.cid),
        "deny_projects": lambda: pair.peer.set_connection_settings(pair.cid, all_projects=False),
        "archive_from": lambda: pair.peer.archive_space(pair.source.space_id),
        "archive_to": lambda: pair.peer.archive_space(pair.target.space_id),
    }
    committed = before_control_lock(monkeypatch, pair, changes[event])
    answer = pair.move(*pair.rows)
    assert committed
    assert [location(pair, row) for row in pair.rows] == [(["source"], 0), (["source"], 0)]
    assert answer is None or not answer.get("moved")


def test_flag_query_failure_cannot_be_treated_as_no_marks(monkeypatch, pair):
    pair.mark()
    checked = []

    def unavailable(control):
        checked.append(True)
        raise sqlite3.OperationalError("synthetic flag read failure")

    with monkeypatch.context() as patch:
        patch.setattr(ControlStore, "open_flags", unavailable)
        answer = pair.move(*pair.rows)
    assert checked
    assert [location(pair, row) for row in pair.rows] == [(["source"], 0), (["source"], 0)]
    assert pair.rows[0].memory_id in in_force(pair.peer, pair.reader)
    assert answer is None or not answer.get("moved")


@pytest.mark.parametrize("failure", ["move", "history"])
def test_second_storage_error_rolls_back_locations_and_both_histories(monkeypatch, pair, failure):
    original_move = SQLiteMemoryStore.move
    original_history = ControlStore.record_space_move
    completed = []
    injected = []

    def move(store, source, target, memory_ids):
        if failure == "move" and pair.rows[1].memory_id in memory_ids:
            injected.append("move")
            raise sqlite3.OperationalError("synthetic second move failure")
        return original_move(store, source, target, memory_ids)

    def history(control, **fields):
        if failure == "history" and fields["memory_id"] == pair.rows[1].memory_id:
            injected.append("history")
            raise sqlite3.OperationalError("synthetic second history failure")
        move_id = original_history(control, **fields)
        completed.append(fields["memory_id"])
        return move_id

    monkeypatch.setattr(SQLiteMemoryStore, "move", move)
    monkeypatch.setattr(ControlStore, "record_space_move", history)
    answer = pair.move(*pair.rows)
    assert completed == [pair.rows[0].memory_id] and injected == [failure]
    assert [location(pair, row) for row in pair.rows] == [(["source"], 0), (["source"], 0)]
    assert answer is None or not answer.get("moved")


def test_known_wrong_item_is_skipped_and_unmarked_move_keeps_history(pair):
    pair.mark()
    marked, allowed = pair.rows
    answer = pair.move(marked, allowed)
    assert [row["memory_id"] for row in answer["moved"]] == [allowed.memory_id]
    assert [row["code"] for row in answer["refused"]] == ["marked_wrong"]
    assert location(pair, marked) == (["source"], 0)
    assert location(pair, allowed) == (["target"], 1)
    assert pair.peer.space_moves_of(allowed.memory_id)[0]["move_id"] == answer["moved"][0]["move_id"]
    assert marked.memory_id in in_force(pair.peer, pair.reader)
