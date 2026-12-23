# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Managed MCP moves and reads over synthetic grants, real FTS and approved replacement events."""

import sqlite3

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from bio_ce.control_store import ControlStore, MODE_AUTO_MEMORY
from .test_managed_recall import READ, USER, call, desk  # noqa: F401


def _mark(desk):
    desk.control.flag_wrong(desk.d.memory_id, desk.d.revision_id,
                            project=desk.scope.project, namespace=desk.scope.namespace)


def _copy_to_source(desk, existing):
    original = desk.store.read(desk.scope, existing.memory_id)
    return desk.store.add(desk.empty.curated, title=original.title, content=original.content, source=USER)


def _move(server, desk, row):
    return call(server, "bio_memory_move", space=desk.empty.display_name,
                to_space=desk.project.display_name, memory_ids=[row.memory_id])


def _successful_move(desk, row, answer):
    # Compare the entire answer apart from the caller's ID and the new history ID.
    assert answer["status"] == "done" and answer["already_in_target"] == []
    assert answer["refused"] == [] and answer["not_found"] == []
    event, = desk.control.space_moves_of(row.memory_id)
    assert answer["moved"] == [{"memory_id": row.memory_id, "move_id": event["move_id"]}]
    assert desk.store.read(desk.scope, row.memory_id).revision_id == row.revision_id
    return {**answer, "moved": [{"memory_id": "<submitted>", "move_id": "<recorded>"}]}


@pytest.mark.parametrize("kind", ["replaced", "marked"])
def test_hidden_target_twin_is_indistinguishable_from_no_twin(desk, kind):
    desk.control.set_mode(desk.cid, MODE_AUTO_MEMORY)
    hidden = desk.a if kind == "replaced" else desk.d
    if kind == "marked":
        _mark(desk)
    twin = _copy_to_source(desk, hidden)
    unique = desk.store.add(desk.empty.curated, title="Schedule", content="Pack samples on Wednesdays.", source=USER)
    server = desk.open(replacements=True)
    baseline = _successful_move(desk, unique, _move(server, desk, unique))
    flags = desk.control.open_flags()
    answer = _move(server, desk, twin)
    assert hidden.memory_id not in str(answer) and desk.c.memory_id not in str(answer)
    assert _successful_move(desk, twin, answer) == baseline
    assert desk.control.open_flags() == flags
    assert desk.store.read(desk.scope, hidden.memory_id).revision_id == hidden.revision_id
    assert desk.control.space_moves_of(hidden.memory_id) == ()


def test_current_readable_target_still_reports_its_duplicate_and_does_not_move(desk):
    desk.control.set_mode(desk.cid, MODE_AUTO_MEMORY)
    twin = _copy_to_source(desk, desk.d)
    answer = _move(desk.open(replacements=True), desk, twin)
    assert answer["moved"] == []
    assert answer["already_in_target"] == [{"memory_id": twin.memory_id, "existing_id": desk.d.memory_id}]
    assert desk.store.read(desk.empty.curated, twin.memory_id).revision_id == twin.revision_id
    assert desk.control.space_moves_of(twin.memory_id) == ()


def test_failed_second_flag_read_never_returns_marked_text_as_clean(desk, monkeypatch):
    _mark(desk)
    server = desk.open(replacements=True)
    original = ControlStore.open_flags
    first = []

    def once(control):
        if first:
            raise sqlite3.OperationalError("synthetic flag lookup failure")
        first.extend(original(control))
        return tuple(first)

    monkeypatch.setattr(ControlStore, "open_flags", once)
    try:
        answer = call(server, READ, memory_id=desk.d.memory_id, space=desk.project.display_name)
    except ToolError as error:
        assert "Unrelated" not in str(error) and "Independent record" not in str(error)
    else:
        # Reusing the validated request snapshot needs only one read.
        assert answer["flags"] == ["wrong"]
        assert answer["content"] == "Unrelated"
    assert [flag["memory_id"] for flag in first] == [desk.d.memory_id]


def test_naming_the_head_revision_cannot_drop_its_wrong_marker(desk):
    _mark(desk)
    answer = call(desk.open(replacements=True), READ, memory_id=desk.d.memory_id,
                  revision_id=desk.d.revision_id, space=desk.project.display_name)
    assert answer["flags"] == ["wrong"]


def test_a_retired_source_cannot_be_moved_into_a_new_context(desk):
    desk.control.set_mode(desk.cid, MODE_AUTO_MEMORY)
    answer = call(desk.open(replacements=True), "bio_memory_move", space=desk.project.display_name,
                  to_space=desk.empty.display_name, memory_ids=[desk.a.memory_id])
    assert answer["moved"] == [] and answer["not_found"] == [desk.a.memory_id]
    assert desk.store.read(desk.scope, desk.a.memory_id).revision_id == desk.a.revision_id
    assert not desk.control.space_moves_of(desk.a.memory_id)
