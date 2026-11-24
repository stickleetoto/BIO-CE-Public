# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The app's "Undo what this tool wrote" (LLM-only stage 2; owner approval 2026-11-24, item F), Korean and English:
a period, a preview (what happens, what is skipped and why), one confirmation, the result with "Undo this batch",
and earlier batches. Synthetic data only."""

from __future__ import annotations

import tempfile
import tkinter  # noqa: F401 - the cases below open Tk windows; this import marks the module "ui" (tests/bundles.py)
import unittest
from unittest.mock import patch

from bio_ce.auto_memory import AutoMemoryWriter
from bio_ce.control_store import MODE_AUTO_MEMORY
from bio_ce.core.models import MemoryScope
from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.ui.bulk_revert_dialog import BulkRevertDialog
from bio_ce.ui.i18n import language, set_language, t
from tests.integration.test_auto_memory_ui import FakeManagedConnections
from tests.integration.test_desktop_ui_redesign import new_root

GENERAL = MemoryScope("bio-ce-personal", "default")


class BulkRevertDialogTests(unittest.TestCase):
    def setUp(self) -> None:
        before = language()
        self.addCleanup(set_language, before)
        self.make()

    def make(self) -> None:
        """Fresh data: a memory of the user's that Codex changed, and one Codex made."""
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-bulk-ui-", ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.paths = AppDataPaths.under(temp.name)
        self.service = DesktopMemoryService(self.paths.user_database)
        self.connections = FakeManagedConnections(self.paths.user_database)
        control = self.connections.control
        control.set_mode(self.connections.grant.connection_id, MODE_AUTO_MEMORY)
        self.mine = self.service.add(title="Editor", content="The user edits in helix.", source_ref="t")
        writer = AutoMemoryWriter(self.paths.user_database, control, scope=GENERAL,
                                  connection_id=self.connections.grant.connection_id)
        self.made = writer.create(title="Tabs", content="The user indents with tabs.", category="preference",
                                  confidence="high", evidence="user_stated")["memory_id"]
        current = self.service.read(self.mine.memory_id)
        writer.update(memory_id=self.mine.memory_id, expected_revision_id=current.revision_id, title="Editor",
                      content="The user edits in vim.", change_type="refinement", confidence="high",
                      evidence="user_stated")

    def open(self, code: str):
        set_language(code)
        root = new_root()
        app = BIOCEDesktop(root, self.service, self.paths, self.connections)
        self.addCleanup(lambda: (app.tasks.wait(10), app.close()))
        root.update()
        dialog = BulkRevertDialog(app, app.theme, connection_id=self.connections.grant.connection_id, name="Codex")
        dialog.show(modal=False)
        root.update()
        return app, dialog

    def texts(self, dialog) -> list[str]:
        return [str(label.cget("text")) for label in dialog.list.winfo_children() if hasattr(label, "cget")
                and "text" in label.keys()]

    def test_preview_confirm_result_and_undo_in_both_languages(self):
        for code in ("ko", "en"):
            with self.subTest(language=code):
                if code == "en":
                    self.make()  # the Korean pass reverted and undid its own data
                app, dialog = self.open(code)
                dialog.preview()
                app.root.update()
                shown = "\n".join(self.texts(dialog))
                self.assertIn(t("bulk.will", count=2), shown)
                self.assertIn(f"Tabs — {t('bulk.action.retract')}", shown)
                self.assertIn(f"Editor — {t('bulk.action.revert')}", shown)
                self.assertTrue(dialog.apply_button.enabled)
                self.assertEqual(dialog.apply_button.text, t("bulk.apply", count=2))
                with patch.object(app, "confirm", return_value=True) as asked:
                    dialog.apply()
                asked.assert_called_once()
                app.root.update()
                self.assertEqual(self.service.read(self.mine.memory_id).content, "The user edits in helix.")
                self.assertEqual(str(dialog.status.cget("text")), t("bulk.done", count=2))
                self.assertTrue(dialog.undo_button.enabled)
                dialog.undo_last()
                app.root.update()
                self.assertEqual(self.service.read(self.mine.memory_id).content, "The user edits in vim.")
                self.assertEqual(self.service.read(self.made).content, "The user indents with tabs.")
                self.assertEqual(str(dialog.status.cget("text")), t("bulk.undone", count=2))
                dialog.destroy()

    def test_nothing_changes_without_the_confirmation(self):
        app, dialog = self.open("en")
        dialog.preview()
        with patch.object(app, "confirm", return_value=False):
            dialog.apply()
        self.assertEqual(self.service.read(self.mine.memory_id).content, "The user edits in vim.")
        dialog.destroy()


if __name__ == "__main__":
    unittest.main()
