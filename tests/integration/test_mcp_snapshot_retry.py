# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""A memory that changed while an AI tool's write was reading (2026-12-03).

test_night_concurrent_writers failed once in the rc2 commit run and once in 12 repeats: an AI create, while the app
was writing, got ``SnapshotChangedError`` ("memory changed during read; retry the request") from the similarity
read that comes before the save. The write tools did not catch it, and mcp 2.x shows an unexpected exception to the
AI only as "Error executing tool bio_memory_create", so the tool could not know it should simply try again.

- The read before the save (nothing is written yet) is tried again, up to three times.
- If it still changes every time, every write tool answers the read tools' explicit "Memory changed during the
  request; retry." instead of the bare error.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from mcp import Client

from bio_ce.auto_memory import AutoMemoryWriter
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SnapshotChangedError, SourceProvenance
from bio_ce.mcp_server import create_mcp_server
from bio_ce.spaces import CURATED_NAMESPACE, GENERAL_PROJECT
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

GENERAL = MemoryScope(GENERAL_PROJECT, CURATED_NAMESPACE)

MEMORY_ID, REVISION_ID = "mem_" + "0" * 32, "rev_" + "0" * 64  # well formed, never looked up
CREATE = {"title": "Coffee", "content": "The user drinks coffee without sugar.", "category": "preference",
          "confidence": "high", "evidence": "user_stated", "space": "General"}


def text_of(result) -> str:
    return " ".join(getattr(part, "text", "") for part in result.content)


class SnapshotRetryTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-snapshot-")
        self.addCleanup(temp.cleanup)
        self.database = Path(temp.name) / "data" / "memories.sqlite3"
        SQLiteMemoryStore(self.database).close()
        control = ControlStore(control_database_for(self.database))
        grant, self.token = control.create_grant("codex")
        self.cid = grant.connection_id
        control.set_mode(self.cid, MODE_AUTO_MEMORY)
        control.close()

    def call(self, name: str, arguments: dict):
        server, close = create_mcp_server(self.database, connection_id=self.cid, token=self.token)
        self.addCleanup(close)

        async def run():
            async with Client(server, raise_exceptions=False) as client:
                return await client.call_tool(name, arguments)
        return asyncio.run(run())

    def stored(self) -> int:
        store = SQLiteMemoryStore(self.database, read_only=True)
        try:
            return len(store.inventory())
        finally:
            store.close()

    def test_a_change_during_the_read_before_the_save_is_read_again(self):
        real = AutoMemoryWriter._similar
        calls = {"n": 0}

        def flaky(writer, *args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise SnapshotChangedError("memory changed during read; retry the request")
            return real(writer, *args, **kwargs)

        with mock.patch.object(AutoMemoryWriter, "_similar", flaky):
            result = self.call("bio_memory_create", CREATE)
        self.assertFalse(result.is_error, text_of(result))
        self.assertEqual(result.structured_content["status"], "created")
        self.assertEqual(self.stored(), 1)

    def test_a_write_that_keeps_meeting_changes_says_retry_not_a_bare_error(self):
        always = mock.Mock(side_effect=SnapshotChangedError("memory changed during read; retry the request"))
        with mock.patch.object(AutoMemoryWriter, "_similar", always):
            result = self.call("bio_memory_create", CREATE)
        self.assertTrue(result.is_error)
        self.assertIn("Memory changed during the request; retry.", text_of(result))
        self.assertEqual(self.stored(), 0, "the read comes before the save: nothing stored")
        self.assertLessEqual(always.call_count, 3 * 8, "a bounded number of tries")

    def test_a_retry_never_writes_over_another_authors_change(self):
        """Owner 2026-12-03: the retry must not lose another author's change. The server retries only the read
        before a create; an update the AI sends again after "retry" still carries its expected_revision_id, so a
        memory another author changed meanwhile is refused as stale_revision (BIO_CE_V05_MODEL.md §1.1) and the
        other author's text stays."""
        made = self.call("bio_memory_create", CREATE).structured_content
        self.assertEqual(made["status"], "created")
        store = SQLiteMemoryStore(self.database)
        try:
            current = store.read(GENERAL, made["memory_id"])
            theirs = store.revise(GENERAL, made["memory_id"],
                                  expected_revision_id=current.revision_id, title="Coffee",
                                  content="The user now drinks coffee with oat milk.",
                                  source=SourceProvenance("user-entered", "another author"))
        finally:
            store.close()
        update = {"memory_id": made["memory_id"], "expected_revision_id": made["revision_id"], "title": "Coffee",
                  "content": "The user drinks coffee black.", "change_type": "refinement", "confidence": "high",
                  "evidence": "user_stated"}
        real = AutoMemoryWriter.update
        calls = {"n": 0}

        def changed_first(writer, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise SnapshotChangedError("memory changed during read; retry the request")
            return real(writer, **kwargs)

        with mock.patch.object(AutoMemoryWriter, "update", changed_first):
            first = self.call("bio_memory_update", update)
            self.assertIn("Memory changed during the request; retry.", text_of(first))
            again = self.call("bio_memory_update", update)  # the AI sends the same request again
        self.assertEqual((again.structured_content["status"], again.structured_content["code"]),
                         ("refused", "stale_revision"))
        self.assertEqual(again.structured_content["current_revision_id"], theirs.revision_id)
        store = SQLiteMemoryStore(self.database, read_only=True)
        try:
            now = store.read(GENERAL, made["memory_id"])
        finally:
            store.close()
        self.assertEqual((now.revision_id, now.content), (theirs.revision_id, "The user now drinks coffee with oat milk."))

    def test_every_write_tool_names_the_change(self):
        for method, tool, arguments in (
                ("update", "bio_memory_update", {"memory_id": MEMORY_ID, "expected_revision_id": REVISION_ID,
                                                 "title": "x", "content": "The user drinks tea.", "change_type": "refinement",
                                                 "confidence": "high", "evidence": "user_stated"}),
                ("request_retract", "bio_memory_retract", {"memory_id": MEMORY_ID,
                                                   "expected_revision_id": REVISION_ID, "reason": "x"})):
            with self.subTest(tool=tool), mock.patch.object(AutoMemoryWriter, method,
                                                            side_effect=SnapshotChangedError("changed")):
                result = self.call(tool, arguments)
                self.assertTrue(result.is_error)
                self.assertIn("Memory changed during the request; retry.", text_of(result))


if __name__ == "__main__":
    unittest.main()
