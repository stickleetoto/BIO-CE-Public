# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v0.5 (BIO_CE_V05_MODEL.md §5): the migration can be undone from the screen. The owner's check (2026-11-28) found
that only the service could do it. Settings now says what the migration did and offers "Undo the migration…" after
"To memories": a confirmation first, then the memories it made are deleted (restorable) and the ones it changed get
their earlier version back; a memory changed since is left as it is. Synthetic data only."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bio_ce.core.models import MemoryNotFoundError, MemoryScope, SourceProvenance
from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.inbox import inbox_scope
from tests.integration.test_auto_memory_ui import FakeManagedConnections
from tests.integration.test_desktop_ui_redesign import new_root

GENERAL = MemoryScope("bio-ce-personal", "default")
AI = SourceProvenance("ai-auto-memory", "codex:x")


class MigrationUndoUiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-v5-migration-undo-")
        self.paths = AppDataPaths.under(self.temp.name)
        self.service = DesktopMemoryService(self.paths.user_database)
        store = self.service._store
        self.theme_item = store.add(inbox_scope(GENERAL), title="Theme", content="Dark themes, maybe.", source=AI)
        self.tea_item = store.add(inbox_scope(GENERAL), title="Tea", content="The user drinks green tea.", source=AI)
        self.connections = FakeManagedConnections(self.paths.user_database)
        self.control = self.connections.control
        self.root = new_root()
        self.app = BIOCEDesktop(self.root, self.service, self.paths, self.connections)
        self.root.update()
        self.settings = self.app.settings

    def tearDown(self) -> None:
        self.app.tasks.wait(10)
        self.app.editor.load(None)
        self.app.close()
        self.connections.close()
        self.temp.cleanup()

    def show(self) -> None:
        self.app.show_page("settings")
        self.settings.refresh()
        self.root.update()

    def migrate(self, how: str = "to_memories"):
        action = self.service.migrate_to_memories if how == "to_memories" else self.service.migrate_clear_all
        return action(self.control, Path(self.temp.name) / "exports")

    def test_before_a_migration_there_is_nothing_to_undo(self):
        self.show()
        self.assertIn("Nothing was moved", self.settings.migration_state_label.cget("text"))
        self.assertFalse(self.settings.migration_undo_button.winfo_manager())
        self.assertIsNone(self.settings.undo_migration())

    def test_undo_after_to_memories_asks_first_and_takes_back_what_it_made(self):
        outcome = self.migrate()
        self.show()
        text = self.settings.migration_state_label.cget("text")
        self.assertIn("2 became memories", text)
        self.assertIn(str(outcome.export_path), text)
        self.assertTrue(self.settings.migration_undo_button.winfo_manager(), "the undo is offered")
        with patch.object(self.app, "confirm", return_value=False) as asked:
            self.assertIsNone(self.settings.undo_migration())
        self.assertIn("A memory it made is deleted", " ".join(asked.call_args.kwargs["points"]))
        self.assertEqual(self.service._store.read(GENERAL, self.theme_item.memory_id).title, "Theme")  # declined
        # A memory changed after the migration is left as it is and counted.
        tea = self.service.read(self.tea_item.memory_id)
        self.service.revise(tea, title="Tea", content="The user drinks green tea every morning.", source_ref="t")
        with patch.object(self.app, "confirm", return_value=True), patch.object(self.app, "notify") as told:
            result = self.settings.undo_migration()
        self.assertEqual((result["undone"], result["skipped"]), ([self.theme_item.memory_id], [self.tea_item.memory_id]))
        self.assertIn("1 memories went back, 1 changed since", told.call_args.args[1])
        with self.assertRaises(MemoryNotFoundError):
            self.service._store.read(GENERAL, self.theme_item.memory_id)  # deleted, so it can be brought back
        self.assertIn(self.theme_item.memory_id, [r.last.memory_id for r in self.service.retracted()])
        self.assertEqual(self.service.read(self.tea_item.memory_id).content, "The user drinks green tea every morning.")
        self.root.update()
        self.assertIn("Undone", self.settings.migration_state_label.cget("text"))
        self.assertFalse(self.settings.migration_undo_button.winfo_manager(), "it can be undone once")
        self.assertIsNone(self.settings.undo_migration())

    def test_after_clear_all_the_card_points_to_bringing_them_back(self):
        self.migrate("clear_all")
        self.show()
        text = self.settings.migration_state_label.cget("text")
        self.assertIn("everything was cleared", text)
        self.assertIn("bring them back from the Memories page", text)
        self.assertFalse(self.settings.migration_undo_button.winfo_manager())


if __name__ == "__main__":
    unittest.main()
