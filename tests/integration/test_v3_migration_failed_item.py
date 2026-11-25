# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""D-114 (owner 2026-11-25; data_safety): the v0.5 migration when moving one inbox item fails.

The migration does not use the app's inbox move (``move_inbox``): it changes an item's stage with
``SQLiteMemoryStore.leave_inbox``, one transaction per item. A failure is injected at the second of three items (the
error D-114 showed). Pinned here, as it is today:

- the migration stops with the error: it is not marked done, and the app's question opens again;
- the item that failed and the items after it are still in the inbox, whole;
- the item before it is a memory and is recorded for the migration's undo;
- the backup and the export file with every item were made first;
- running it again moves the rest; nothing is lost and nothing is "done" before it really is.
Synthetic data only.
"""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

from bio_ce import migration
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.desktop import DesktopMemoryService
from bio_ce.inbox import inbox_scope, kept_scope

GENERAL = MemoryScope("bio-ce-personal", "default")
INBOX = inbox_scope(GENERAL)
AI = SourceProvenance("ai-auto-memory", "codex:conn_test",
                      {"host": "codex", "author": {"kind": "ai", "host": "codex", "connection_id": "conn_test"}})
TEXTS = ("The user may like dark themes.", "The user likes miso ramen.", "The user walks every morning.")


class FailedItemTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-migration-fail-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.database = self.root / "data" / "memories.sqlite3"
        self.service = DesktopMemoryService(self.database)
        self.addCleanup(self.service.close)
        self.control = ControlStore(control_database_for(self.database))
        self.addCleanup(self.control.close)
        self.store = self.service._store
        self.items = [self.store.add(INBOX, title=f"Item {number}", content=text, source=AI)
                      for number, text in enumerate(TEXTS, start=1)]
        self.folder = self.root / "exports"

    def in_inbox(self) -> dict[str, str]:
        return {revision.memory_id: revision.revision_id for revision in self.store.list_current(INBOX, limit=50)}

    def memories(self) -> set[str]:
        return {revision.memory_id for revision in self.store.list_current(GENERAL, limit=50)}

    def fail_at_second(self):
        real = self.store.leave_inbox
        calls = {"n": 0}

        def leave(inbox, curated, memory_ids):
            calls["n"] += 1
            if calls["n"] == 2:
                error = sqlite3.DatabaseError("database disk image is malformed")
                error.sqlite_errorcode, error.sqlite_errorname = 11, "SQLITE_CORRUPT"
                raise error
            return real(inbox, curated, memory_ids)

        return mock.patch.object(self.store, "leave_inbox", side_effect=leave)

    def test_a_failed_item_stops_the_migration_and_nothing_is_lost_or_called_done(self):
        order = [memory_id for memory_id, _scope in migration.inventory(self.store, self.control).inbox]
        with self.fail_at_second():
            with self.assertRaises(sqlite3.DatabaseError):
                migration.to_memories(self.service, self.control, self.folder)
        first, failed, later = order
        original = {item.memory_id: item.revision_id for item in self.items}
        self.assertIsNone(self.control.migration_state(), "the migration is not done")
        self.assertEqual(self.in_inbox(), {failed: original[failed], later: original[later]})
        self.assertEqual(self.memories(), {first})
        self.assertEqual(self.store.read(GENERAL, first).revision_id, original[first])
        (export,) = list(self.folder.glob("*.json"))
        exported = {row["memory_id"] for row in json.loads(export.read_text(encoding="utf-8"))["items"]}
        self.assertEqual(exported, set(original), "every item was exported before anything changed")
        counts = self.service.migration_counts(self.control)
        self.assertEqual(counts["inbox"], 2, "the question opens again for what is left")
        # Run again without the failure: the rest becomes memories; the first one stays as it is.
        outcome = migration.to_memories(self.service, self.control, self.folder)
        self.assertEqual({row["memory_id"] for row in outcome.made}, {failed, later})
        self.assertEqual(self.in_inbox(), {})
        self.assertEqual(self.memories(), set(original))
        self.assertEqual(self.control.migration_state()["batch_id"], outcome.batch_id)
        for memory_id, revision_id in original.items():
            current = self.store.read(GENERAL, memory_id)
            self.assertEqual(current.revision_id, revision_id)

    def test_an_item_that_left_the_inbox_meanwhile_is_listed_and_counted(self):
        """Owner 2026-11-25: before, such an item was skipped without a word. Here another window moves the second
        item to its kept area after the migration counted it (while the backup is made)."""
        order = [memory_id for memory_id, _scope in migration.inventory(self.store, self.control).inbox]
        first, gone, later = order
        real = self.service.automatic_backup

        def backup_then_it_leaves(*args, **options):
            made = real(*args, **options)
            self.store.move(INBOX, kept_scope(INBOX), [gone])
            return made

        with mock.patch.object(self.service, "automatic_backup", side_effect=backup_then_it_leaves):
            outcome = migration.to_memories(self.service, self.control, self.folder)
        self.assertEqual({row["memory_id"] for row in outcome.made}, {first, later})
        self.assertEqual(outcome.not_applied, [{"memory_id": gone, "kind": "inbox", "why": "not_in_inbox",
                                                "now": kept_scope(INBOX).namespace}])
        self.assertEqual(self.memories(), {first, later})
        self.assertEqual(self.store.read(kept_scope(INBOX), gone).content, TEXTS[order.index(gone)])  # untouched
        rows = {row["memory_id"]: row for row in
                json.loads(outcome.export_path.read_text(encoding="utf-8"))["items"]}
        self.assertEqual(set(rows), set(order), "the file names every counted item")
        self.assertEqual(rows[gone], {"kind": "inbox", "memory_id": gone, "space": rows[first]["space"],
                                      "gone": True})  # it left before the file was written: named, without text
        self.assertEqual(rows[later]["content"], TEXTS[order.index(later)])

    def test_an_item_that_did_not_move_is_listed_as_not_moved(self):
        """It cannot happen with the store as it is (the count is the rows changed); if it ever does, the item is
        named and stays where it was, and the question opens again because it is still in the inbox."""
        order = [memory_id for memory_id, _scope in migration.inventory(self.store, self.control).inbox]
        stuck = order[1]
        real = self.store.leave_inbox

        def leave(inbox, curated, memory_ids):
            return 0 if list(memory_ids) == [stuck] else real(inbox, curated, memory_ids)

        with mock.patch.object(self.store, "leave_inbox", side_effect=leave):
            outcome = migration.to_memories(self.service, self.control, self.folder)
        self.assertEqual(outcome.not_applied, [{"memory_id": stuck, "kind": "inbox", "why": "not_moved",
                                                "now": INBOX.namespace}])
        self.assertEqual(set(self.in_inbox()), {stuck})
        self.assertEqual(self.service.migration_counts(self.control)["inbox"], 1)

    def test_the_dialog_says_the_error_and_not_done(self):
        """The app's dialog (its text logic only: no window is needed for what it says)."""
        from bio_ce.ui import migration_dialog

        shown = {}
        dialog = migration_dialog.MigrationDialog.__new__(migration_dialog.MigrationDialog)
        dialog.control, dialog.folder, dialog.outcome = self.control, self.folder, None
        dialog.result_label = mock.Mock(configure=lambda **options: shown.update(options))
        dialog.memories_button = dialog.clear_button = dialog.later_button = mock.Mock()
        with self.fail_at_second():
            dialog._run(self.service.migrate_to_memories)
        self.assertIsNone(dialog.outcome)
        self.assertIn("malformed", shown["text"])
        dialog.memories_button.set_enabled.assert_not_called()  # the choices stay available; nothing says "done"


if __name__ == "__main__":
    unittest.main()
