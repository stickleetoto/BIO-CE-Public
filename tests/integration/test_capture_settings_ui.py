# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Design R2 §3.3 and §7.2 in Settings: the "Capture" card says the daily limit and how long candidates wait, lists
the excluded folders (by their last name) with Add and Remove, and the dashboard's "expired this week" line opens it
with "Expired candidates' text was erased"."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bio_ce.capture.collector import excluded_folders
from bio_ce.control_store import MODE_AUTO_MEMORY
from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.ui.i18n import set_language
from tests.integration.test_auto_memory_ui import FakeManagedConnections
from tests.tk_support import new_tk_root


class CaptureSettingsUiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-capture-settings-")
        self.paths = AppDataPaths.under(str(Path(self.temp.name) / "app"))
        self.service = DesktopMemoryService(self.paths.user_database)
        self.connections = FakeManagedConnections(self.paths.user_database)
        self.control = self.connections.control
        self.control.set_mode(self.connections.grant.connection_id, MODE_AUTO_MEMORY)
        self.root = new_tk_root()
        # Korean from the start: the card's text is set when it is made (as test_sidebar_footer does)
        with patch.dict(os.environ, {"BIO_CE_UI_LANGUAGE": "ko"}):
            self.app = BIOCEDesktop(self.root, self.service, self.paths, self.connections)
        self.addCleanup(set_language, "en")
        self.root.after_cancel(self.app._maintenance_after)
        self.settings = self.app.pages["settings"]
        self.app.show_page("settings")
        self.settings.refresh()
        self.root.update()

    def tearDown(self) -> None:
        self.app.tasks.wait(30)
        self.app.editor.load(None)
        self.app.close()
        self.connections.close()
        self.temp.cleanup()

    def texts(self, widget) -> str:
        found = []

        def walk(node):
            try:
                found.append(str(node.cget("text")))
            except Exception:  # noqa: BLE001 - frames have no text
                pass
            for child in node.winfo_children():
                walk(child)
        walk(widget)
        return "\n".join(found)

    def test_the_card_says_the_limit_and_the_days(self):
        text = self.texts(self.settings.capture_card)
        self.assertIn("하루 최대 10개", text)
        self.assertIn("14일", text)
        self.assertIn("제외한 폴더가 없습니다", text)

    def test_add_and_remove_an_excluded_folder(self):
        with patch.object(self.app, "ask_folder", return_value=r"C:\work\secret-project"):
            self.settings.exclude_capture_folder()
        self.root.update()
        ((key, label),) = excluded_folders(self.control)
        self.assertEqual(label, "secret-project")
        self.assertIn("secret-project", self.texts(self.settings.capture_card))
        self.settings.include_capture_folder(key)
        self.root.update()
        self.assertEqual(excluded_folders(self.control), [])
        self.assertIn("제외한 폴더가 없습니다", self.texts(self.settings.capture_card))

    def test_the_expired_line_opens_the_card_with_the_note(self):
        general = next(space for space in self.app.spaces() if space.space_id == "general")
        capture = self.service.capture(self.control, self.app.spaces())
        capture.submit(general, title="", content="다크 모드는 별로야", rule_id="R3", host="claude-code",
                       now=datetime.now(timezone.utc) - timedelta(days=15))
        capture.expire()
        self.app.show_page("dashboard")
        self.app.dashboard.show_capture()
        self.root.update()
        self.app.dashboard.expired_line.invoke()
        self.root.update()
        self.assertIs(self.app.current, self.settings)
        self.assertTrue(self.settings.capture_note.winfo_manager(), "the note is shown")
        self.assertIn("만료된 후보는 내용이 지워졌습니다", self.settings.capture_note.cget("text"))


if __name__ == "__main__":
    unittest.main()
