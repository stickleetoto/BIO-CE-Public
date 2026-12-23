# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""A restore keeps the "wrong" marks and the questions waiting on them (owner 2026-11-24, item 4; data_safety).

A backup's connection file holds the marks. Restoring it brings back every mark that was open in the backup for a
memory the restore brings back, unless this PC's connection file already has that very mark (open, or closed since:
the newer decision wins) or another open mark on the memory. So a memory marked wrong is never recalled again just
because it was restored, also into a new data folder; the one question about it is waiting again. Synthetic data.
"""

from __future__ import annotations

import asyncio
from contextlib import closing
from io import StringIO
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from mcp import Client

from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.desktop import DesktopMemoryService
from bio_ce.host_hooks import USER_PROMPT, HookRequest, run_hook
from bio_ce.mcp_server import create_mcp_server

TEXT = "The user deploys on Fridays."


def payload(result) -> dict:
    if getattr(result, "structured_content", None):
        return dict(result.structured_content)
    return json.loads(result.content[0].text)


class Folder:
    """One data folder: memories, its connection file, and an AI connection."""

    def __init__(self, test: unittest.TestCase, root: Path):
        self.database = root / "data" / "memories.sqlite3"
        self.service = DesktopMemoryService(self.database)
        test.addCleanup(self.service.close)
        self.control = ControlStore(control_database_for(self.database))
        test.addCleanup(self.control.close)
        self.grant, self.token = self.control.create_grant("codex")
        self.control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)
        self.test = test

    def call(self, steps):
        server, close = create_mcp_server(self.database, connection_id=self.grant.connection_id, token=self.token)
        self.test.addCleanup(close)

        async def run():
            async with Client(server, raise_exceptions=True) as client:
                return await steps(client)
        return asyncio.run(run())

    def searched(self, query: str) -> list[str]:
        async def steps(client):
            return payload(await client.call_tool("bio_memory_search", {"query": query}))
        return [hit["memory_id"] for hit in self.call(steps)["results"]]

    def pending(self) -> list[dict]:
        async def steps(client):
            return payload(await client.call_tool("bio_memory_pending", {"topic": "when do we deploy?"}))
        return self.call(steps)["items"]

    def hook_context(self, session: str) -> str:
        out = StringIO()
        run_hook(HookRequest(USER_PROMPT, self.grant.host, self.database, self.grant.connection_id, self.token),
                 StringIO(json.dumps({"session_id": session, "prompt": "When does the user deploy Fridays?"})), out)
        return json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"] if out.getvalue() else ""

    def marks(self, memory_id: str) -> list[dict]:
        with closing(sqlite3.connect(self.control.path)) as raw:
            raw.row_factory = sqlite3.Row
            return [dict(row) for row in raw.execute(
                "SELECT * FROM memory_flags WHERE memory_id = ? ORDER BY flag_id", (memory_id,))]


class RestoreKeepsMarksTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-restore-marks-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.old = Folder(self, self.root / "old-pc")
        self.memory = self.old.service.add(title="Deploy day", content=TEXT, source_ref="t")
        self.other = self.old.service.add(title="Editor", content="The user edits in helix.", source_ref="t")
        self.old.service.flag_wrong(self.old.control, self.memory.memory_id)
        self.backup = self.root / "backup-with-mark.sqlite3"
        self.old.service.create_backup(self.backup)

    def test_a_mark_comes_back_in_a_new_data_folder_and_keeps_the_memory_out_of_recall(self):
        new = Folder(self, self.root / "new-pc")
        new.service.restore_backup(self.backup, control=new.control)
        self.assertTrue(new.service.flag_of(new.control, self.memory.memory_id), "the mark came back")
        (mark,) = new.marks(self.memory.memory_id)
        self.assertEqual((mark["status"], mark["revision_id"]), ("open", self.memory.revision_id))
        self.assertFalse(new.service.flag_of(new.control, self.other.memory_id), "only the marked memory")
        self.assertNotIn(self.memory.memory_id, new.searched("deploys Fridays"), "search leaves it out")
        self.assertIn(self.other.memory_id, new.searched("edits helix"), "the others are recalled as before")
        recalled, _sep, question = new.hook_context("s-new").partition("marked wrong")
        self.assertNotIn(TEXT, recalled, "the session hook leaves it out")
        self.assertIn(TEXT, question, "and brings the one question about it")
        self.assertEqual(new.pending(), [], "the hook already asked about this mark")
        self.assertTrue(new.service.flag_of(new.control, self.memory.memory_id))

        # Restore the same original into a separate folder to exercise MCP as the
        # first question channel, without reusing the hook's receipt.
        via_mcp = Folder(self, self.root / "new-mcp")
        via_mcp.service.restore_backup(self.backup, control=via_mcp.control)
        (item,) = via_mcp.pending()
        self.assertEqual((item["kind"], item["memory_id"]), ("wrong", self.memory.memory_id))
        self.assertEqual(via_mcp.pending(), [])
        self.assertTrue(via_mcp.service.flag_of(via_mcp.control, self.memory.memory_id))

    def test_the_mark_in_use_is_not_doubled(self):
        self.old.service.restore_backup(self.backup, control=self.old.control)
        self.assertEqual([m["status"] for m in self.old.marks(self.memory.memory_id)], ["open"])
        self.assertNotIn(self.memory.memory_id, self.old.searched("deploys Fridays"))

    def test_a_mark_closed_since_the_backup_stays_closed(self):
        # The newer decision wins: the person took the mark off after the backup was made.
        self.old.service.clear_flag(self.old.control, self.memory.memory_id)
        self.old.service.restore_backup(self.backup, control=self.old.control)
        self.assertEqual([m["status"] for m in self.old.marks(self.memory.memory_id)], ["cleared"])
        self.assertIn(self.memory.memory_id, self.old.searched("deploys Fridays"))

    def test_a_mark_made_again_since_the_backup_is_the_one_kept(self):
        self.old.service.clear_flag(self.old.control, self.memory.memory_id)
        self.old.service.flag_wrong(self.old.control, self.memory.memory_id)
        self.old.service.restore_backup(self.backup, control=self.old.control)
        self.assertEqual([m["status"] for m in self.old.marks(self.memory.memory_id)], ["cleared", "open"])

    def test_without_the_backups_connection_file_nothing_is_guessed(self):
        self.backup.with_name(self.backup.stem + ".control.sqlite3").unlink()
        new = Folder(self, self.root / "new-pc")
        new.service.restore_backup(self.backup, control=new.control)
        self.assertEqual(new.marks(self.memory.memory_id), [])


if __name__ == "__main__":
    unittest.main()
