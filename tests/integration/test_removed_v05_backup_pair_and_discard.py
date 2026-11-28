# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""V5 split (move only; BIO_CE_V05_MODEL.md §9.3): the tests of test_backup_pair_and_discard.py for features v0.5
removes (inbox discard and purge, discard proposals and reviews carried by a restore), moved here unchanged. The V5
delete commit deletes this file.
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest
import uuid

from bio_ce.control_store import (
    CURATION_CLEANUP_PENDING,
    CURATION_DISCARDED,
    CURATION_PENDING,
    ControlStore,
    control_database_for,
)
from bio_ce.desktop import DesktopMemoryService
from bio_ce.inbox import discard_inbox_items, finish_pending_cleanups
from bio_ce.storage.backup import pair_path
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from tests.integration.test_backup_pair_and_discard import CURATED, INBOX, USER, file_bytes, marker


class DiscardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-discard-")
        self.root = Path(self.temp.name)
        self.database = self.root / "data" / "memories.sqlite3"
        self.store = SQLiteMemoryStore(self.database)
        self.control = ControlStore(control_database_for(self.database))
        self.kept = self.store.add(CURATED, title="Kept curated note", content="The user prefers metric units.",
                                   source=USER)

    def tearDown(self) -> None:
        self.store.close()
        self.control.close()
        self.temp.cleanup()

    def add_inbox(self, mark: str, korean: str = "") -> str:
        first = self.store.add(INBOX, title=f"Inbox {mark}", content=f"Collected text {mark} {korean}".strip(),
                               source=USER)
        # A second revision: the first revision's text must not survive either.
        self.store.revise(INBOX, first.memory_id, expected_revision_id=first.revision_id,
                          title=f"Inbox {mark} v2", content=f"Revised text {mark}v2 {korean}".strip(), source=USER)
        self.control.record(host="codex", connection_id=None, action="create", outcome="created",
                            memory_id=first.memory_id, title=f"Inbox {mark}", detail={"reason": f"user said {mark}"})
        with closing(sqlite3.connect(self.control.path)) as raw:
            raw.execute("INSERT INTO inbox_usage (memory_id, first_seen, hit_count) VALUES (?, '2026-11-01', 1)",
                        (first.memory_id,))
            raw.commit()
        return first.memory_id

    def assert_absent(self, path: Path, *needles: str) -> None:
        data = file_bytes(path)
        for needle in needles:
            self.assertNotIn(needle.encode("utf-8"), data, f"{needle!r} is still in {path.name}")

    def test_discarded_item_is_gone_from_both_files_their_logs_and_a_later_backup(self):
        mark, korean = marker(), "삭제표식" + uuid.uuid4().hex[:8]
        memory_id = self.add_inbox(mark, korean)
        result = discard_inbox_items(self.store, self.control, INBOX, [memory_id])
        self.assertEqual((result.deleted, result.completed), (1, True))
        self.assertEqual(self.control.curation_items(statuses=(CURATION_DISCARDED,))[0]["memory_ids"], [memory_id])
        self.assertEqual(self.store.read(CURATED, self.kept.memory_id).title, "Kept curated note")
        self.assertEqual(self.store.inventory(), [(self.kept.memory_id, CURATED.project, CURATED.namespace)])
        self.assertEqual(Path(f"{self.database}-wal").stat().st_size, 0)
        later = DesktopMemoryService(self.database)
        try:
            backup = later.create_backup(self.root / "after-discard.sqlite3")
        finally:
            later.close()
        self.store.close()
        self.control.close()
        for path in (self.database, control_database_for(self.database), backup, pair_path(backup)):
            self.assert_absent(path, mark, korean)
        self.store = SQLiteMemoryStore(self.database)
        self.control = ControlStore(control_database_for(self.database))
        discard_entry = self.control.recent_activity(limit=1)[0]
        self.assertEqual((discard_entry.action, discard_entry.outcome, discard_entry.title), ("discard", "discarded", None))
        self.assertEqual(discard_entry.detail["count"], 1)

    def test_control_case_a_plain_delete_leaves_the_text_in_the_file(self):
        # Shows that the byte search can see leftovers: without secure_delete and optimize, the text stays.
        mark = marker()
        memory_id = self.add_inbox(mark)
        self.store.close()
        with closing(sqlite3.connect(self.database)) as raw:
            raw.execute("PRAGMA secure_delete = OFF")
            raw.execute("DELETE FROM revisions WHERE memory_id = ?", (memory_id,))
            raw.execute("DELETE FROM memory_fts WHERE memory_id = ?", (memory_id,))
            raw.execute("DELETE FROM memories WHERE memory_id = ?", (memory_id,))
            raw.commit()
            raw.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.assertIn(mark.encode("utf-8"), file_bytes(self.database))
        self.store = SQLiteMemoryStore(self.database)

    def test_a_reader_holding_a_snapshot_delays_completion_until_it_lets_go(self):
        mark = marker()
        memory_id = self.add_inbox(mark)
        reader = sqlite3.connect(self.database, isolation_level=None)
        reader.execute("BEGIN")
        reader.execute("SELECT COUNT(*) FROM memories").fetchone()
        try:
            result = discard_inbox_items(self.store, self.control, INBOX, [memory_id])
            self.assertFalse(result.completed)
            self.assertEqual(len(self.control.curation_items(statuses=(CURATION_CLEANUP_PENDING,))), 1)
            self.assertEqual(self.control.recent_activity(limit=1)[0].outcome, "cleanup-pending")
            self.assertEqual(finish_pending_cleanups(self.store, self.control), 0)
        finally:
            reader.execute("COMMIT")
            reader.close()
        self.assertEqual(finish_pending_cleanups(self.store, self.control), 1)
        self.assertEqual(self.control.curation_items(statuses=(CURATION_CLEANUP_PENDING,)), ())
        self.store.close()
        self.control.close()
        self.assert_absent(self.database, mark)
        self.assert_absent(control_database_for(self.database), mark)
        self.store = SQLiteMemoryStore(self.database)
        self.control = ControlStore(control_database_for(self.database))

    def test_an_interrupted_discard_is_carried_out_on_retry(self):
        mark = marker()
        memory_id = self.add_inbox(mark)
        self.control.open_discard([memory_id])  # the app stopped before the delete ran
        self.assertEqual(finish_pending_cleanups(self.store, self.control), 1)
        self.assertEqual(self.store.inventory(), [(self.kept.memory_id, CURATED.project, CURATED.namespace)])
        self.store.close()
        self.control.close()
        self.assert_absent(self.database, mark)
        self.store = SQLiteMemoryStore(self.database)
        self.control = ControlStore(control_database_for(self.database))

    def test_curated_memories_are_never_physically_deleted(self):
        with self.assertRaises(PermissionError):
            self.store.purge(CURATED, [self.kept.memory_id])
        # An inbox scope cannot reach a curated memory either.
        self.assertEqual(self.store.purge(INBOX, [self.kept.memory_id]).deleted, 0)
        self.assertEqual(self.store.read(CURATED, self.kept.memory_id).title, "Kept curated note")


class BackupPairTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-pair-")
        self.root = Path(self.temp.name)
        self.database = self.root / "data" / "memories.sqlite3"
        self.service = DesktopMemoryService(self.database)
        self.control = ControlStore(control_database_for(self.database))
        self.memory = self.service.add(title="Backed up note", content="A synthetic memory in the backup.",
                                       source_ref="test")

    def tearDown(self) -> None:
        self.service.close()
        self.control.close()
        self.temp.cleanup()

    def test_pending_discards_come_back_with_a_fresh_wait_and_orphaned_reviews_fail(self):
        store = SQLiteMemoryStore(self.database)
        try:
            item = store.add(INBOX, title="Collected", content="An inbox item kept in the backup.", source=USER)
        finally:
            store.close()
        self.control.open_discard([item.memory_id], status=CURATION_PENDING, due_at="2026-01-01T00:00:00Z")
        backup = self.service.create_backup(self.root / "with-inbox.sqlite3")
        for pending in self.control.curation_items():
            self.control.set_curation_status(pending["item_id"], CURATION_DISCARDED)
        later = self.service.add(title="Made after the backup", content="Not in the backup file.", source_ref="t")
        review_id = self.control.enqueue_review(host="codex", connection_id=None, kind="update", title="Edit",
                                                content="Change it.", review_reason="test", memory_id=later.memory_id,
                                                expected_revision_id=later.revision_id)
        report = self.service.restore_backup(backup, control=self.control)
        self.assertEqual((report["discards_restored"], report["reviews_failed"]), (1, 1))
        restored = self.control.curation_items()
        self.assertEqual(restored[0]["memory_ids"], [item.memory_id])
        due = datetime.fromisoformat(restored[0]["due_at"].replace("Z", "+00:00"))
        self.assertGreater(due, datetime.now(timezone.utc) + timedelta(days=6, hours=23))
        self.assertEqual(self.control.review(review_id).status, "failed")
