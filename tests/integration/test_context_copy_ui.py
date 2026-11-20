# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Design R2 §8.1 in the app: the "Copy my context" dialog (spaces, length, preview, what was left out) and the
toolbar buttons on the memory screen and the dashboard."""

from __future__ import annotations

from datetime import datetime, timezone
import tempfile
import unittest
from unittest.mock import patch

from bio_ce.context_copy import NORMAL, SHORT, build_copy_text
from bio_ce.control_store import MODE_AUTO_MEMORY
from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.ui.dialogs import ContextCopyDialog
from bio_ce.ui.i18n import set_language
from tests.integration.test_auto_memory_ui import FakeManagedConnections
from tests.integration.test_desktop_ui_redesign import new_root

LONG = "word " * 200  # 1,000 characters and no sentence end: over 40% of the short length, can't be cut


class ContextCopyUiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-copy-ui-")
        self.paths = AppDataPaths.under(self.temp.name)
        self.service = DesktopMemoryService(self.paths.user_database)
        self.service.add(title="Units", content="Prefers metric units.", source_ref="test")
        self.service.add(title="Long note", content=LONG.strip(), source_ref="test")
        self.connections = FakeManagedConnections(self.paths.user_database)
        self.control = self.connections.control
        self.control.set_mode(self.connections.grant.connection_id, MODE_AUTO_MEMORY)
        self.control.set_personal_enabled(True)
        self.service.use_space(PERSONAL_SPACE.curated)
        self.service.add(title="Clinic", content="The user's clinic is on Elm Street.", source_ref="test")
        self.service.use_space(self.control.space("general").curated)
        self.root = new_root()
        self.app = BIOCEDesktop(self.root, self.service, self.paths, self.connections)
        set_language("ko")  # after the app, which sets the language it was saved with
        self.root.update()

    def tearDown(self) -> None:
        self.app.tasks.wait(10)
        self.app.editor.load(None)
        self.app.close()
        self.connections.close()
        self.temp.cleanup()

    def dialog(self) -> ContextCopyDialog:
        return ContextCopyDialog(
            self.root, self.app.theme, spaces=self.app.spaces(), current="general",
            build=lambda spaces, budget: self.service.copy_text(spaces, budget=budget, language="ko"))

    def test_defaults_general_and_normal_and_the_preview_is_the_copied_text(self):
        dialog = self.dialog()
        try:
            self.assertTrue(dialog.space_vars["general"].get())
            self.assertFalse(dialog.space_vars["personal"].get(), "Personal is never ticked at first")
            self.assertEqual(dialog.amount.get(), "normal")
            self.assertEqual(dialog.budget(), NORMAL)
            general = [space for space in self.app.spaces() if space.space_id == "general"]
            expected = build_copy_text(self.service._store, general, budget=NORMAL, language="ko")
            self.assertEqual(dialog.view.get().rstrip("\n"), expected.text)
            self.assertIn("아래는 사용자가 BIO CE에서 승인한 기억입니다.", dialog.view.get())
            self.assertIn("Prefers metric units.", dialog.view.get())
            self.assertNotIn("Clinic", dialog.view.get())
            self.assertIn("기억 2개", dialog.summary.cget("text"))
        finally:
            dialog.destroy()

    def test_personal_says_where_it_goes_each_time_it_is_ticked(self):
        dialog = self.dialog()
        try:
            for _ in range(2):
                dialog.space_vars["personal"].set(True)
                self.root.update()
                self.assertTrue(dialog.personal_warning.winfo_manager(), "packed under Personal")
                self.assertIn("Clinic", dialog.view.get())
                dialog.space_vars["personal"].set(False)
                self.root.update()
                self.assertFalse(dialog.personal_warning.winfo_manager())
                self.assertNotIn("Clinic", dialog.view.get())
        finally:
            dialog.destroy()

    def test_short_leaves_the_long_memory_out_and_says_how_many(self):
        dialog = self.dialog()
        try:
            self.assertEqual(dialog.left_out.cget("text"), "")
            dialog.amount.set("short")
            dialog.refresh()
            self.assertEqual(dialog.budget(), SHORT)
            self.assertIn("1개 제외(분량·유효 기간)", dialog.left_out.cget("text"))
            self.assertNotIn("Long note", dialog.view.get())
            self.assertLessEqual(len(dialog.view.get().rstrip("\n")), SHORT)
            dialog.amount.set("all")
            dialog.refresh()
            self.assertIsNone(dialog.budget())
            self.assertIn("Long note", dialog.view.get())
            self.assertEqual(dialog.left_out.cget("text"), "")
        finally:
            dialog.destroy()

    def test_nothing_chosen_can_not_be_copied(self):
        dialog = self.dialog()
        try:
            dialog.space_vars["general"].set(False)
            self.root.update()
            self.assertEqual(dialog.view.get().strip(), "")
            self.assertIn("공간을 하나 이상", dialog.summary.cget("text"))
            self.assertFalse(dialog.copy_button.enabled)
            dialog._copy()
            self.assertIsNone(dialog.result)
        finally:
            dialog.destroy()

    def test_copy_puts_exactly_the_text_on_the_clipboard_and_builds_it_again_first(self):
        built = []

        def ask(dialog):
            original = dialog.build
            dialog.build = lambda spaces, budget: built.append(budget) or original(spaces, budget)
            dialog._copy()
            return dialog.result

        with patch.object(ContextCopyDialog, "ask", ask), patch.object(self.app, "notify") as told:
            copied = self.app.copy_context()
        self.assertEqual(built, [NORMAL], "built again at Copy: the secret check runs just before the text leaves")
        self.assertEqual(self.root.clipboard_get(), copied.text)
        self.assertIn("Prefers metric units.", copied.text)
        self.assertEqual(told.call_args.args[0], "success")
        self.assertIn("2개", told.call_args.args[1])

    def test_closing_copies_nothing(self):
        self.root.clipboard_clear()
        self.root.clipboard_append("before")
        with patch.object(ContextCopyDialog, "ask", lambda dialog: None):
            self.assertIsNone(self.app.copy_context())
        self.assertEqual(self.root.clipboard_get(), "before")

    def test_the_memory_screen_and_the_dashboard_have_the_button(self):
        for button in (self.app.memories.copy_context_button, self.app.dashboard.copy_context_button):
            self.assertIn(button.text, ("맥락 복사…", "Copy context…"))  # built in the app's saved language
            self.assertEqual(button.command, self.app.copy_context)
        with patch.object(ContextCopyDialog, "ask", lambda dialog: None) as _:
            self.assertIsNone(self.app.dashboard.copy_context_button.command())


if __name__ == "__main__":
    unittest.main()
