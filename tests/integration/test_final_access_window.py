# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Change live authority between the initial token check and the read, or after write formatting."""

import json

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from bio_ce import mcp_server
from tests.integration.test_live_flag_permissions import BODY, TITLE, live  # noqa: F401
from tests.integration.test_managed_recall import HISTORY, READ, USER, call


@pytest.mark.parametrize("live", [False], indirect=True, ids=["legacy"])
@pytest.mark.parametrize("tool", [READ, HISTORY])
def test_token_rotated_after_entry_but_before_the_read_snapshot(live, monkeypatch, tool):
    row = live.store.add(live.general.curated, title=TITLE, content=BODY, source=USER)
    note = live.viewer.on_client
    rotated = []

    def after_entry(client):
        note(client)
        live.control.reissue_token(live.viewer_id)
        rotated.append(True)

    monkeypatch.setattr(live.viewer, "on_client", after_entry)
    with pytest.raises(ToolError) as refused:
        call(live.viewer, tool, memory_id=row.memory_id)
    assert rotated == [True]
    assert all(value not in str(refused.value) for value in (row.memory_id, row.revision_id, TITLE, BODY))


@pytest.mark.parametrize("exact", [False, True], ids=["similar", "same"])
@pytest.mark.parametrize("event", ["unchanged", "flag", "deny_space", "rotate"])
def test_final_notice_authority_keeps_the_primary_outcome(live, monkeypatch, exact, event):
    # The caller writes General. Only the extra match is in a separately revocable project.
    live.control.set_connection_settings(live.viewer_id, all_projects=True)
    scope = live.project.curated
    row = live.store.add(scope, title=TITLE, content=BODY, source=USER)
    compact = mcp_server._compact
    captured = []

    def after_format(result):
        ready = compact(result)
        if not captured and row.memory_id in ready.content[0].text:
            captured.append(json.loads(ready.content[0].text))
            if event == "flag":
                live.control.flag_wrong(row.memory_id, row.revision_id,
                                        project=scope.project, namespace=scope.namespace)
            elif event == "deny_space":
                live.control.set_connection_settings(live.viewer_id, all_projects=False)
            elif event == "rotate":
                live.control.reissue_token(live.viewer_id)
        return ready

    monkeypatch.setattr(mcp_server, "_compact", after_format)
    content = BODY if exact else BODY + " Weekly."
    # call also compares the text block to the structured reply after all formatting.
    answer = call(live.viewer, "bio_memory_create", space="General", title=TITLE, content=content,
                  category="preference", confidence="high", evidence="user_stated")
    before, = captured
    assert live.store.count_current(scope) == 1
    if exact:
        assert before["status"] == answer["status"] == "already_exists"
        assert (before["memory_id"], before["revision_id"]) == (row.memory_id, row.revision_id)
        assert before["existing_space"] == live.project.display_name
        assert live.store.count_current(live.general.curated) == 0
    else:
        assert before["status"] == answer["status"] == "created"
        candidate, = before["similar"]
        assert (candidate["memory_id"], candidate["title"], candidate["content"]) == (row.memory_id, TITLE, BODY)
        assert live.store.count_current(live.general.curated) == 1
        stored = live.store.read(live.general.curated, before["memory_id"])
        assert (stored.revision_id, stored.content) == (before["revision_id"], content)
        assert answer == (before if event == "unchanged" else
                          {key: value for key, value in before.items() if key not in ("similar", "next_step")})
    if event == "unchanged":
        assert answer == before
    else:
        assert "similar" not in answer and "existing_space" not in answer
        assert all(value not in repr(answer) for value in
                   (row.memory_id, row.revision_id, TITLE, BODY, live.project.display_name, live.project.space_id))
