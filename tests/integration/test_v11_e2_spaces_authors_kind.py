# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v1.1 stage E, part 2 (the v1.1 design, small fixes; owner 2026-12-05):

- E-6: reading or listing the history of a memory without its space finds the space it is in (a readable space other
  than Personal); a change, retraction or move given the wrong space is not done and says ``space='…'``. A memory in
  Personal reached without its space gets exactly the error a memory that does not exist gets.
- E-9: a revision written before BIO CE recorded authors, by an AI connection, shows that AI as its author, marked
  derived; the stored revision is unchanged.
- E-10: the client name the Claude app sends in local agent mode matches it (``local-agent-mode-bio-ce``); a stored
  ``client_matches`` is worked out again when read.
- E-11: a change keeps the memory's category in ``kind`` and records its change type under ``change_type``.

Synthetic data in a scratch folder only.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import tempfile
import unittest

from mcp.server.mcpserver.exceptions import ToolError

from bio_ce.authorship import shown_author, user_author, with_author
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.mcp_server import create_mcp_server
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

GENERAL = MemoryScope("bio-ce-personal", "default")
NOT_THERE = "mem_" + "0" * 32


class _Server(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(prefix="bio-ce-v11-e2-")
        self.addCleanup(folder.cleanup)
        self.database = Path(folder.name) / "BIO-CE" / "data" / "memories.sqlite3"
        SQLiteMemoryStore(self.database).close()
        self.control = ControlStore(control_database_for(self.database))
        self.addCleanup(self.control.close)
        self.grant, self.token = self.control.create_grant("claude_desktop")
        self.control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)
        self.garden = self.control.create_space("Garden")
        self.control.set_personal_enabled(True)
        self.control.set_personal_access(self.grant.connection_id, can_read=True, can_write=True)
        store = SQLiteMemoryStore(self.database)
        source = with_author(SourceProvenance("user-entered", "test"), user_author())
        self.in_garden = store.add(self.garden.curated, title="Roses", content="The user waters the roses daily.",
                                   source=source)
        self.in_personal = store.add(PERSONAL_SPACE.curated, title="Doctor", content="The user sees a doctor.",
                                     source=source)
        store.close()
        self.server, close = create_mcp_server(self.database, connection_id=self.grant.connection_id,
                                               token=self.token)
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

    def revisions(self, scope: MemoryScope, memory_id: str) -> int:
        store = SQLiteMemoryStore(self.database)
        try:
            return len(store.history(scope, memory_id))
        finally:
            store.close()


class FindTheSpaceTests(_Server):
    def test_read_and_history_without_the_space_find_it(self):
        for tool in ("bio_memory_read", "bio_memory_history"):
            with self.subTest(tool=tool):
                status, answer = self.call(tool, memory_id=self.in_garden.memory_id)
                self.assertEqual(status, "ok", answer)
                self.assertEqual(answer["space"]["name"], "Garden")
                self.assertIn("Garden", answer.get("note", ""))

    def test_a_change_with_the_wrong_space_is_not_done_and_names_the_space(self):
        memory = self.in_garden
        cases = (("bio_memory_update", {"memory_id": memory.memory_id, "expected_revision_id": memory.revision_id,
                                        "title": "Roses", "content": "The user waters the roses twice a day.",
                                        "change_type": "update", "confidence": "high",
                                        "evidence": "user_stated"}),
                 ("bio_memory_retract", {"memory_id": memory.memory_id, "expected_revision_id": memory.revision_id}),
                 ("bio_memory_move", {"memory_ids": [memory.memory_id], "to_space": "General"}))
        for tool, arguments in cases:
            with self.subTest(tool=tool):
                status, answer = self.call(tool, **arguments)
                self.assertEqual(status, "refused", answer)
                self.assertIn("space='Garden'", answer)
                self.assertEqual(self.revisions(self.garden.curated, memory.memory_id), 1, "nothing changed")
        status, answer = self.call("bio_memory_read", memory_id=memory.memory_id, space="Garden")
        self.assertEqual(answer["space"]["name"], "Garden", "not moved")

    def test_a_personal_memory_without_its_space_looks_like_one_that_does_not_exist(self):
        cases = {
            "bio_memory_read": lambda memory_id: {"memory_id": memory_id},
            "bio_memory_history": lambda memory_id: {"memory_id": memory_id},
            "bio_memory_update": lambda memory_id: {"memory_id": memory_id,
                                                    "expected_revision_id": self.in_personal.revision_id,
                                                    "title": "Doctor", "content": "The user sees a dentist.",
                                                    "change_type": "update", "confidence": "high",
                                                    "evidence": "user_stated"},
            "bio_memory_retract": lambda memory_id: {"memory_id": memory_id,
                                                     "expected_revision_id": self.in_personal.revision_id},
        }
        for tool, arguments in cases.items():
            with self.subTest(tool=tool):
                hidden = self.call(tool, **arguments(self.in_personal.memory_id))
                missing = self.call(tool, **arguments(NOT_THERE))
                self.assertEqual(hidden, missing)
                self.assertEqual(hidden[0], "refused")
                self.assertNotIn("Personal", hidden[1])
        self.assertEqual(self.revisions(PERSONAL_SPACE.curated, self.in_personal.memory_id), 1)
        status, answer = self.call("bio_memory_read", memory_id=self.in_personal.memory_id, space="Personal")
        self.assertEqual(status, "ok", "positive control: named, it is read")


