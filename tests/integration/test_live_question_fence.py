# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Real calls on synthetic stores. Make an independent change before the reply leaves the server."""

import sqlite3

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from bio_ce import mcp_server
from bio_ce.control_store import ControlStore
from bio_ce.spaces import PERSONAL_SPACE
from .test_live_flag_permissions import (BODY, MID, PENDING, READ, RESOLVE, SEARCH, START, TITLE, USER,
                                         _restore, call, live)  # noqa: F401


def _mark(p):
    scope = p.general.curated
    row = p.store.add(scope, memory_id=MID, title=TITLE, content=BODY, source=USER)
    p.control.flag_wrong(MID, row.revision_id, project=scope.project, namespace=scope.namespace)
    return row


@pytest.mark.parametrize("event", ["move", "revise", "deny", "rotate"])
def test_last_moment_change_never_returns_a_question_from_an_old_grant_or_location(live, monkeypatch, event):
    row = _mark(live)
    original = mcp_server.flag_item
    seen = []

    def during_render(flag):
        result = original(flag)
        assert result["memory_id"] == MID
        if event == "move":
            assert live.store.move(row.scope, PERSONAL_SPACE.curated, [MID]) == 1
        elif event == "revise":
            live.store.revise(row.scope, MID, expected_revision_id=row.revision_id,
                              title="Edited", content="Corrected by the owner in the app.", source=USER)
        elif event == "rotate":
            live.control.reissue_token(live.viewer_id)
        else:
            live.control.revoke(live.viewer_id)
        seen.append(event)
        return result

    monkeypatch.setattr(mcp_server, "flag_item", during_render)
    try:
        answer = call(live.viewer, PENDING)
    except ToolError as error:
        answer = str(error)
    assert seen == [event]
    assert all(value not in str(answer) for value in (MID, TITLE, BODY, row.revision_id))
    assert live.control.open_flags()[0]["asked_at"] is None


@pytest.mark.parametrize("tool", [READ, SEARCH, START, PENDING, "bio_memory_list"])
def test_flag_read_failure_is_never_an_unmarked_answer(live, monkeypatch, tool):
    _mark(live)
    calls = []

    def fail(self):
        calls.append(True)
        raise sqlite3.OperationalError("synthetic unavailable flag store")

    monkeypatch.setattr(ControlStore, "open_flags", fail)
    options = {READ: {"memory_id": MID}, SEARCH: {"query": "qxglacierbody"}}.get(tool, {})
    try:
        result = call(live.viewer, tool, **options)
    except ToolError as error:
        result = str(error)
    assert calls
    assert all(v not in str(result) for v in (MID, TITLE, BODY, "synthetic unavailable flag store"))


def test_current_revision_stays_marked_after_undo_and_a_user_revision(live):
    row = _restore(live, live.general, live.project)
    new = live.store.revise(row.scope, MID, expected_revision_id=row.revision_id,
                            title="Updated", content="Thursday qxglacierbody for the synthetic test.", source=USER)
    assert call(live.viewer, SEARCH, query="qxglacierbody")["results"] == []
    read = call(live.viewer, READ, memory_id=MID)
    assert read["flags"] == ["wrong"] and read["revision_id"] == new.revision_id
    item, = call(live.viewer, PENDING)["items"]
    assert item["revision_id"] == new.revision_id and item["content"] == new.content
    proposed = call(live.viewer, RESOLVE, memory_id=MID, outcome="retract", expected_revision_id=new.revision_id)
    assert proposed["status"] == "user_action_required"
    assert live.control.open_flags()[0]["memory_id"] == MID



def test_legacy_restore_respects_the_open_mark_even_at_the_earlier_location(tmp_path):
    from contextlib import closing
    from bio_ce.control_store import control_database_for, MODE_AUTO_MEMORY
    from bio_ce.desktop import DesktopMemoryService
    from bio_ce.flags import in_force

    path = tmp_path / "live" / "memories.sqlite3"
    with closing(DesktopMemoryService(path)) as app, ControlStore(control_database_for(path)) as control:
        grant, token = control.create_grant("codex", mode=MODE_AUTO_MEMORY)
        current = control.space("general")
        dst = control.create_space("Later")
        row = app._store.add(current.curated, title=TITLE, content=BODY, memory_id=MID, source=USER)
        backup = app.create_backup(tmp_path / "before.sqlite3")
        app.move_to_space(control, [MID], current, dst)
        control.flag_wrong(MID, row.revision_id, project=dst.project, namespace=dst.curated.namespace)
        app.restore_backup(backup, control=control)
        assert app._store.read(current.curated, MID).revision_id == row.revision_id
        assert len(control.open_flags()) == 1
        assert in_force(control, app._store)[MID]["revision"].scope == current.curated
        control.set_connection_settings(grant.connection_id, all_projects=False)
        server, close = mcp_server.create_mcp_server(path, connection_id=grant.connection_id, token=token)
        try:
            assert call(server, SEARCH, query="qxglacierbody")["results"] == []
            assert call(server, READ, memory_id=MID)["flags"] == ["wrong"]
        finally:
            close()


@pytest.mark.parametrize("live", [False], indirect=True, ids=["legacy"])
def test_explicit_revision_cannot_hide_a_live_mark(live):
    row = _mark(live)
    by_revision = call(live.viewer, READ, memory_id=MID, revision_id=row.revision_id)
    assert by_revision["flags"] == ["wrong"] and by_revision["current_evidence"] is False


@pytest.mark.parametrize("live", [False], indirect=True, ids=["legacy"])
@pytest.mark.parametrize("exact", [True, False], ids=["same", "similar"])
def test_legacy_notice_never_recommends_a_marked_source(live, exact):
    row = _restore(live, live.general, live.project)
    answer = call(live.viewer, "bio_memory_create", space="General", title=TITLE,
                  content=BODY if exact else BODY + " Weekly.", category="preference",
                  confidence="high", evidence="user_stated")
    assert answer["status"] == ("already_exists" if exact else "created")
    assert "existing_space" not in answer and "similar" not in answer
    assert all(value not in str(answer) for value in (MID, row.revision_id, TITLE, BODY))


@pytest.mark.parametrize("tool", ["bio_memory_update", "bio_memory_retract"])
@pytest.mark.parametrize("event", ["move", "revoke"])
def test_mark_refusal_cannot_reveal_a_record_after_authority_loss(live, monkeypatch, tool, event):
    from bio_ce.storage.sqlite_store import SQLiteMemoryStore

    row = _mark(live)
    seen = []
    original = SQLiteMemoryStore.read

    def after_read(store, scope, memory_id, **kwargs):
        current = original(store, scope, memory_id, **kwargs)
        if memory_id == MID and not seen and store is not live.store:
            seen.append(event)
            if event == "move":
                assert live.store.move(scope, PERSONAL_SPACE.curated, [MID]) == 1
            else:
                live.control.revoke(live.viewer_id)
        return current

    monkeypatch.setattr(SQLiteMemoryStore, "read", after_read)
    args = {"memory_id": MID, "expected_revision_id": row.revision_id}
    if tool == "bio_memory_update":
        args.update(change_type="correction", title="Correction", content="Weekly reminders on Mondays.",
                    confidence="high", evidence="user_stated")
    with pytest.raises(ToolError) as error:
        call(live.viewer, tool, **args)
    assert seen == [event]
    assert all(value not in str(error.value) for value in (TITLE, BODY, MID, row.revision_id, "marked_wrong"))
    expected = PERSONAL_SPACE.curated if event == "move" else row.scope
    assert live.store.read(expected, MID).revision_id == row.revision_id
    assert live.control.open_flags()[0]["memory_id"] == MID
