# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""V5 split (move only; BIO_CE_V05_MODEL.md §9.3): the test of test_import_ui.py for a feature v0.5 removes (the review
list and its badge after an import and its undo), moved here unchanged with a copy of the class's set-up and helpers.
The V5 delete commit deletes this file.
"""

from __future__ import annotations

import tempfile
import unittest
from unittest.mock import patch

from bio_ce.control_store import MODE_AUTO_MEMORY
from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.ui.hub.data import REVIEWS
from tests.integration.test_auto_memory_ui import FakeManagedConnections
from tests.integration.test_desktop_ui_redesign import new_root
from tests.integration.test_import_ui import GENERAL


class ImportUiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-import-ui-")
        self.paths = AppDataPaths.under(self.temp.name)
        self.service = DesktopMemoryService(self.paths.user_database)
        self.connections = FakeManagedConnections(self.paths.user_database)
        self.control = self.connections.control
        self.control.set_mode(self.connections.grant.connection_id, MODE_AUTO_MEMORY)
        self.root = new_root()
        self.app = BIOCEDesktop(self.root, self.service, self.paths, self.connections)
        self.root.update()
        self.app.show_page("import")
        self.page = self.app.importer
        self.root.update()

    def tearDown(self) -> None:
        self.app.tasks.wait(10)
        self.app.editor.load(None)
        self.app.close()
        self.connections.close()
        self.temp.cleanup()

    def imported(self, scope) -> list:
        """v0.5 V4c: the current memories an import made in ``scope`` (imports no longer go to the inbox)."""
        return [revision for revision in self.service._store.list_current(scope, limit=50)
                if revision.source.metadata.get("batch_id")]

    def preview(self) -> None:
        self.page.start_preview()
        self.app.tasks.wait(30)
        self.root.update()

    def test_the_review_list_follows_an_import_and_its_undo(self):
        """GUI check (2026-11-16): after Undo import closed its reviews, Connections still listed 3 while the
        sidebar badge said 1; the page was never told the reviews changed. (v0.4.4: the reviews and their badge
        are on the memory screen.)"""
        self.service.add(title="Coffee", content="The user drinks two cups of coffee every morning before work.",
                         source_ref="test")
        reviews = self.app.memories.reviews

        def shown() -> tuple[int, int]:
            self.app.open_state(REVIEWS)
            self.root.update()
            return len(reviews.review_cards), self.app.nav["memories"].badge_count

        self.assertEqual(shown(), (0, 0))
        self.app.show_page("import")
        # Rule change, v0.5 V4c (BIO_CE_V05_MODEL.md §3, M9): an import makes no review; a different fact on the same
        # topic is a memory, and one that may conflict is not imported. The list and its badge stay at zero, and the
        # undo retracts the memory.
        self.page.set_text("[2025-01-02] - The user drinks green tea every morning instead of coffee before work.")
        self.page.choose_destination("general")
        self.preview()
        with patch.object(self.app, "confirm", return_value=True):
            self.page.do_import()
            self.app.tasks.wait(30)
        self.root.update()
        self.assertEqual(shown(), (0, 0))
        self.assertEqual(len(self.imported(GENERAL)), 1)
        self.app.show_page("import")
        batch = self.control.import_batches()[0]["batch_id"]
        with patch.object(self.app, "confirm", return_value=True):
            self.page.undo_batch(batch)
        self.assertEqual(shown(), (0, 0))
        self.assertEqual(self.imported(GENERAL), [])
