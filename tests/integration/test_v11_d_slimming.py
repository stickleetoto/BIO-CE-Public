# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v1.1 stage D (owner 2026-12-05): smaller answers and tool definitions for the AI tools.

- Search results keep memory_id, rank, title, preview, space (its name), author (one word) and the three dates
  (truncated only when the preview was cut, personal only from Personal). source, revision_id, score, valid_from,
  valid_until and recorded_at are left out (N8); read and history keep them. A connection with spaces gets no
  project/namespace in the answer's head (N9); a connection bound to one scope keeps them.
- client_matches is not in any answer to an AI tool (N13); the app and the records keep it.
- The text block is compact JSON, the same as the structured content.
- Tool definitions (N16 (b) narrowed + (c)): a connection with spaces does not list project/namespace, but a call that
  still passes them (an old skill) works and a wrong value is refused; the space argument has a short description.

Synthetic data in a scratch folder only.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import tempfile
import unittest

from mcp.server.mcpserver.exceptions import ToolError

from bio_ce.authorship import ai_author, with_author
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.mcp_server import create_mcp_server
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

GENERAL = MemoryScope("bio-ce-personal", "default")
RESULT_FIELDS = {"memory_id", "rank", "title", "preview", "space", "author", "first_saved", "last_changed", "days_ago"}


class _Data(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(prefix="bio-ce-v11-d-")
        self.addCleanup(folder.cleanup)
        self.database = Path(folder.name) / "BIO-CE" / "data" / "memories.sqlite3"
        SQLiteMemoryStore(self.database).close()
        control = ControlStore(control_database_for(self.database))
        self.grant, self.token = control.create_grant("claude_desktop")
        control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)
        control.close()
        store = SQLiteMemoryStore(self.database)
        source = with_author(SourceProvenance("ai-auto-memory", "claude_desktop", {"kind": "preference"}),
                             ai_author("claude_desktop", self.grant.connection_id,
                                       client={"name": "local-agent-mode-bio-ce", "version": "1"}))
        self.coffee = store.add(GENERAL, title="Coffee", content="The user drinks coffee with oat milk.",
                                source=source)
        self.long = store.add(GENERAL, title="Coffee notes", content="Coffee " + "and more words " * 30,
                              source=source)
        store.close()

    def server(self, **kwargs):
        server, close = create_mcp_server(self.database, **kwargs)
        self.addCleanup(close)
        return server

    def spaces_server(self):
        return self.server(connection_id=self.grant.connection_id, token=self.token)

    def call(self, server, tool: str, **arguments):
        async def go():
            return await server.call_tool(tool, arguments)
        result = asyncio.run(go())
        text = " ".join(getattr(item, "text", "") for item in result.content)
        return result, json.loads(text), text


class SearchShapeTests(_Data):
    def test_a_result_has_only_what_an_ai_tool_uses(self):
        _result, answer, _text = self.call(self.spaces_server(), "bio_memory_search", query="coffee")
        self.assertEqual(len(answer["results"]), 2)
        for item in answer["results"]:
            self.assertEqual(set(item) - {"truncated", "category"}, RESULT_FIELDS, item)  # N17: category when trusted
            self.assertEqual(item["space"], "General", "the space's name only")
            self.assertEqual(item["author"], "claude_desktop")
        cut = next(item for item in answer["results"] if item["memory_id"] == self.long.memory_id)
        self.assertIs(cut["truncated"], True)
        whole = next(item for item in answer["results"] if item["memory_id"] == self.coffee.memory_id)
        self.assertNotIn("truncated", whole)
        self.assertNotIn("project", answer)
        self.assertNotIn("namespace", answer)

    def test_a_connection_bound_to_one_scope_keeps_project_and_namespace(self):
        server = self.server(project=GENERAL.project, namespace=GENERAL.namespace)
        _result, answer, _text = self.call(server, "bio_memory_search", query="coffee")
        self.assertEqual((answer["project"], answer["namespace"]), (GENERAL.project, GENERAL.namespace))
        for item in answer["results"]:
            self.assertEqual(set(item) - {"truncated", "category"}, RESULT_FIELDS - {"space"}, item)

    def test_read_and_history_keep_the_details_but_not_client_matches(self):
        server = self.spaces_server()
        _result, read, text = self.call(server, "bio_memory_read", memory_id=self.coffee.memory_id)
        for key in ("revision_id", "source", "recorded_at", "valid_from", "valid_until"):
            self.assertIn(key, read)
        self.assertNotIn("client_matches", text)
        _result, _history, text = self.call(server, "bio_memory_history", memory_id=self.coffee.memory_id)
        self.assertNotIn("client_matches", text)

    def test_the_text_block_is_compact_json(self):
        for tool, arguments in (("bio_memory_search", {"query": "coffee"}),
                                ("bio_memory_read", {"memory_id": self.coffee.memory_id}),
                                ("bio_memory_list", {}), ("bio_memory_start", {})):
            with self.subTest(tool=tool):
                result, answer, text = self.call(self.spaces_server(), tool, **arguments)
                self.assertEqual(text, json.dumps(answer, ensure_ascii=False, separators=(",", ":")))
                self.assertEqual(answer, result.structured_content)


class ToolDefinitionTests(_Data):
    def tools(self, server):
        async def go():
            return await server.list_tools()
        listed = asyncio.run(go())
        return {tool.name: tool for tool in getattr(listed, "tools", listed)}

    def test_a_connection_with_spaces_lists_no_project_or_namespace(self):
        for name, tool in self.tools(self.spaces_server()).items():
            properties = (tool.input_schema or {}).get("properties", {})
            self.assertNotIn("project", properties, name)
            self.assertNotIn("namespace", properties, name)
            if "space" in properties:
                description = properties["space"].get("description", "")
                self.assertLessEqual(len(description), 160, (name, description))
                self.assertIn("refused", description, name)

    def test_a_connection_bound_to_one_scope_still_lists_them(self):
        tools = self.tools(self.server(project=GENERAL.project, namespace=GENERAL.namespace))
        self.assertIn("project", tools["bio_memory_search"].input_schema["properties"])

    def test_an_old_call_that_passes_project_and_namespace_still_works(self):
        server = self.spaces_server()
        _result, answer, _text = self.call(server, "bio_memory_search", query="coffee", project=GENERAL.project,
                                           namespace=GENERAL.namespace)
        self.assertEqual(len(answer["results"]), 2)
        with self.assertRaises(ToolError):
            self.call(server, "bio_memory_search", query="coffee", project="someone-else")
        with self.assertRaises(ToolError):
            self.call(server, "bio_memory_search", query="coffee", spcae="General")


if __name__ == "__main__":
    unittest.main()
