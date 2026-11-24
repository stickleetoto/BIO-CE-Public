# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v0.5 V3 (owner 2026-11-24; BIO_CE_V05_MODEL.md §5, M7, M7b, M8, M15, A3, A4; data_safety): the one-time
migration of what waited outside the memories never drops anything silently.

- Every item is in the export file, and a backup that is never pruned exists, before anything changes.
- "To memories": inbox items become memories of the same space (same id, revisions, author); a waiting create
  becomes a memory; a waiting update is applied only on the revision it was made for; retraction requests and
  proposals are not carried out; capture candidates go to the file only (closed, their text erased).
- "Clear all": inbox items become retracted memories (restorable); the rest is closed.
- Items kept for an earlier undo (".inbox.kept") are never touched, in either choice.
- A migration can be undone; everything stays recoverable.
Synthetic data only.
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from bio_ce import migration
from bio_ce.authorship import author_of
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import MemoryNotFoundError, MemoryScope, SourceProvenance
from bio_ce.desktop import DesktopMemoryService
from bio_ce.inbox import inbox_scope, kept_scope
from bio_ce.storage.backup import automatic_backups, prune_automatic_backups

GENERAL = MemoryScope("bio-ce-personal", "default")
INBOX = inbox_scope(GENERAL)
AI = SourceProvenance("ai-auto-memory", "codex:conn_test",
                      {"host": "codex", "author": {"kind": "ai", "host": "codex", "connection_id": "conn_test"}})


