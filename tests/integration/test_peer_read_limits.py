# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Extra limits on the second observation of a pure MCP read."""

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from bio_ce import mcp_server
from bio_ce.storage import managed_recall
from tests.integration.test_live_flag_permissions import BODY, MID, TITLE, live  # noqa: F401
from tests.integration.test_managed_recall import READ, SEARCH, USER, call
from tests.integration.test_project_session import project  # noqa: F401


@pytest.mark.parametrize("managed", [False, True])
@pytest.mark.parametrize("repeat", [False, True])
def test_one_client_note_and_one_counter_even_with_repeated_foreign_commits(project, monkeypatch, managed, repeat):
    p = project
    p.store.add(p.space.curated, title=TITLE, content=BODY, source=USER, memory_id=MID)
    calls, notes, attempts = [], [], []
    server, close = mcp_server.create_mcp_server(
        p.path, connection_id=p.cid, token=p.token, replacements=managed, on_call=calls.append)
    dispatch = server._dispatch_tool

    async def after(*args, **kwargs):
        result = await dispatch(*args, **kwargs)
        attempts.append(True)
        if len(attempts) == 1 or repeat:
            p.control.record(host="claude", connection_id=p.other.connection_id, action="create", outcome="rejected")
        return result

    monkeypatch.setattr(server, "on_client", notes.append)
    monkeypatch.setattr(server, "_dispatch_tool", after)
    try:
        if repeat:
            with pytest.raises(ToolError, match="changed"):
                call(server, READ, space="Atlas", memory_id=MID)
        else:
            assert call(server, READ, space="Atlas", memory_id=MID)["content"] == BODY
        assert calls == [READ] and len(notes) == 1 and len(attempts) == 2
    finally:
        close()


@pytest.mark.parametrize("event", ["clock", "regrant", "same_preview"])
def test_identical_looking_search_must_not_hide_a_boundary_change(live, monkeypatch, event):
    p = live
    long_text = BODY * 12
    row = p.store.add(p.general.curated, memory_id=MID, title=TITLE, content=long_text, source=USER)
    dispatch = p.viewer._dispatch_tool
    rendered = []

    async def after(*args, **kwargs):
        result = await dispatch(*args, **kwargs)
        rendered.append(result.structured_content)
        if len(rendered) == 1:
            p.control.record(host="claude", connection_id=p.mover_id, action="create", outcome="rejected")
            if event == "clock":
                monkeypatch.setattr(managed_recall, "utc_now", lambda: "2001-01-01T00:00:00.000000Z")
            elif event == "regrant":
                p.control.set_connection_settings(p.viewer_id, all_projects=True)
                p.control.set_connection_settings(p.viewer_id, all_projects=False)
            else:
                p.store.revise(row.scope, MID, expected_revision_id=row.revision_id,
                               title=TITLE, content=long_text + " New tail.", source=USER)
        return result

    monkeypatch.setattr(p.viewer, "_dispatch_tool", after)
    with pytest.raises(ToolError) as refused:
        call(p.viewer, SEARCH, space="General", query="qxglacierbody")
    assert rendered[0]["results"][0]["truncated"] is True
    assert all(value not in str(refused.value) for value in (MID, TITLE, BODY, row.revision_id))
