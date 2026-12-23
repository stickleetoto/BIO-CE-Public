# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A wrong mark follows the memory. Disclosure follows its live space and the caller's live rights."""

from contextlib import ExitStack
from types import SimpleNamespace

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from bio_ce import bulk_moves
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.mcp_server import create_mcp_server
from bio_ce.space_moves import move_memories, undo_move
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from .test_managed_recall import READ, SEARCH, USER, call


MID = "mem_" + "7" * 32
TITLE = "Synthetic qxglaciername"
BODY = "Keep the qxglacierbody ledger on Fridays."
PENDING = "bio_memory_pending"
START = "bio_memory_start"
RESOLVE = "bio_memory_resolve_flag"


@pytest.fixture(params=[False, True], ids=["legacy", "managed"])
def live(tmp_path, request):
    db = tmp_path / "memories.sqlite3"
    with ExitStack() as stack:
        store = stack.enter_context(SQLiteMemoryStore(db))
        ensure_schema(store, initialize=True)
        control = stack.enter_context(ControlStore(control_database_for(db)))
        with control.held_write():
            control.install_flag_cutover()
        control.set_personal_enabled(True)
        project = control.create_space("Glacier")
        general = control.space("general")

        def connect(host):
            grant, token = control.create_grant(host, mode=MODE_AUTO_MEMORY)
            server, close = create_mcp_server(db, connection_id=grant.connection_id, token=token,
                                              replacements=request.param)
            stack.callback(close)
            return grant.connection_id, server

        mover_id, mover = connect("claude")
        viewer_id, viewer = connect("codex")
        control.set_connection_settings(viewer_id, all_projects=False)
        yield SimpleNamespace(store=store, control=control, general=general, project=project,
                              mover=mover, mover_id=mover_id, viewer=viewer, viewer_id=viewer_id)


def _restore(live, current, marked_in, *, bulk=False):
    """App-only move out of Personal, otherwise a real AI move. Mark before the user undoes it."""
    row = live.store.add(current.curated, title=TITLE, content=BODY, memory_id=MID, source=USER)
    if current.is_personal:
        result = move_memories(live.store, live.control, connection_id=None, source=current,
                               target=marked_in, memory_ids=[MID])
    else:
        result = call(live.mover, "bio_memory_move", memory_ids=[MID], space=current.display_name,
                      to_space=marked_in.display_name)
    event, = result["moved"]
    assert event["memory_id"] == MID
    scope = marked_in.curated
    live.control.flag_wrong(MID, row.revision_id, project=scope.project, namespace=scope.namespace)
    if bulk:
        plan = bulk_moves.preview(live.store, live.control, live.mover_id,
                                  "2000-01-01T00:00:00Z", "2100-01-01T00:00:00Z")
        assert bulk_moves.apply(live.store, live.control, plan)["undone"] == 1
    else:
        assert undo_move(live.store, live.control, event["move_id"])["status"] == "undone"
    assert live.store.read(current.curated, MID).revision_id == row.revision_id
    return row


def _probe(server, target):
    """Compare whole responses including errors, counts, hints and any IDs. Same input even when absent."""
    def observe(name, **options):
        try:
            return call(server, name, **options)
        except ToolError as error:
            return ("ToolError", str(error))

    return {
        "pending": observe(PENDING),
        "start": observe(START),
        "resolve": observe(RESOLVE, memory_id=MID, outcome="kept"),
        "implicit": observe(READ, memory_id=MID),
        "old": observe(READ, memory_id=MID, space="General"),
        "current": observe(READ, memory_id=MID, space=target.display_name),
        "search": observe(SEARCH, query="qxglacierbody"),
        "scoped": observe(SEARCH, query="qxglacierbody", space=target.display_name),
    }


def _allow(live, current, allowed):
    if current.is_personal:
        live.control.set_personal_access(live.viewer_id, can_read=allowed, can_write=allowed)
    else:
        live.control.set_connection_settings(live.viewer_id, all_projects=allowed)


def _question(server, tool, row):
    answer = call(server, tool)
    if tool == START:
        assert answer["always"] == []
        question = answer["question"]
    else:
        question, = answer["items"]
    assert question["kind"] == "wrong"
    assert (question["memory_id"], question["revision_id"]) == (MID, row.revision_id)
    assert (question["title"], question["content"]) == (TITLE, BODY)


@pytest.mark.parametrize("personal", [False, True], ids=["project", "personal"])
@pytest.mark.parametrize("tool", [START, PENDING])
def test_old_space_alone_looks_absent_and_regrant_preserves_question(live, personal, tool):
    current = PERSONAL_SPACE if personal else live.project
    absent = _probe(live.viewer, current)
    assert absent["resolve"] == {"status": "no_flag", "memory_id": MID}
    assert absent["pending"]["items"] == [] and "question" not in absent["start"]
    assert absent["search"]["results"] == []

    row = _restore(live, current, live.general)
    _allow(live, current, True)
    assert call(live.viewer, READ, memory_id=MID, space=current.display_name)["content"] == BODY
    _allow(live, current, False)
    before, = live.control.open_flags()
    assert before["asked_at"] is None
    hidden = _probe(live.viewer, current)
    assert hidden == absent
    assert live.control.open_flags() == (before,)

    # No reconnect. A denied attempt must not have used up the one question.
    _allow(live, current, True)
    _question(live.viewer, tool, row)
    asked, = live.control.open_flags()
    assert asked["asked_by"] == live.viewer_id and asked["asked_at"]
    assert call(live.viewer, RESOLVE, memory_id=MID, outcome="kept")["status"] == "user_action_required"
    assert call(live.viewer, READ, memory_id=MID, space=current.display_name)["flags"] == ["wrong"]
    assert call(live.viewer, SEARCH, query="qxglacierbody", space=current.display_name)["results"] == []
    _allow(live, current, False)
    assert call(live.viewer, RESOLVE, memory_id=MID, outcome="kept") == absent["resolve"]
    assert live.control.open_flags() == (asked,)


@pytest.mark.parametrize("bulk", [False, True], ids=["single", "bulk"])
@pytest.mark.parametrize("tool", [SEARCH, READ, RESOLVE, PENDING, START])
def test_current_space_alone_is_enough_after_undo(live, bulk, tool):
    # The viewer can read/write General but cannot see Glacier, where the mark was made.
    row = _restore(live, live.general, live.project, bulk=bulk)
    if tool == SEARCH:
        assert call(live.viewer, SEARCH, query="qxglacierbody")["results"] == []
    elif tool == READ:
        answer = call(live.viewer, READ, memory_id=MID, space="General")
        assert answer["flags"] == ["wrong"]
        assert (answer["title"], answer["content"]) == (TITLE, BODY)
    elif tool == RESOLVE:
        answer = call(live.viewer, RESOLVE, memory_id=MID, outcome="kept")
        assert answer["status"] == "user_action_required"
        assert live.project.display_name not in str(answer)
    else:
        _question(live.viewer, tool, row)
    flag, = live.control.open_flags()
    assert flag["memory_id"] == MID
