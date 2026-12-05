# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""N17 (b) (owner 2026-12-05): search and list results name the memory's category, only when it can be trusted.

The category is the ``kind`` an AI tool's save recorded (preference, decision, ...). Before v1.1 (E-11) an update
wrote its change type over ``kind`` ("correction" is also a category name), so a value is shown only from a first
revision, or from a revision that keeps the change type in its own ``change_type`` key (written since E-11). Otherwise,
and for memories without one (saved in the app), the result has no ``category``.

Synthetic data in a scratch folder only.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import tempfile
import unittest

from bio_ce.authorship import ai_author, user_author, with_author
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.mcp_server import create_mcp_server
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

GENERAL = MemoryScope("bio-ce-personal", "default")


class CategoryTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(prefix="bio-ce-n17-")
        self.addCleanup(folder.cleanup)
        self.database = Path(folder.name) / "BIO-CE" / "data" / "memories.sqlite3"
        SQLiteMemoryStore(self.database).close()
        with ControlStore(control_database_for(self.database)) as control:
            self.grant, self.token = control.create_grant("codex")
            control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)
        store = SQLiteMemoryStore(self.database)
        ai = ai_author("codex", self.grant.connection_id)
        # Before E-11: an update wrote its change type over kind; "correction" is also a category name.
        old = store.add(GENERAL, title="Old tea note", content="The user drinks black tea.",
                        source=with_author(SourceProvenance("ai-auto-memory", "codex", {"kind": "preference"}), ai))
        store.revise(GENERAL, old.memory_id, expected_revision_id=old.revision_id, title="Old tea note",
                     content="The user drinks black tea with milk.",
                     source=with_author(SourceProvenance("ai-auto-memory", "codex", {"kind": "correction"}), ai))
        self.old = old
        self.app = store.add(GENERAL, title="App tea note", content="The user buys tea on Fridays.",
                             source=with_author(SourceProvenance("user-entered", "bio-ce-desktop"), user_author()))
        store.close()
        self.server, close = create_mcp_server(self.database, connection_id=self.grant.connection_id,
                                               token=self.token)
        self.addCleanup(close)

    def call(self, tool: str, **arguments):
        async def go():
            result = await self.server.call_tool(tool, arguments)
            return json.loads(" ".join(getattr(item, "text", "") for item in result.content))
        return asyncio.run(go())

    def test_a_trusted_category_is_shown_in_search_and_list(self):
        made = self.call("bio_memory_create", title="Green tea", content="The user likes green tea.",
                         category="decision", confidence="high", evidence="user_stated", space="General")
        changed = self.call("bio_memory_update", memory_id=made["memory_id"], expected_revision_id=made["revision_id"],
                            title="Green tea", content="The user likes green tea in the morning.",
                            change_type="correction", confidence="high", evidence="user_stated")
        self.assertEqual(changed.get("status"), "updated", changed)
        found = {hit["memory_id"]: hit for hit in self.call("bio_memory_search", query="tea")["results"]}
        listed = {item["memory_id"]: item for item in self.call("bio_memory_list")["items"]}
        for answer in (found, listed):
            self.assertEqual(answer[made["memory_id"]].get("category"), "decision",
                             "kept through an update since v1.1, not the change type")
            self.assertNotIn("category", answer[self.old.memory_id], "an update before v1.1 overwrote it")
            self.assertNotIn("category", answer[self.app.memory_id], "saved in the app: none recorded")


if __name__ == "__main__":
    unittest.main()
