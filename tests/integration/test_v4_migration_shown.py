# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v0.5 V4d (owner 2026-11-24, M15; BIO_CE_V05_MODEL.md §5.2): from this build the migration question opens when the
app starts while old items are left (inbox items, waiting reviews, suggestions, conversation-capture candidates), and
again at the next start after "Later". With nothing left it does not open. The app's start (run_desktop) asks for it
after the window is shown. Synthetic data only."""

from __future__ import annotations

import inspect
import tempfile
import unittest
from unittest.mock import patch

from bio_ce import desktop
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.inbox import inbox_scope
from bio_ce.ui import migration_dialog
from tests.integration.test_auto_memory_ui import FakeManagedConnections
from tests import legacy_v04
from tests.integration.test_desktop_ui_redesign import new_root

GENERAL = MemoryScope("bio-ce-personal", "default")


class MigrationShownTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-v4-migration-shown-")
        self.paths = AppDataPaths.under(self.temp.name)
        self.service = DesktopMemoryService(self.paths.user_database)
        self.connections = FakeManagedConnections(self.paths.user_database)
        self.root = new_root()
        self.app = BIOCEDesktop(self.root, self.service, self.paths, self.connections)
        self.root.update()

    def tearDown(self) -> None:
        self.app.tasks.wait(10)
        self.app.editor.load(None)
        self.app.close()
        self.connections.close()
        self.temp.cleanup()

    def opened(self) -> list:
        shown = []
        with patch.object(migration_dialog.MigrationDialog, "present", lambda dialog, **_k: shown.append(dialog)):
            result = self.app.offer_migration()
        for dialog in shown:
            dialog.destroy()
        self.assertEqual(bool(result), bool(shown))
        return shown

    def test_shown_from_this_stage(self):
        self.assertTrue(migration_dialog.SHOW_MIGRATION)

    def test_nothing_left_means_no_question(self):
        self.assertEqual(self.opened(), [])

    def test_an_inbox_item_left_opens_it_and_later_asks_again_next_time(self):
        self.service._store.add(inbox_scope(GENERAL), title="Theme", content="Dark themes, maybe.",
                                source=SourceProvenance("ai-auto-memory", "codex:x"))
        (first,) = self.opened()
        self.assertEqual(first.counts["inbox"], 1)
        self.assertEqual(len(self.opened()), 1, "after Later (nothing changed) it opens again")

    def test_a_waiting_review_opens_it(self):
        # v0.5 V5: a review item an earlier version left (tests.legacy_v04)
        legacy_v04.enqueue_review(self.connections.control, host="codex", connection_id=None, kind="create",
                                  title="Tea", content="The user likes tea.", review_reason="inferred")
        (dialog,) = self.opened()
        self.assertEqual(dialog.counts["reviews"], 1)

    def test_the_app_start_asks_for_it(self):
        source = inspect.getsource(desktop.run_desktop)
        self.assertIn("app.offer_migration", source)


if __name__ == "__main__":
    unittest.main()
