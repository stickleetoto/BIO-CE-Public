# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The screen for a refused data file (D-127; owner 2026-11-24 item 1), in Korean and English."""

from __future__ import annotations

from pathlib import Path
import tempfile
import tkinter  # noqa: F401 - the cases below open Tk windows; this import marks the module "ui" (tests/bundles.py)
import unittest
from unittest.mock import patch

from bio_ce.storage import sidecars
from bio_ce.storage.sidecars import LeftoverSidecarsError
from bio_ce.ui.dialogs import LeftoverSidecarsDialog
from bio_ce.ui.i18n import language, set_language, t
from bio_ce.ui.theme import Theme
from tests.integration.test_desktop_ui_redesign import new_root


class LeftoverSidecarsDialogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.before = language()
        self.addCleanup(set_language, self.before)
        self.database = Path(tempfile.gettempdir()) / "data" / "memories.sqlite3"

    def open(self, root, reason=sidecars.NOT_WRITTEN_HERE) -> LeftoverSidecarsDialog:
        dialog = LeftoverSidecarsDialog(root, Theme(root), LeftoverSidecarsError(self.database, reason))
        dialog.show(modal=False)
        root.update()
        self.addCleanup(lambda: dialog.winfo_exists() and dialog.destroy())
        return dialog

    def test_the_copy_comes_first_then_three_choices_each_with_its_result(self):
        for code in ("ko", "en"):
            with self.subTest(language=code):
                set_language(code)
                root = new_root()
                self.addCleanup(root.destroy)
                dialog = self.open(root)
                kinds = [kind for kind, _label in dialog.labels]
                self.assertEqual(kinds, ["why", "first", "then", "choice", "result", "choice", "result",
                                         "choice", "result", "folder"])
                self.assertTrue(dialog.winfo_viewable())
                self.assertEqual(dialog.close_button.text, t("common.close"))
                self.assertEqual(dialog.folder_button.text, t("app.sidecars.open_folder"))
                with patch("os.startfile", create=True) as started:
                    dialog.folder_button.invoke() if dialog.armed else dialog.open_folder()
                started.assert_called_once_with(str(self.database.parent))

    def test_it_shows_at_start_while_the_main_window_is_still_hidden(self):
        root = new_root()
        self.addCleanup(root.destroy)
        root.withdraw()
        dialog = self.open(root, sidecars.FILE_CHANGED)
        self.assertTrue(dialog.winfo_viewable(), "not hidden with its withdrawn main window")


if __name__ == "__main__":
    unittest.main()
