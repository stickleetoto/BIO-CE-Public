# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v0.5 V4c (BIO_CE_V05_MODEL.md §7.3, §9.4, §10): the revised MCP contract.

- The tools: the six v0.4 ones, the two for marks, and the three for spaces.
- Search, read and history give memories only: no ``include_inbox``, no ``stage``, no inbox fallback.
- ``bio_memory_create`` has ``space``; every refusal has one shape and a code from one fixed list.
- A tool approval made before the space tools reads as on and "outdated", never as off; the user's Update adds them
  (with a backup) and nothing changes them silently.
Synthetic data only.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from mcp import Client

from bio_ce import host_hooks
from bio_ce.auto_memory import REFUSAL_CODES, refusal
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.inbox import inbox_scope
from bio_ce.mcp_server import create_mcp_server
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

GENERAL = MemoryScope("bio-ce-personal", "default")
USER = SourceProvenance("user-entered", "t")
TOOLS = {"bio_memory_search", "bio_memory_read", "bio_memory_history", "bio_memory_create", "bio_memory_update",
         "bio_memory_retract", "bio_memory_pending", "bio_memory_resolve_flag", "bio_space_list", "bio_space_create",
         "bio_memory_move", "bio_memory_list",  # v1.1 B (owner 2026-12-05): the list tool
         "bio_memory_start"}  # v1.1 A: the start tool


def payload(result) -> dict:
    if getattr(result, "structured_content", None):
        return dict(result.structured_content)
    return json.loads(result.content[0].text)


class ContractTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-v4-contract-")
        self.addCleanup(temp.cleanup)
        self.database = Path(temp.name) / "data" / "memories.sqlite3"
        store = SQLiteMemoryStore(self.database)
        try:
            self.memory = store.add(GENERAL, title="Tea", content="The user drinks green tea every morning.",
                                    source=USER)
            self.inbox_item = store.add(inbox_scope(GENERAL), title="Coffee", content="The user drinks coffee too.",
                                        source=USER)
        finally:
            store.close()
        self.control = ControlStore(control_database_for(self.database))
        self.addCleanup(self.control.close)
        self.grant, self.token = self.control.create_grant("codex")
        self.control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)

    def session(self, steps):
        server, close = create_mcp_server(self.database, connection_id=self.grant.connection_id, token=self.token)
        self.addCleanup(close)

        async def run():
            async with Client(server, raise_exceptions=False) as client:
                return await steps(client)
        return asyncio.run(run())

    def test_the_tools_and_their_arguments(self):
        async def steps(client):
            listed = await client.list_tools()
            return {tool.name: tool for tool in getattr(listed, "tools", listed)}
        tools = self.session(steps)
        self.assertEqual(set(tools), TOOLS)
        self.assertNotIn("include_inbox", tools["bio_memory_search"].input_schema["properties"])
        self.assertIn("space", tools["bio_memory_create"].input_schema["properties"])
        self.assertEqual(set(host_hooks.BIO_TOOLS), TOOLS - {"bio_memory_pending", "bio_memory_resolve_flag"})

    def test_the_write_rule_is_in_the_first_512_characters_of_the_instructions(self):
        server, close = create_mcp_server(self.database, connection_id=self.grant.connection_id, token=self.token)
        self.addCleanup(close)
        start = server.instructions[:512]
        for phrase in ("user_stated", "user_confirmed", "needs_user_confirmation", "next_step",
                       "bio_memory_create needs space"):
            self.assertIn(phrase, start)
        for gone in ("Saving mode", "review", "inbox", "Without space, BIO CE uses General"):
            self.assertNotIn(gone, server.instructions)

    def test_reads_give_memories_only_and_no_stage(self):
        async def steps(client):
            found = payload(await client.call_tool("bio_memory_search", {"query": "drinks", "space": "General"}))
            read = payload(await client.call_tool("bio_memory_read", {"memory_id": self.memory.memory_id}))
            history = payload(await client.call_tool("bio_memory_history", {"memory_id": self.memory.memory_id}))
            inbox = await client.call_tool("bio_memory_read", {"memory_id": self.inbox_item.memory_id})
            return found, read, history, inbox
        found, read, history, inbox = self.session(steps)
        self.assertEqual([hit["memory_id"] for hit in found["results"]], [self.memory.memory_id])
        for result in (found, read, history, *found["results"]):
            self.assertNotIn("stage", result)
        self.assertTrue(inbox.is_error, "an inbox item is not a memory")

    def test_refusals_have_one_shape_and_a_fixed_code_list(self):
        self.assertEqual(REFUSAL_CODES, {
            "needs_user_confirmation", "refused_content", "not_lasting", "invalid_request", "stale_revision",
            "rate_limited", "space_required", "marked_wrong", "brake", "space_exists", "name_unavailable", "personal_out"})
        # Rule change (owner 2026-11-30): no daily cap on new spaces, so no "daily_limit".
        with self.assertRaises(ValueError):
            refusal("queued_for_review", "x", "y")

        async def steps(client):
            base = {"title": "Units", "category": "preference", "confidence": "high", "evidence": "user_stated"}
            return [payload(await client.call_tool("bio_memory_create", {**base, **extra})) for extra in (
                {"content": "The user prefers metric units."},
                {"content": "The user might prefer imperial units.", "evidence": "inferred", "space": "General"},
                {"content": "Token ghp_" + "A1b2C3d4" * 5, "space": "General"},
                {"content": "ok", "space": "General"},
                {"content": "The user prefers metric units.", "category": "mood", "space": "General"},
            )]
        results = self.session(steps)
        self.assertEqual([result["code"] for result in results], [
            "space_required", "needs_user_confirmation", "refused_content", "not_lasting", "invalid_request"])
        for result in results:
            self.assertEqual(result["status"], "refused")
            self.assertTrue(result["message"] and result["next_step"])
            self.assertIn(result["code"], REFUSAL_CODES)


class ApprovalListTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-v4-approvals-")
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "settings.json"

    def write(self, tools) -> None:
        self.path.write_text(json.dumps({"permissions": {"allow": [f"mcp__bio-ce__{tool}" for tool in tools]}}),
                             encoding="utf-8")

    def test_an_approval_from_before_the_space_tools_is_on_and_outdated(self):
        self.write(host_hooks.BIO_TOOLS[:6])
        self.assertTrue(host_hooks.tool_approval_enabled("claude", self.path))
        self.assertTrue(host_hooks.tool_approval_outdated("claude", self.path))
        self.assertTrue(host_hooks.set_tool_approval("claude", self.path, True))  # what the user's Update does
        self.assertTrue(host_hooks.tool_approval_enabled("claude", self.path))
        self.assertFalse(host_hooks.tool_approval_outdated("claude", self.path))

    def test_no_approval_is_off_and_not_outdated(self):
        self.write([])
        self.assertFalse(host_hooks.tool_approval_enabled("claude", self.path))
        self.assertFalse(host_hooks.tool_approval_outdated("claude", self.path))

    def test_status_shows_it_and_the_skill_update_adds_the_space_tools(self):
        from tests.unit.test_memory_skill import ManagerSkillTests  # its connected-host fixture

        case = ManagerSkillTests("test_install_needs_a_connection")
        case.setUp()
        self.addCleanup(case.doCleanups)  # its own cleanups close the manager, then remove its folder
        manager = case.manager
        manager.install_memory_skill("claude", approved=True)
        path = host_hooks.tool_approval_path("claude", manager.env)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        data["permissions"] = {"allow": [f"mcp__bio-ce__{tool}" for tool in host_hooks.BIO_TOOLS[:6]]}
        path.write_text(json.dumps(data), encoding="utf-8")
        self.assertTrue(manager.status("claude").approvals_outdated)
        before = path.read_text(encoding="utf-8")
        manager.status("claude")
        self.assertEqual(path.read_text(encoding="utf-8"), before, "nothing changes it silently")
        manager.install_memory_skill("claude", approved=True)
        self.assertFalse(manager.status("claude").approvals_outdated)
        self.assertTrue(host_hooks.tool_approval_enabled("claude", path))


if __name__ == "__main__":
    unittest.main()
