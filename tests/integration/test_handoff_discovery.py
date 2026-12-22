# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A host must be able to construct a first proposal without knowing any private identifiers."""

import asyncio
import json

import pytest

from bio_ce.project_state import Item, ProjectState, Task

from .test_project_handoff_server import POST, READ, START, call, desk, snapshot


def test_first_proposal_is_discoverable_and_scoped(desk):
    server = desk.open()
    spaces = call(server, "bio_space_list")["spaces"]
    alpha = next(row for row in spaces if row["name"] == "Alpha App")
    assert alpha["space_id"] == desk.space.space_id
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    for term in ("bio_space_list", "space_id", "tasks", "items", "version", "pending"):
        assert term in tools[POST].description.lower()
    body = {"items": [], "space": alpha["space_id"],
            "tasks": [{"key": "build", "status": "active", "title": "Build Atlas"}], "version": 1}
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"))
    assert call(server, POST, space=alpha["name"], payload=encoded) == {"status": "pending"}
    desk.service.propose.assert_called_once_with(desk.cid, alpha["space_id"], encoded, None)
    desk.control.set_connection_settings(desk.cid, all_projects=False)
    assert alpha["space_id"] not in str(call(server, "bio_space_list"))
    assert "space_id" not in str(call(desk.open("legacy"), "bio_space_list"))


def test_long_automatic_context_offers_an_explicit_full_read(desk):
    server = desk.open()
    name = "Alpha App"
    space = desk.space.space_id
    items = tuple(Item(f"item{n}", "next", "proposal", "codex", "2026-12-01T00:00:00Z",
                       "Inspect the chosen index. " * 15, task="x") for n in range(20))
    body = ProjectState(space, (Task("x", "Build Atlas", "active"),), items)
    value = {**snapshot(space), "payload": json.loads(body.encode())}
    desk.service.read.side_effect = lambda connection, sid: value
    summary = call(server, START, space=name)["project_state"]
    assert summary["truncated"] is True and summary["full_read"] == READ
    assert summary["revision"] == value["revision"] and "Build Atlas" in str(summary)
    assert len(json.dumps(summary, ensure_ascii=False).encode()) <= 2048
    assert call(server, READ, space=name)["state"] == value


@pytest.mark.parametrize("tool", ["bio_memory_history", "bio_memory_move"])
def test_history_and_move_include_only_the_explicit_source_state(desk, tool):
    server = desk.open()
    created = call(server, "bio_memory_create", space="Alpha App", title="Atlas",
                   content="The user prefers notation in Atlas.", category="preference",
                   confidence="high", evidence="user_stated")
    mid = created["memory_id"]
    desk.service.reset_mock()
    args = {"memory_id": mid} if tool == "bio_memory_history" else {"memory_ids": [mid], "to_space": "General"}
    result = call(server, tool, space="Alpha App", **args)
    assert result["project_state"] == snapshot(desk.space.space_id)
    desk.service.read.assert_called_once_with(desk.cid, desk.space.space_id)
