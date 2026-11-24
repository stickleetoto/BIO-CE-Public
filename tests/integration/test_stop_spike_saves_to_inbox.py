# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""What the AI saves when the Stop hook spike asks never becomes a memory by itself (owner 2-D, 2026-11-21).

The hook asks only for a Claude Code connection in Auto memory + Collect (stage CS, R2 §5.6). Whatever the AI then
saves with ``bio_memory_create`` (``user_stated`` or ``user_confirmed``, as the request says) goes to the space's
inbox, where the user sorts it (Suggestions: keep, merge, update, discard). R2 §5.6 sends these to the inbox, not
to the capture candidates table, so the table stays empty and the curated memories unchanged."""

from __future__ import annotations

from pathlib import Path
import sqlite3
import tempfile
import unittest
from contextlib import closing

from bio_ce.auto_memory import AutoMemoryWriter
from bio_ce.control_store import MODE_AUTO_MEMORY, SAVE_COLLECT, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope
from bio_ce.host_hooks import STOP_INSTRUCTION
from bio_ce.inbox import inbox_scope
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
import pytest

# Rule change, v0.5 V4b (BIO_CE_V05_MODEL.md §2, §9.3): saving to the inbox is closed; what the Stop hook asks for is
# now saved by the one write rule (evidence user_stated / user_confirmed only), which test_v4_write_model covers. This
# file is one of those §9.3 deletes in V5; until then it is skipped, not changed.
pytestmark = pytest.mark.skip(reason="v0.5 V4: saving to the inbox is closed; this file is deleted in V5 (§9.3)")

GENERAL = MemoryScope("bio-ce-personal", "default")


class StopSpikeSavesToInboxTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-spike-inbox-")
        self.database = Path(self.temp.name) / "data" / "memories.sqlite3"
        SQLiteMemoryStore(self.database).close()
        self.control = ControlStore(control_database_for(self.database))
        grant, _token = self.control.create_grant("claude")
        self.control.set_mode(grant.connection_id, MODE_AUTO_MEMORY)
        self.control.set_connection_settings(grant.connection_id, save_mode=SAVE_COLLECT)
        self.writer = AutoMemoryWriter(self.database, self.control, scope=GENERAL, connection_id=grant.connection_id)

    def tearDown(self) -> None:
        self.control.close()
        self.temp.cleanup()

    def titles(self, scope: MemoryScope) -> set[str]:
        store = SQLiteMemoryStore(self.database, read_only=True)
        try:
            return {revision.title for revision in store.list_current(scope, limit=100)}
        finally:
            store.close()

    def test_what_the_request_asks_to_save_goes_to_the_inbox_only(self):
        for evidence in ("user_stated", "user_confirmed"):
            self.assertIn(evidence, STOP_INSTRUCTION)
        saves = [("Deploy day", "The user deploys only on Fridays.", "user_stated"),
                 ("Answer language", "The user wants answers in Korean.", "user_confirmed")]
        for title, content, evidence in saves:
            result = self.writer.create(title=title, content=content, category="preference", confidence="high",
                                        evidence=evidence, reason="the user said so in this conversation")
            self.assertEqual((result["status"], result["stage"]), ("created", "inbox"), result)
        self.assertEqual(self.titles(inbox_scope(GENERAL)), {"Deploy day", "Answer language"})
        self.assertEqual(self.titles(GENERAL), set(), "no curated memory without the user")
        with closing(sqlite3.connect(self.control.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM capture_candidates").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
