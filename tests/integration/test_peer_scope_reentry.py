# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A direct move out and back has no audit entry and preserves the revision ID."""

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from tests.integration.test_live_flag_permissions import BODY, MID, TITLE, live  # noqa: F401
from tests.integration.test_managed_recall import HISTORY, LIST, READ, SEARCH, USER, call


@pytest.mark.parametrize("name,options", [
    (READ, {"memory_id": MID}),
    (HISTORY, {"memory_id": MID}),
    (SEARCH, {"query": "qxglacierbody"}),
    (LIST, {}),
])
def test_same_revision_reentering_readable_scope_invalidates_first_reply(live, monkeypatch, name, options):
    p = live
    source, private = p.general.curated, p.project.curated
    assert not p.control.space_access(p.viewer_id, p.project)[0]
    row = p.store.add(source, title=TITLE, content=BODY, memory_id=MID, source=USER)
    dispatch = p.viewer._dispatch_tool
    rendered, moves = [], []
    # The first tool call records its client in the control database.
    # Start the comparison after that note, so only the memory file changes.
    baseline = call(p.viewer, name, space="General", **options)
    assert MID in str(baseline) and p.control.connection_notes(p.viewer_id)
    stamp = p.control.access_stamp()

    async def after(*args, **kwargs):
        result = await dispatch(*args, **kwargs)
        rendered.append(result.structured_content)
        if len(rendered) == 1:
            moves.append(p.store.move(source, private, [MID]))
            moves.append(p.store.move(private, source, [MID]))
        return result

    with monkeypatch.context() as patch:
        patch.setattr(p.viewer, "_dispatch_tool", after)
        with pytest.raises(ToolError, match="changed") as refused:
            call(p.viewer, name, space="General", **options)
    assert moves == [1, 1] and baseline == rendered[0] and len(rendered) <= 2
    assert p.control.access_stamp() == stamp
    assert p.store.read(source, MID) == row
    assert all(value not in str(refused.value) for value in (MID, row.revision_id, TITLE, BODY))
    assert call(p.viewer, name, space="General", **options) == rendered[0]


def test_unobserved_direct_move_does_not_cancel_an_independent_read(live, monkeypatch):
    p = live
    source, private = p.general.curated, p.project.curated
    p.store.add(source, title=TITLE, content=BODY, memory_id=MID, source=USER)
    hidden = p.store.add(private, title="Other", content="A separate synthetic record.", source=USER)
    dispatch = p.viewer._dispatch_tool
    moves = []

    async def after(*args, **kwargs):
        result = await dispatch(*args, **kwargs)
        if not moves:
            moves.append(p.store.move(private, source, [hidden.memory_id]))
            moves.append(p.store.move(source, private, [hidden.memory_id]))
        return result

    monkeypatch.setattr(p.viewer, "_dispatch_tool", after)
    answer = call(p.viewer, READ, space="General", memory_id=MID)
    assert moves == [1, 1] and answer["content"] == BODY
    assert hidden.memory_id not in str(answer) and hidden.content not in str(answer)
