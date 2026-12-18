# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Search and spaces. v1.2 (owner 2026-12-18; replaces v0.5 V2b's order of spaces): a named space is searched alone;
without space, every space the connection may read (never Personal) is ranked together, and every hit names its
space. The prompt hook still recalls from the folder's space, then the "always" spaces. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import tempfile
import unittest

from mcp import Client

from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.host_hooks import USER_PROMPT, HookRequest, build_context
from bio_ce.mcp_server import create_mcp_server
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

GENERAL = MemoryScope("bio-ce-personal", "default")
USER = SourceProvenance("user-entered", "test")


def payload(result) -> dict:
    if getattr(result, "structured_content", None):
        return dict(result.structured_content)
    return json.loads(result.content[0].text)


class SearchOrderTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-v2-order-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.database = self.root / "data" / "memories.sqlite3"
        self.control = ControlStore(control_database_for(self.database))
        self.addCleanup(self.control.close)
        self.alpha = self.control.create_space("Alpha")
        self.prefs = self.control.create_space("Preferences")
        self.beta = self.control.create_space("Beta")
        self.control.set_space_recall(self.prefs.space_id, "always")
        self.folder = self.root / "work" / "alpha"
        self.folder.mkdir(parents=True)
        self.control.link_folder(self.alpha.space_id, self.folder)
        self.control.set_personal_enabled(True)
        store = SQLiteMemoryStore(self.database)
        try:
            for scope, title in ((self.alpha.curated, "Alpha tea"), (GENERAL, "General tea"),
                                 (self.prefs.curated, "Prefs tea"), (self.beta.curated, "Beta tea"),
                                 (PERSONAL_SPACE.curated, "Personal tea")):
                store.add(scope, title=title, content=f"{title}: the user drinks oolong tea.", source=USER)
        finally:
            store.close()
        self.grant, self.token = self.control.create_grant("codex")
        self.control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)
        self.control.set_personal_access(self.grant.connection_id, can_read=True, can_write=False)

    def search(self, **arguments) -> dict:
        server, close = create_mcp_server(self.database, connection_id=self.grant.connection_id, token=self.token)
        self.addCleanup(close)

        async def run():
            async with Client(server, raise_exceptions=True) as client:
                return payload(await client.call_tool("bio_memory_search", {"query": "oolong tea", **arguments}))
        return asyncio.run(run())

    def test_a_named_space_is_searched_alone(self):
        """Rule change, v1.2 (owner 2026-12-18): a named space is searched alone. (Before: the named space, then the
        "always" spaces, then the rest.)"""
        result = self.search(space="Alpha")
        self.assertEqual([hit["title"] for hit in result["results"]], ["Alpha tea"])
        self.assertEqual(result["results"][0]["space"], "Alpha")  # rule change, v1.1 D: its name

    def test_without_a_space_every_readable_space_is_ranked_together(self):
        """Rule change, v1.2 (owner 2026-12-18): no order of spaces; one ranking over every space the connection may
        read, Personal left out. (Before: General first, then the "always" spaces, then the rest.)"""
        result = self.search()["results"]
        titles = [hit["title"] for hit in result]
        self.assertEqual(sorted(titles), ["Alpha tea", "Beta tea", "General tea", "Prefs tea"])
        self.assertEqual({hit["title"]: hit["space"] for hit in result},
                         {"Alpha tea": "Alpha", "Beta tea": "Beta", "General tea": "General", "Prefs tea": "Preferences"})
        self.assertEqual([hit["rank"] for hit in result], [1, 2, 3, 4])

    def test_without_a_space_the_limit_holds(self):
        self.assertEqual(len(self.search(limit=2)["results"]), 2)

    def test_personal_only_when_named(self):
        """Rule change, v1.2: space='Personal' gives Personal's memories only. (Before: Personal first, then the other
        spaces, General among them.) Without space Personal is never searched (the ranking test above)."""
        result = self.search(space="Personal")
        self.assertEqual([hit["title"] for hit in result["results"]], ["Personal tea"])
        self.assertTrue(result["results"][0]["personal"])

    def test_spaces_the_connection_may_not_read_are_left_out(self):
        self.control.set_connection_settings(self.grant.connection_id, all_projects=False)
        titles = [hit["title"] for hit in self.search()["results"]]
        self.assertEqual(titles, ["General tea"])

    def test_the_limit_holds(self):
        """Rule change, v1.2: the named space alone fills the limit, so it gets more memories here. (Before: Alpha's one
        memory and one from another space made the two.)"""
        store = SQLiteMemoryStore(self.database)
        try:
            for number in (2, 3):
                store.add(self.alpha.curated, title=f"Alpha tea {number}",
                          content=f"Alpha tea {number}: the user drinks oolong tea.", source=USER)
        finally:
            store.close()
        result = self.search(space="Alpha", limit=2)["results"]
        self.assertEqual(len(result), 2)
        self.assertEqual({hit["space"] for hit in result}, {"Alpha"})

    def test_the_prompt_hook_uses_the_folder_space_then_the_always_spaces(self):
        context = build_context(HookRequest(USER_PROMPT, "claude", self.database, self.grant.connection_id,
                                            self.token), {"cwd": str(self.folder), "prompt": "oolong tea"})
        self.assertIn("Alpha tea", context)
        self.assertIn("General tea", context)
        self.assertIn("Prefs tea", context)
        self.assertNotIn("Beta tea", context)
        self.assertNotIn("Personal tea", context)


if __name__ == "__main__":
    unittest.main()
