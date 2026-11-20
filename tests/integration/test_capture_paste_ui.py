# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Design R2 §8.2 in the app (stage C6): "Pasted conversation" on the import screen puts memory candidates in
Suggestions; without speaker lines it asks whether the text is all the user's first."""

from __future__ import annotations

import tempfile
import unittest
from unittest.mock import patch

from bio_ce.control_store import MODE_AUTO_MEMORY
from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.ui.i18n import set_language
from tests.integration.test_auto_memory_ui import FakeManagedConnections
from tests.tk_support import new_tk_root

CONVERSATION = "You said:\n다크 모드는 별로야\nChatGPT said:\nNoted.\n"


class PasteUiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-paste-ui-")
        self.paths = AppDataPaths.under(self.temp.name)
        self.service = DesktopMemoryService(self.paths.user_database)
        self.connections = FakeManagedConnections(self.paths.user_database)
        self.control = self.connections.control
        self.control.set_mode(self.connections.grant.connection_id, MODE_AUTO_MEMORY)
        self.root = new_tk_root()
        self.app = BIOCEDesktop(self.root, self.service, self.paths, self.connections)
        self.root.after_cancel(self.app._maintenance_after)
        set_language("ko")
        self.app.show_page("import")
        self.page = self.app.importer
        self.page.refresh()
        self.page.choose_destination("general")
        self.page.source.set("conversation")

    def tearDown(self) -> None:
        self.app.tasks.wait(10)
        self.app.editor.load(None)
        self.app.close()
        self.connections.close()
        self.temp.cleanup()

    def test_a_pasted_conversation_puts_candidates_in_suggestions(self):
        self.page.set_text(CONVERSATION)
        with patch.object(self.app, "notify") as told:
            self.page.start_preview()
        self.assertEqual([c.content for c in self.control.capture_candidates(status="pending")], ["다크 모드는 별로야"])
        self.assertIn("1개", told.call_args.args[1])
        self.assertEqual(self.service.list(limit=10), (), "no memory and no inbox item: only a candidate")

    def test_without_speaker_lines_it_asks_first(self):
        self.page.set_text("다크 모드는 별로야\n탭은 안 씀")
        with patch.object(self.app, "confirm", return_value=False), patch.object(self.app, "notify") as told:
            self.assertEqual(self.page.paste_conversation(), 0)
        self.assertIn("내가 쓴 부분만", told.call_args.args[1])
        self.assertEqual(self.control.capture_candidates(status="pending"), [])
        with patch.object(self.app, "confirm", return_value=True), patch.object(self.app, "notify"):
            self.assertEqual(self.page.paste_conversation(), 2)


if __name__ == "__main__":
    unittest.main()
