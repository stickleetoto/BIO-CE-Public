# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v1.1 stage E, part 1 (the v1.1 design, small fixes; owner 2026-12-05):

- E-12: a call with an argument the tool does not have is refused and names it (``spcae`` for ``space`` used to be
  dropped, and the search silently used General); ``project`` and ``namespace`` are always accepted (N16).
- E-7: the space argument's description says what happens: a name matching no space is refused.
- E-8: one result list has ranks 1..n once each, also when hits come from several spaces.
- A search with no result says what to try next.
- A result whose preview was cut says so (``truncated``).

Synthetic data in a scratch folder only.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import tempfile
import unittest

from mcp.server.mcpserver.exceptions import ToolError

from bio_ce.authorship import user_author, with_author
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.mcp_server import create_mcp_server
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

GENERAL = MemoryScope("bio-ce-personal", "default")


class _Server(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(prefix="bio-ce-v11-e1-")
        self.addCleanup(folder.cleanup)
        self.database = Path(folder.name) / "BIO-CE" / "data" / "memories.sqlite3"
        store = SQLiteMemoryStore(self.database)
        self.tea = store.add(GENERAL, title="Tea", content="The user likes green tea in the morning.",
                             source=with_author(SourceProvenance("user-entered", "test"), user_author()))
        store.close()
        control = ControlStore(control_database_for(self.database))
        grant, token = control.create_grant("claude_desktop")
        control.set_mode(grant.connection_id, MODE_AUTO_MEMORY)
        control.close()
        self.server, close = create_mcp_server(self.database, connection_id=grant.connection_id, token=token)
        self.addCleanup(close)

    def call(self, tool: str, /, **arguments):
        async def go():
            try:
                result = await self.server.call_tool(tool, arguments)
            except ToolError as exc:
                return ("refused", str(exc))
            content = getattr(result, "content", None) or (result[0] if isinstance(result, tuple) else result)
            text = " ".join(getattr(item, "text", "") for item in content)
            try:
                return ("ok", json.loads(text))
            except ValueError:
                return ("ok", text)
        return asyncio.run(go())


class UnknownArgumentTests(_Server):
    def test_a_misspelled_space_is_refused_and_named(self):
        for tool, arguments in (("bio_memory_search", {"query": "tea", "spcae": "General"}),
                                ("bio_memory_read", {"memory_id": self.tea.memory_id, "spcae": "General"}),
                                ("bio_memory_history", {"memory_id": self.tea.memory_id, "spcae": "General"}),
                                ("bio_memory_create", {"title": "Coffee", "content": "The user said they like coffee.",
                                                       "category": "preference", "confidence": "high",
                                                       "evidence": "user_stated", "spcae": "General"}),
                                ("bio_space_list", {"verbose": True})):
            with self.subTest(tool=tool):
                status, answer = self.call(tool, **arguments)
                self.assertEqual(status, "refused", answer)
                self.assertIn("invalid_request", answer)
                self.assertIn(repr(next(iter(set(arguments) - {"query", "memory_id", "title", "content", "category",
                                                                  "confidence", "evidence"}))), answer)
        status, _answer = self.call("bio_memory_read", memory_id=self.tea.memory_id)
        self.assertEqual(status, "ok", "nothing else changed")

    def test_project_and_namespace_are_still_accepted(self):
        status, answer = self.call("bio_memory_search", query="tea", project="bio-ce-personal", namespace="default")
        self.assertEqual(status, "ok", answer)
        self.assertEqual([item["memory_id"] for item in answer["results"]], [self.tea.memory_id])


class SpaceDescriptionTests(_Server):
    def test_the_space_argument_says_an_unknown_name_is_refused(self):
        async def tools():
            return await self.server.list_tools()
        for tool in asyncio.run(tools()):
            schema = getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", {})
            space = (schema.get("properties") or {}).get("space")
            if not space:
                continue
            description = space.get("description") or json.dumps(space)
            with self.subTest(tool=tool.name):
                self.assertNotIn("also uses General", description)
                self.assertIn("refused", description)
        status, answer = self.call("bio_memory_search", query="tea", space="Nowhere at all")
        self.assertEqual(status, "refused")
        self.assertIn("space_unknown", answer)


class ResultListTests(_Server):
    def test_ranks_run_from_one_without_repeats_across_spaces(self):
        status, made = self.call("bio_space_create", name="Garden", description="Plants on the balcony.")
        self.assertEqual(status, "ok", made)
        for n in range(3):
            self.call("bio_memory_create", title=f"Tea {n}", content=f"The user said tea number {n} is fine.",
                      category="preference", confidence="high", evidence="user_stated", space="Garden")
        status, answer = self.call("bio_memory_search", query="tea", limit=10)
        self.assertEqual(status, "ok", answer)
        spaces = {item["space"] for item in answer["results"]}  # v1.1 D: a hit names its space
        self.assertEqual(spaces, {"General", "Garden"}, "positive control: hits from two spaces")
        self.assertEqual([item["rank"] for item in answer["results"]], list(range(1, len(answer["results"]) + 1)))

    def test_no_result_says_what_to_try_next(self):
        status, answer = self.call("bio_memory_search", query="lighthouse")
        self.assertEqual(status, "ok", answer)
        self.assertEqual(answer["results"], [])
        self.assertIn("next_step", answer)
        self.assertIn("other words", answer["next_step"])
        status, answer = self.call("bio_memory_search", query="tea")
        self.assertNotIn("next_step", answer, "only when nothing was found")

    def test_a_cut_preview_says_so(self):
        long_text = "The user said the garden plan is: " + "water the plants and check the soil. " * 20
        status, made = self.call("bio_memory_create", title="Garden plan", content=long_text, category="recurring_fact",
                                 confidence="high", evidence="user_stated", space="General")
        self.assertEqual(status, "ok", made)
        self.assertEqual(made.get("status"), "created", made)
        status, answer = self.call("bio_memory_search", query="garden plan")
        long_hit = next((item for item in answer["results"] if item["title"] == "Garden plan"), None)
        self.assertIsNotNone(long_hit, answer)
        self.assertTrue(long_hit["truncated"])
        self.assertTrue(long_text.startswith(long_hit["preview"]), "the preview itself is as before")
        status, answer = self.call("bio_memory_search", query="tea")
        self.assertNotIn("truncated", answer["results"][0], "only when cut")


if __name__ == "__main__":
    unittest.main()
