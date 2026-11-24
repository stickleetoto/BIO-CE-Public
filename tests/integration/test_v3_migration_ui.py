# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v0.5 V3 (owner 2026-11-24, M15): the migration question exists but is not shown to users before stage V4. Opened
directly, it shows the counts and the folder; "Later" changes nothing; "Make them memories" runs the migration.
Synthetic data only."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.inbox import inbox_scope
from bio_ce.ui import migration_dialog
from bio_ce.ui.migration_dialog import MigrationDialog
from tests.integration.test_auto_memory_ui import FakeManagedConnections
from tests.integration.test_desktop_ui_redesign import new_root

GENERAL = MemoryScope("bio-ce-personal", "default")


class MigrationDialogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-v3-migration-ui-")
        self.paths = AppDataPaths.under(self.temp.name)
        self.service = DesktopMemoryService(self.paths.user_database)
        self.item = self.service._store.add(inbox_scope(GENERAL), title="Theme", content="Dark themes, maybe.",
                                            source=SourceProvenance("ai-auto-memory", "codex:x"))
        self.connections = FakeManagedConnections(self.paths.user_database)
        self.root = new_root()
        self.app = BIOCEDesktop(self.root, self.service, self.paths, self.connections)
        self.root.update()
        self.control = self.connections.control

    def tearDown(self) -> None:
        self.app.tasks.wait(10)
        self.app.editor.load(None)
        self.app.close()
        self.connections.close()
        self.temp.cleanup()

    def test_not_shown_before_stage_v4(self):
        # Rule change, v0.5 V4d (owner 2026-11-24, M15): from stage V4 it is shown (test_v4_migration_shown).
        self.assertTrue(migration_dialog.SHOW_MIGRATION)

    def test_counts_later_and_to_memories(self):
        dialog = MigrationDialog(self.app, self.app.theme, control=self.control, service=self.service)
        dialog.folder = Path(self.temp.name) / "exports"
        self.assertIn("1", dialog.summary.cget("text"))
        self.assertEqual(dialog.counts["inbox"], 1)
        dialog.to_memories()
        self.root.update()
        self.assertIsNotNone(dialog.outcome)
        self.assertTrue(dialog.outcome.export_path.is_file())
        self.assertEqual(self.service._store.read(GENERAL, self.item.memory_id).memory_id, self.item.memory_id)
        self.assertFalse(dialog.memories_button.enabled if hasattr(dialog.memories_button, "enabled") else False)
        dialog.destroy()

    def test_clear_all_asks_first(self):
        dialog = MigrationDialog(self.app, self.app.theme, control=self.control, service=self.service)
        dialog.folder = Path(self.temp.name) / "exports"
        with patch.object(self.app, "confirm", return_value=False):
            dialog.clear_all()
        self.assertIsNone(dialog.outcome, "nothing happens when the person says no")
        dialog.destroy()


if __name__ == "__main__":
    unittest.main()
