# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A migrated memory file cannot use a missing or damaged owner boundary as legacy permission."""

import asyncio
from contextlib import closing
from types import SimpleNamespace

import pytest

from bio_ce import host_hooks, project_entry
from bio_ce.control_store import ControlStore, ControlStoreError, MODE_AUTO_MEMORY, control_database_for
from bio_ce.desktop import DesktopMemoryService
from bio_ce.mcp_server import ToolError, create_mcp_server
from tests.integration.test_project_session import project  # noqa: F401


@pytest.mark.parametrize("fault", ["missing", "malformed"])
def test_lost_boundary_blocks_project_entry_and_memory_delivery(tmp_path, monkeypatch, fault):
    path = tmp_path / "data" / "memories.sqlite3"
    with closing(DesktopMemoryService(path)) as app, ControlStore(control_database_for(path)) as control:
        grant, secret = control.create_grant("codex", mode=MODE_AUTO_MEMORY)
        cid = grant.connection_id
        row = app.add(title="Synthetic exhibit", content="A synthetic meeting at the south entrance.", source_ref="test")
    assert project_entry.enable_projects(path, tmp_path / "pre.sqlite3", confirm=lambda _: True)
    with closing(DesktopMemoryService(path)) as app, ControlStore(control_database_for(path)) as control:
        server, close = create_mcp_server(path, connection_id=cid, token=secret, replacements=True)
        try:
            assert project_entry._eligible(path, cid, secret)
            args = {"space": "General", "memory_id": row.memory_id}
            reply = asyncio.run(server.call_tool("bio_memory_read", args))
            assert row.content in reply.content[0].text
            with control.held_write():
                query = "DELETE FROM app_settings" if fault == "missing" else "UPDATE app_settings SET value='{}'"
                control._connection.execute(query + " WHERE key='flags.cutover.v1'")
            with pytest.raises((ControlStoreError, ToolError)):
                project_entry._eligible(path, cid, secret)
            with pytest.raises(ToolError) as denied:
                asyncio.run(server.call_tool("bio_memory_read", args))
            assert row.content not in str(denied.value) and row.memory_id not in str(denied.value)
            request = host_hooks.HookRequest(host_hooks.SESSION_START, "codex", path, cid, secret)
            assert not host_hooks.build_context(request, {"cwd": str(tmp_path)}, replacements=True)
            monkeypatch.setattr(project_entry.sys, "frozen", True, raising=False)
            context = SimpleNamespace(state="ready", service=app, control=control)
            with pytest.raises(ControlStoreError):
                project_entry.current_mode(context)
            with pytest.raises(ControlStoreError):
                project_entry.resume_moves(control, app._store)
            with pytest.raises(ControlStoreError):
                control.require_flag_cutover()
        finally:
            close()


@pytest.mark.parametrize("phase", ["during", "reader"])
def test_missing_boundary_during_review_cannot_approve_or_deliver(project, phase):
    from bio_ce.state_drafts import Unavailable
    from bio_ce.storage.state_ledger import StateLedger

    p = project

    def remove():
        with p.control.held_write():
            p.control._connection.execute("DELETE FROM app_settings WHERE key='flags.cutover.v1'")
        return True

    with p.session() as review:
        assert review.current(p.binding) is not None
        if phase == "during":
            with pytest.raises(Unavailable):
                review.commit_review(p.state.encode(), generation=0, confirm=remove)
            assert StateLedger(p.store, p.sid)._internal_head() is None
        else:
            revision = review.commit_review(p.state.encode(), generation=0, confirm=lambda: True)
            assert p.read()["revision"] == revision
            remove()
            assert p.read() is None


def test_missing_marker_at_commit_blocks_a_managed_mcp_write(project, monkeypatch):
    from bio_ce.auto_memory import AutoMemoryWriter

    p = project
    server, close = create_mcp_server(p.path, connection_id=p.cid, token=p.token, replacements=True)
    original = AutoMemoryWriter.create
    calls = []

    def race(self, *args, **kwargs):
        calls.append(True)
        with p.control.held_write():
            p.control._connection.execute("DELETE FROM app_settings WHERE key='flags.cutover.v1'")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(AutoMemoryWriter, "create", race)
    request = dict(space=p.space.display_name, title="Choice", content="Choose the larger fixture.",
                   category="preference", confidence="high", evidence="user_stated")
    try:
        with pytest.raises(ToolError):
            asyncio.run(server.call_tool("bio_memory_create", request))
    finally:
        close()
        assert calls == [True]
        assert p.store.count_current(p.space.curated) == 0
