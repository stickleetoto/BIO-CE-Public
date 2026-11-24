# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Design R2 D22-7 (owner 2026-11-21): the AI-facing descriptions of the saving tools say when to call them and what
the saving mode Curated (what connecting sets up) does, matching the server's policy and the v4 skill:

- create: the user states or confirms a fact, preference, or decision; search first; stated/confirmed with high
  confidence is saved at once, anything else waits for review; Collect goes to the inbox;
- update: something the user said changes a stored fact; search first; a stated correction is saved at once as a
  new revision; deleting is never automatic (retract, approved by the user)."""

from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
import unittest

from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.mcp_server import create_mcp_server
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


class ToolDescriptionTests(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory(prefix="bio-ce-tool-descriptions-")
        self.addCleanup(scratch.cleanup)
        database = Path(scratch.name) / "data" / "memories.sqlite3"
        store = SQLiteMemoryStore(database)
        store.add(MemoryScope("bio-ce-personal", "default"), title="Seed", content="synthetic",
                  source=SourceProvenance("fixture", "fixture:descriptions"))
        store.close()
        server, close = create_mcp_server(database, project="bio-ce-personal", namespace="default")
        self.addCleanup(close)
        self.descriptions = {tool.name: tool.description or "" for tool in asyncio.run(server.list_tools())}

    def test_create_says_when_to_call_and_what_curated_does(self):
        text = " ".join(self.descriptions["bio_memory_create"].split())
        self.assertIn("When to call: the user states or confirms a fact about themselves or their project", text)
        self.assertIn("Search first", text)
        self.assertIn("confidence high) is saved at once", text)
        self.assertIn("waits for the user's review", text)
        self.assertIn("Collect mode it goes to the inbox", text)

    def test_update_says_when_to_call_and_that_deleting_is_never_automatic(self):
        text = " ".join(self.descriptions["bio_memory_update"].split())
        self.assertIn("When to call: something the user said changes a stored fact", text)
        self.assertIn("saved at once as a new revision", text)
        # Rule change, v0.5 V1 (owner 2026-11-24): an AI tool retracts at once; the user can bring a memory back.
        self.assertIn("To remove a memory, use bio_memory_retract (the user can bring it back)", text)


if __name__ == "__main__":
    unittest.main()
