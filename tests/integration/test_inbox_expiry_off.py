# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The inbox expiry is off (v0.5 model, owner 2026-11-24, stage V1; data_safety).

v0.5 keeps only memories, and the items still in the inbox wait for the one-time migration question. Until then
nothing may leave the inbox on its own: the daily pass proposes no discard, and a discard an earlier version
proposed is not carried out when it falls due. The pass still finishes a "forget completely" whose clean-up was
held back (that is the person's own deletion). Synthetic data only.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.desktop import DesktopMemoryService
from bio_ce.inbox import inbox_scope, run_expiry
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

GENERAL = MemoryScope("bio-ce-personal", "default")
INBOX = inbox_scope(GENERAL)
USER = SourceProvenance("user-entered", "test")


class InboxExpiryOffTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-expiry-off-")
        self.addCleanup(temp.cleanup)
        self.database = Path(temp.name) / "data" / "memories.sqlite3"
        store = SQLiteMemoryStore(self.database)
        try:
            self.old = store.add(INBOX, title="Editor theme", content="The user may like dark themes.", source=USER)
            self.other = store.add(INBOX, title="Font", content="The user may like a larger font.", source=USER)
        finally:
            store.close()
        self.control = ControlStore(control_database_for(self.database))
        self.addCleanup(self.control.close)
        self.now = datetime.now(timezone.utc)

    def inbox_ids(self) -> set[str]:
        store = SQLiteMemoryStore(self.database, read_only=True)
        try:
            return {revision.memory_id for revision in store.list_current(INBOX, limit=100)}
        finally:
            store.close()

    def run_pass(self, days: int):
        store = SQLiteMemoryStore(self.database)
        try:
            return run_expiry(store, self.control, now=self.now + timedelta(days=days))
        finally:
            store.close()

    def test_an_unused_item_is_never_proposed_or_discarded(self):
        for days in (31, 38, 400):
            with self.subTest(days=days):
                result = self.run_pass(days)
                self.assertEqual((result.proposed, result.discarded), (0, 0))
                self.assertEqual(self.inbox_ids(), {self.old.memory_id, self.other.memory_id})
        self.assertEqual(self.control.pending_cleanup_count(), 0)

    def test_a_discard_proposed_by_an_earlier_version_is_not_carried_out(self):
        due = (self.now + timedelta(days=7)).isoformat(timespec="microseconds").replace("+00:00", "Z")
        self.assertTrue(self.control.propose_discard([self.old.memory_id], due_at=due))
        result = self.run_pass(40)
        self.assertEqual(result.discarded, 0)
        self.assertEqual(self.inbox_ids(), {self.old.memory_id, self.other.memory_id})
        (item,) = self.control.curation_items()
        self.assertEqual(item["status"], "pending", "left for the migration question, not closed silently")

    def test_the_app_pass_deletes_nothing_either(self):
        service = DesktopMemoryService(self.database)
        try:
            service.run_inbox_expiry(self.control)
        finally:
            service.close()
        self.assertEqual(self.inbox_ids(), {self.old.memory_id, self.other.memory_id})


if __name__ == "__main__":
    unittest.main()
