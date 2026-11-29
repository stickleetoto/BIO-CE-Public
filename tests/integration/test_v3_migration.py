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
from tests import legacy_v04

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
        # v0.5 V5: what waits here is what an earlier version left, written with the SQL the removed code used
        # (tests.legacy_v04): the move, the review items, the discard proposal and the capture candidate.
        legacy_v04.inbox_seen(self.control, source_item.memory_id)
        self.kept_memory = legacy_v04.move_inbox(self.service, self.control, source_item.memory_id, title="Ramen",
                                                 content="The user likes miso ramen.")
        self.kept_before = self.kept_rows()
        self.base = self.service.add(title="Deploy", content="The user deploys on Fridays.", source_ref="t")
        self.stale_base = self.service.add(title="Editor", content="The user edits in vim.", source_ref="t")
        changed = self.service.revise(self.stale_base, title="Editor", content="The user edits in helix.",
                                      source_ref="t")
        meta = {"project": GENERAL.project, "namespace": GENERAL.namespace, "author": AI.metadata["author"]}
        self.create_id = legacy_v04.enqueue_review(
            self.control, host="codex", connection_id="conn_test", kind="create", title="Tea",
            content="The user drinks green tea.", review_reason="inferred", metadata=meta)
        self.update_id = legacy_v04.enqueue_review(
            self.control, host="codex", connection_id="conn_test", kind="update", title="Deploy",
            content="The user deploys on Thursdays.", review_reason="inferred", memory_id=self.base.memory_id,
            expected_revision_id=self.base.revision_id, metadata=meta)
        self.stale_id = legacy_v04.enqueue_review(
            self.control, host="codex", connection_id="conn_test", kind="update", title="Editor",
            content="The user edits in emacs.", review_reason="inferred", memory_id=self.stale_base.memory_id,
            expected_revision_id=self.stale_base.revision_id, metadata=meta)
        self.retract_id = legacy_v04.enqueue_review(
            self.control, host="codex", connection_id="conn_test", kind="retract", title="Deploy", content=None,
            review_reason="retraction always needs the user's approval", memory_id=self.base.memory_id,
            expected_revision_id=self.base.revision_id, metadata=meta)
        self.changed_editor = changed
        due = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
        legacy_v04.propose_discard(self.control, [self.inbox_item.memory_id], due_at=due)
        legacy_v04.add_capture_candidate(
            self.control, flags=[], created_at="2026-11-20T00:00:00Z", host="claude", rule_id="R1", category="preference",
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
    def test_an_old_item_without_an_author_becomes_a_memory_read_as_unknown_and_its_rows_stay(self):
        # v0.5 V5: the guarantee of the removed InboxMoveTests (test_revision_authors) for the one move left, the
        # migration's "To memories": an item written before authors were recorded is never given one, and its
        # revision rows are not rewritten.
        plain = SourceProvenance("ai-auto-memory", "codex:old", {"host": "codex"})  # v0.4.4: no author
        item = self.service._store.add(INBOX, title="Coffee", content="The user drinks coffee black.", source=plain)

        def rows() -> list[tuple]:
            with closing(sqlite3.connect(self.database)) as raw:
                return raw.execute("SELECT revision_id, revision_number, title, content, source_type, source_ref, "
                                   "source_metadata_json FROM revisions WHERE memory_id = ? ORDER BY revision_number",
                                   (item.memory_id,)).fetchall()

        before = rows()
        migration.to_memories(self.service, self.control, self.export_folder)
        moved = self.service._store.read(GENERAL, item.memory_id)
        self.assertEqual(author_of(moved)["kind"], "unknown")
        self.assertEqual(rows(), before, "the item's revisions are as they were")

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


class NoExpiryBeforeMigrationTests(_Fixture):
    """v0.5 V5 (owner 2026-11-28): test_inbox_expiry_off went with the inbox code; its guarantee stays here. Nothing an
    earlier version left in the inbox leaves it before the migration question: not old, unused items, not a discard
    that fell due long ago. Only the capture candidates' text still goes after their 14 days (M8)."""

    def test_old_items_and_due_discards_stay_through_the_daily_pass(self):
        store = self.service._store
        old = store.add(INBOX, title="Old", content="An inbox item nobody used for 100 days.", source=AI,
                        recorded_at=(datetime.now(timezone.utc) - timedelta(days=100)).isoformat())
        legacy_v04.propose_discard(self.control, [old.memory_id],
                                   due_at=(datetime.now(timezone.utc) - timedelta(days=30)).isoformat())
        before = migration.inventory(store, self.control)
        # What the app's daily pass does now (BIOCEDesktop.inbox_maintenance): the clean-ups the person chose, and
        # the candidates' 14 days.
        self.service.finish_cleanups(self.control)
        self.service.expire_old_candidates(self.control)
        after = migration.inventory(store, self.control)
        self.assertEqual(after.inbox, before.inbox)
        self.assertEqual(store.read(INBOX, old.memory_id).revision_id, old.revision_id)
        self.assertEqual(after.discards, before.discards, "a due discard is never carried out")
        self.assertIn(old.memory_id, after.discards[-1]["memory_ids"])

    def test_a_candidate_loses_its_text_after_its_14_days_and_a_fresh_one_waits(self):
        now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
        legacy_v04.add_capture_candidate(
            self.control, flags=[], created_at="2026-12-01T00:00:00Z", expires_at="2026-12-15T00:00:00Z",
            host="claude", rule_id="R1", category="preference", title="Expired walk",
            content="The user walks at night. kmexpired01", quote="I walk at night", signature="sig-old",
            status="pending")
        legacy_v04.add_capture_candidate(
            self.control, flags=[], created_at="2026-12-19T00:00:00Z", expires_at="2027-01-02T00:00:00Z",
            host="claude", rule_id="R1", category="preference", title="Fresh walk",
            content="The user walks at noon.", quote="I walk at noon", signature="sig-new", status="pending")
        self.assertEqual(migration.expire_candidates(self.control, now=now), 1)
        waiting = {row.title for row in self.control.capture_candidates(status="pending")}
        self.assertEqual(waiting, {"Morning walks", "Fresh walk"})  # the fixture's own one has no expiry
        (gone,) = self.control.capture_candidates(status="expired")
        self.assertEqual((gone.title, gone.content, gone.quote), ("", "", ""))
        self.control.checkpoint()
        with closing(sqlite3.connect(control_database_for(self.database))) as raw:
            dump = "\n".join(raw.iterdump())
        self.assertNotIn("kmexpired01", dump)


if __name__ == "__main__":
    unittest.main()
