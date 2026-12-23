# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Duplicate updates must preserve the title boundary and recheck the live revision."""

import asyncio
import pytest

from bio_ce import auto_memory, mcp_server
from bio_ce.core.models import SourceProvenance
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from .test_write_outcome import desk, ORIGINAL  # noqa: F401


def update(desk, row, title, content):
    server, close = mcp_server.create_mcp_server(desk.path, connection_id=desk.cid, token=desk.token)
    try:
        return asyncio.run(server.call_tool("bio_memory_update", {
            "space": "General", "memory_id": row.memory_id, "expected_revision_id": row.revision_id,
            "title": title, "content": content, "change_type": "correction",
            "confidence": "high", "evidence": "user_stated",
        })).structured_content
    finally:
        close()


def test_update_preserves_the_field_boundary_in_an_existing_multiline_title(desk):
    with SQLiteMemoryStore(desk.path) as peer:
        row = peer.add(desk.seed.scope, title="Release\nDraft", content=ORIGINAL,
                       source=SourceProvenance("user-entered", "fixture"))
        changed = "Draft\n" + ORIGINAL
        result = update(desk, row, "Release", changed)
        assert result["status"] == "updated"
        actual = peer.read(row.scope, row.memory_id)
        assert (actual.title, actual.content) == ("Release", changed)


@pytest.mark.parametrize("event", ["revision", "mark", "rotate", "stable"])
def test_update_rechecks_an_unchanged_decision(desk, monkeypatch, event):
    row = desk.seed
    original = auto_memory.decide_update
    ran = []

    def after_policy(**fields):
        verdict = original(**fields)
        assert verdict.action == auto_memory.DUPLICATE
        if event == "revision":
            with SQLiteMemoryStore(desk.path) as peer:
                peer.revise(row.scope, row.memory_id, expected_revision_id=row.revision_id,
                            title=row.title, content=ORIGINAL + " Review at noon.", source=row.source)
        elif event == "mark":
            desk.control.flag_wrong(row.memory_id, row.revision_id,
                                    project=row.scope.project, namespace=row.scope.namespace)
        elif event == "rotate":
            desk.control.reissue_token(desk.cid)
        ran.append(event)
        return verdict

    monkeypatch.setattr(auto_memory, "decide_update", after_policy)
    if event == "rotate":
        with pytest.raises(mcp_server.ToolError):
            update(desk, row, row.title, row.content)
    else:
        result = update(desk, row, row.title, row.content)
        if event == "stable":
            assert result["status"] == "unchanged" and result["revision_id"] == row.revision_id
        else:
            assert result["code"] == ("marked_wrong" if event == "mark" else "stale_revision")
    assert ran == [event]