class AuthorTests(_Server):
    def add_raw(self, metadata: dict, source_type: str = "ai-auto-memory") -> str:
        store = SQLiteMemoryStore(self.database)
        try:
            return store.add(GENERAL, title="Old tea", content="The user liked black tea back then.",
                             source=SourceProvenance(source_type, "claude:conn_x", metadata)).memory_id
        finally:
            store.close()

    def test_an_ai_revision_from_before_authors_were_recorded_shows_that_ai_as_derived(self):
        memory_id = self.add_raw({"host": "claude", "connection_id": "conn_x", "kind": "preference"})
        status, answer = self.call("bio_memory_read", memory_id=memory_id)
        self.assertEqual(answer["author"], {"kind": "ai", "host": "claude", "derived": True})
        status, history = self.call("bio_memory_history", memory_id=memory_id)
        self.assertEqual(history["revisions"][0]["author"]["derived"], True)
        status, found = self.call("bio_memory_search", query="black tea")
        self.assertEqual(found["results"][0]["author"], "claude")
        store = SQLiteMemoryStore(self.database)
        try:
            self.assertNotIn("author", store.read(GENERAL, memory_id).source.metadata, "stored as it was")
        finally:
            store.close()
        other = self.add_raw({"host": "claude"}, source_type="user-entered")
        self.assertEqual(self.call("bio_memory_read", memory_id=other)[1]["author"]["kind"], "unknown",
                         "only AI auto-memory revisions")

    def test_the_local_agent_mode_client_name_matches_the_claude_app(self):
        stored = {"kind": "ai", "host": "claude_desktop", "connection_id": "conn_x",
                  "client": {"name": "local-agent-mode-bio-ce", "version": "1"}, "client_matches": False}
        memory_id = self.add_raw({"host": "claude_desktop", "author": stored})
        store = SQLiteMemoryStore(self.database)
        try:
            revision = store.read(GENERAL, memory_id)
        finally:
            store.close()
        self.assertIs(shown_author(revision)["client_matches"], True, "worked out again when read (the app shows it)")
        # Rule change, v1.1 D (owner 2026-12-05, N13): not in an answer to an AI tool.
        status, answer = self.call("bio_memory_read", memory_id=memory_id)
        self.assertNotIn("client_matches", json.dumps(answer))


class ChangeKeepsTheCategoryTests(_Server):
    def test_kind_stays_the_category_and_the_change_type_has_its_own_key(self):
        status, made = self.call("bio_memory_create", title="Coffee", content="The user said they like coffee.",
                                 category="preference", confidence="high", evidence="user_stated", space="General")
        self.assertEqual(made.get("status"), "created", made)
        status, changed = self.call("bio_memory_update", memory_id=made["memory_id"],
                                    expected_revision_id=made["revision_id"], title="Coffee",
                                    content="The user said they like coffee without sugar.",
                                    change_type="refinement", confidence="high", evidence="user_stated")
        self.assertEqual(changed.get("status"), "updated", changed)
        store = SQLiteMemoryStore(self.database)
        try:
            metadata = store.read(GENERAL, made["memory_id"]).source.metadata
        finally:
            store.close()
        self.assertEqual(metadata["kind"], "preference")
        self.assertEqual(metadata["change_type"], "refinement")


if __name__ == "__main__":
    unittest.main()