class _Fixture(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-v3-migration-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.database = self.root / "data" / "memories.sqlite3"
        self.service = DesktopMemoryService(self.database)
        self.addCleanup(self.service.close)
        self.control = ControlStore(control_database_for(self.database))
        self.addCleanup(self.control.close)
        store = self.service._store
        self.inbox_item = store.add(INBOX, title="Theme", content="The user may like dark themes.", source=AI)
        # An item kept for an earlier "To memories" undo, and the memory that refers to it.
        source_item = store.add(INBOX, title="Ramen", content="The user likes miso ramen.", source=AI)
        self.control.inbox_seen(source_item.memory_id)
        self.kept_memory = self.service.move_inbox(self.control, source_item.memory_id, title="Ramen",
                                                   content="The user likes miso ramen.")
        self.kept_before = self.kept_rows()
        self.base = self.service.add(title="Deploy", content="The user deploys on Fridays.", source_ref="t")
        self.stale_base = self.service.add(title="Editor", content="The user edits in vim.", source_ref="t")
        changed = self.service.revise(self.stale_base, title="Editor", content="The user edits in helix.",
                                      source_ref="t")
        meta = {"project": GENERAL.project, "namespace": GENERAL.namespace, "author": AI.metadata["author"]}
        self.create_id = self.control.enqueue_review(
            host="codex", connection_id="conn_test", kind="create", title="Tea", content="The user drinks green tea.",
            review_reason="inferred", metadata=meta)
        self.update_id = self.control.enqueue_review(
            host="codex", connection_id="conn_test", kind="update", title="Deploy",
            content="The user deploys on Thursdays.", review_reason="inferred", memory_id=self.base.memory_id,
            expected_revision_id=self.base.revision_id, metadata=meta)
        self.stale_id = self.control.enqueue_review(
            host="codex", connection_id="conn_test", kind="update", title="Editor", content="The user edits in emacs.",
            review_reason="inferred", memory_id=self.stale_base.memory_id,
            expected_revision_id=self.stale_base.revision_id, metadata=meta)
        self.retract_id = self.control.enqueue_review(
            host="codex", connection_id="conn_test", kind="retract", title="Deploy", content=None,
            review_reason="retraction always needs the user's approval", memory_id=self.base.memory_id,
            expected_revision_id=self.base.revision_id, metadata=meta)
        self.changed_editor = changed
        due = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
        self.control.propose_discard([self.inbox_item.memory_id], due_at=due)
        self.control.add_capture_candidate(
            flags=[], created_at="2026-11-20T00:00:00Z", host="claude", rule_id="R1", category="preference",
            title="Morning walks", content="The user walks every morning.", quote="I walk every morning",
            signature="sig-1", status="pending")
        self.export_folder = self.root / "exports"

    def kept_rows(self) -> list[tuple]:
        with closing(sqlite3.connect(self.database)) as raw:
            return raw.execute(
                "SELECT m.memory_id, m.project, m.namespace, m.current_revision_id, r.title, r.content "
                "FROM memories m JOIN revisions r ON r.revision_id = m.current_revision_id "
                "WHERE m.namespace LIKE '%.inbox.kept' ORDER BY m.memory_id").fetchall()

    def exported(self, outcome) -> list[dict]:
        return json.loads(outcome.export_path.read_text(encoding="utf-8"))["items"]


class InventoryTests(_Fixture):
    def test_counts(self):
        counts = migration.inventory(self.service._store, self.control).counts
        self.assertEqual(counts, {"inbox": 1, "reviews": 4, "proposals": 1, "candidates": 1})


class ToMemoriesTests(_Fixture):
    def test_everything_is_exported_and_backed_up_first(self):
        outcome = migration.to_memories(self.service, self.control, self.export_folder)
        kinds = sorted(item["kind"] for item in self.exported(outcome))
        self.assertEqual(kinds, sorted(["inbox", "kept_original", "review_create", "review_update", "review_update",
                                        "review_retract", "discard_proposal", "capture_candidate"]))
        self.assertTrue(outcome.backup.name.startswith("auto-before-migration-"))
        self.assertTrue(outcome.backup.is_file())

    def test_what_becomes_a_memory_and_what_does_not(self):
        outcome = migration.to_memories(self.service, self.control, self.export_folder)
        store = self.service._store
        moved = store.read(GENERAL, self.inbox_item.memory_id)
        self.assertEqual(moved.revision_id, self.inbox_item.revision_id, "same revision")
        self.assertEqual(author_of(moved)["kind"], "ai", "the author stays")
        self.assertEqual(store.read(GENERAL, self.base.memory_id).content, "The user deploys on Thursdays.",
                         "an update on its own revision is applied")
        self.assertEqual(store.read(GENERAL, self.stale_base.memory_id).content, "The user edits in helix.",
                         "an update on an older revision is not")
        self.assertEqual([item["review_id"] for item in outcome.not_applied], [self.stale_id])
        self.assertIn("The user drinks green tea.", {r.content for r in store.list_current(GENERAL, limit=50)})
        self.assertNotIn("The user walks every morning.", {r.content for r in store.list_current(GENERAL, limit=50)},
                         "a capture candidate is never made a memory")
        self.assertEqual(self.control.review(self.retract_id).status, "rejected", "the retraction is not carried out")
        with closing(sqlite3.connect(self.control.path)) as raw:
            self.assertEqual(raw.execute("SELECT status, title, content, quote FROM capture_candidates").fetchone(),
                             ("expired", "", "", ""))
        self.assertEqual(self.control.curation_items(), (), "no discard waits")
        self.assertEqual(self.kept_rows(), self.kept_before, "kept items untouched")

    def test_undo_takes_it_back_and_everything_stays_recoverable(self):
        outcome = migration.to_memories(self.service, self.control, self.export_folder)
        result = migration.undo(self.service, self.control, outcome.batch_id)
        store = self.service._store
        with self.assertRaises(MemoryNotFoundError):
            store.read(GENERAL, self.inbox_item.memory_id)
        self.assertEqual(store.read(GENERAL, self.base.memory_id).content, "The user deploys on Fridays.")
        back = self.service.restore_retracted(self.inbox_item.memory_id)
        self.assertEqual(back.content, "The user may like dark themes.")
        self.assertEqual(result["skipped"], [])
        self.assertEqual(self.kept_rows(), self.kept_before)


class ClearAllTests(_Fixture):
    def test_inbox_items_become_retracted_memories_that_can_come_back(self):
        outcome = migration.clear_all(self.service, self.control, self.export_folder)
        self.assertIn("inbox", {item["kind"] for item in self.exported(outcome)})
        with self.assertRaises(MemoryNotFoundError):
            self.service._store.read(GENERAL, self.inbox_item.memory_id)
        back = self.service.restore_retracted(self.inbox_item.memory_id)
        self.assertEqual(back.content, "The user may like dark themes.")
        self.assertEqual(self.service._store.read(GENERAL, self.base.memory_id).content,
                         "The user deploys on Fridays.", "no waiting change is applied")
        self.assertEqual(self.control.reviews(), ())
        self.assertEqual(self.kept_rows(), self.kept_before, "kept items untouched")
        kept_memory = self.service._store.read(GENERAL, self.kept_memory.memory_id)
        self.assertTrue(kept_memory)


class BackupTests(_Fixture):
    def test_the_migration_backup_is_never_pruned(self):
        outcome = migration.to_memories(self.service, self.control, self.export_folder)
        for _ in range(3):
            self.service.automatic_backup("before-move", control=self.control)
        prune_automatic_backups(outcome.backup.parent, 1)
        self.assertTrue(outcome.backup.is_file())
        self.assertNotIn(outcome.backup, automatic_backups(outcome.backup.parent))

    def test_later_changes_nothing(self):
        before = migration.inventory(self.service._store, self.control).counts
        self.assertIsNone(self.control.migration_state())
        self.assertEqual(migration.inventory(self.service._store, self.control).counts, before)


if __name__ == "__main__":
    unittest.main()
