# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Explicit tool registration on an isolated server. No app, user action or store."""

import asyncio

import pytest

from bio_ce.control_store import ControlStore, MODE_AUTO_MEMORY, control_database_for
from bio_ce.mcp_server import create_mcp_server
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


def test_tools_are_opt_in_and_do_not_accept_an_approval_flag(tmp_path):
    from bio_ce.handoff_proposals import register_proposals
    from mcp.server.mcpserver.exceptions import ToolError

    class Port:
        seen = []

        def propose(self, payload, base_revision):
            self.seen.append((payload, base_revision))
            return {"status": "pending"}

        def latest(self):
            return {"status": "unavailable"}

    async def through_tools():
        path = tmp_path / "memories.sqlite3"
        SQLiteMemoryStore(path).close()
        with ControlStore(control_database_for(path)) as control:
            grant, token = control.create_grant("codex", mode=MODE_AUTO_MEMORY)
        server, close = create_mcp_server(path, connection_id=grant.connection_id, token=token)
        try:
            before = {tool.name for tool in await server.list_tools()}
            port = Port()
            register_proposals(server, port)
            names = {tool.name for tool in await server.list_tools()}
            assert names - before == {"bio_memory_propose_state", "bio_memory_project_state"}
            assert not before - names
            args = {"payload": "synthetic", "base_revision": None}
            with pytest.raises(ToolError):
                await server.call_tool("bio_memory_propose_state", {**args, "approved": True})
            assert not port.seen
            result = await server.call_tool("bio_memory_propose_state", args)
            assert result.structured_content == {"status": "pending"}
            assert port.seen == [("synthetic", None)]
            read = await server.call_tool("bio_memory_project_state", {})
            assert read.structured_content == {"status": "unavailable"}
            with SQLiteMemoryStore(path) as db:
                assert db._connection.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 0
        finally:
            close()

    asyncio.run(through_tools())
