# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""The default MCP writer and opt-in comparators under deterministic peer changes."""

import asyncio
from types import SimpleNamespace

import pytest

from bio_ce import auto_memory
from bio_ce.control_store import ControlStore, MODE_AUTO_MEMORY, control_database_for
from bio_ce.core.models import SourceProvenance
from bio_ce.mcp_server import ToolError, create_mcp_server
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


SAVE = dict(title="Release", content="The user prefers weekly release notes.",
            category="preference", confidence="high", evidence="user_stated")
SOURCE = SourceProvenance("user-entered", "synthetic")


@pytest.fixture(params=[None, "exact", "narrow_exact"], ids=["default", "exact", "narrow_exact"])
def context(tmp_path, request):
    path = tmp_path / "memories.sqlite3"
    with SQLiteMemoryStore(path) as peer, ControlStore(control_database_for(path)) as control:
        grant, token = control.create_grant("claude", mode=MODE_AUTO_MEMORY)
        target = control.space("general").curated
        side = control.create_space("Planning")
        # Omit the argument for the shipping path. Never change the product default here.
        options = {} if request.param is None else {"candidate_route": request.param}
        yield SimpleNamespace(path=path, peer=peer, control=control, cid=grant.connection_id, token=token,
                              target=target, side=side, options=options)


def after_first_decision(monkeypatch, change):
    original = auto_memory.decide_create
    seen = []

    def intervene(*args, **kwargs):
        decision = original(*args, **kwargs)
        if not seen:
            seen.append(decision.action)
            change()
        return decision

    monkeypatch.setattr(auto_memory, "decide_create", intervene)
    return seen


@pytest.mark.parametrize("event", ["revoke", "rotate", "archive", "hide_duplicate"])
def test_grant_change_between_search_and_save_cannot_write_or_disclose(context, monkeypatch, event):
    p = context
    if event == "hide_duplicate":
        match = p.peer.add(p.side.curated, title=SAVE["title"], content=SAVE["content"], source=SOURCE)
    server, close = create_mcp_server(p.path, connection_id=p.cid, token=p.token, **p.options)

    def change():
        if event == "rotate":
            p.control.reissue_token(p.cid)
        elif event == "revoke":
            p.control.revoke(p.cid)
        elif event == "archive":
            p.control.archive_space(p.side.space_id)
        else:
            p.control.set_connection_settings(p.cid, all_projects=False)

    seen = after_first_decision(monkeypatch, change)
    try:
        destination = "Planning" if event == "archive" else "General"
        with pytest.raises(ToolError) as error:
            asyncio.run(server.call_tool("bio_memory_create", {**SAVE, "space": destination}))
        assert seen == [auto_memory.DUPLICATE if event == "hide_duplicate" else auto_memory.STORE]
        assert p.peer.count_current(p.target) == 0
        if event == "hide_duplicate":
            assert "Planning" not in str(error.value) and match.memory_id not in str(error.value)
        else:
            assert p.peer.count_current(p.side.curated) == 0
        assert not p.control._connection.execute(
            "SELECT 1 FROM audit_log WHERE action='create' AND outcome IN ('created','duplicate')"
        ).fetchone()
    finally:
        close()


def test_prior_match_cannot_name_a_new_nonmatching_revision(context, monkeypatch):
    p = context
    old = p.peer.add(p.side.curated, title=SAVE["title"], content=SAVE["content"], source=SOURCE)

    def revise():
        p.peer.revise(p.side.curated, old.memory_id, expected_revision_id=old.revision_id,
                      title="Calendar", content="The user prefers Tuesday meetings.", source=SOURCE)

    seen = after_first_decision(monkeypatch, revise)
    writer = auto_memory.AutoMemoryWriter(p.path, p.control, scope=p.target, connection_id=p.cid, **p.options)
    result = writer.create(**SAVE)
    assert seen == [auto_memory.DUPLICATE]
    assert result["status"] == "created" and result["memory_id"] != old.memory_id
    assert p.peer.count_current(p.target) == 1


def test_title_and_body_boundary_is_preserved_in_default_and_opt_in_saves(context):
    p = context
    p.peer.add(p.side.curated, title="Release\nDraft", content=SAVE["content"], source=SOURCE)
    writer = auto_memory.AutoMemoryWriter(p.path, p.control, scope=p.target, connection_id=p.cid, **p.options)
    request = {**SAVE, "content": "Draft\n" + SAVE["content"]}
    created = writer.create(**request)
    assert created["status"] == "created"
    repeated = writer.create(**request)
    assert repeated["status"] == "already_exists" and repeated["memory_id"] == created["memory_id"]
    assert p.peer.count_current(p.target) == 1


@pytest.mark.parametrize("interval", [{"valid_until": "2021-01-01T00:00:00Z"},
                                       {"valid_from": "2100-01-01T00:00:00Z"}], ids=["expired", "future"])
def test_peer_insert_outside_validity_cannot_block_current_save(context, monkeypatch, interval):
    p = context

    def insert():
        p.peer.add(p.side.curated, title=SAVE["title"], content=SAVE["content"], source=SOURCE, **interval)

    seen = after_first_decision(monkeypatch, insert)
    writer = auto_memory.AutoMemoryWriter(p.path, p.control, scope=p.target, connection_id=p.cid, **p.options)
    result = writer.create(**SAVE)
    assert seen == [auto_memory.STORE]
    assert result["status"] == "created" and "similar" not in result
    assert p.peer.count_current(p.target) == 1
