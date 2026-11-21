# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Design R2 D18 on the Connections screen (owner 2026-11-21):

- the connect dialog says Auto memory (Curated) starts on, what is saved, what still waits, and how to go back;
- a tool connected before keeps its settings; once, the screen says new connections start in Auto memory and how
  to switch this one; the next time the screen opens it is gone;
- the message after connecting says whether Auto memory is on."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

from bio_ce.connections import ConnectionResult
from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from tests.integration.test_auto_memory_ui import FakeManagedConnections
from tests.integration.test_desktop_ui_redesign import new_root


class ConnectAutoMemoryUiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-d18-ui-")
        self.paths = AppDataPaths.under(self.temp.name)
        self.service = DesktopMemoryService(self.paths.user_database)
        self.connections = FakeManagedConnections(self.paths.user_database)  # Codex connected before, Read only
        self.root = new_root()
        with patch.dict(os.environ, {"BIO_CE_UI_LANGUAGE": "ko"}):
            self.app = BIOCEDesktop(self.root, self.service, self.paths, self.connections)
        self.root.update()

    def tearDown(self) -> None:
        self.app.tasks.wait(10)
        self.app.editor.load(None)
        self.app.close()
        self.connections.close()
        self.temp.cleanup()

    def test_the_connect_dialog_says_auto_memory_starts_on(self):
        self.app.show_page("connections")
        with patch.object(self.app, "confirm", return_value=False) as asked:
            self.app.connections.connect_host("codex")
        points = " ".join(asked.call_args.kwargs["points"])
        self.assertIn("자동 기억이 켜진 채로 시작합니다(바로 저장)", points)
        self.assertIn("모든 삭제 요청은 검토를 기다리고", points)
        self.assertIn("읽기 전용이나 일시 중지로 바꿀 수 있습니다", points)
        self.assertNotIn("꺼진 채로", points)

    def test_a_tool_connected_before_keeps_its_mode_and_the_notice_shows_once(self):
        page = self.app.connections
        self.app.show_page("connections")
        self.root.update()
        self.assertEqual(self.connections.grant.mode, "read_only", "never changed for the user")
        self.assertEqual(page.curated_notice_hosts, ("codex",), "the v0.2 Claude Code entry has no settings")
        self.assertTrue(page.curated_notice.winfo_manager())
        self.assertIn("Codex", page.curated_notice_text.cget("text"))
        self.assertIn("바로 저장", page.curated_notice_text.cget("text"))
        self.assertTrue(self.connections.control.notice_shown(page.CURATED_NOTICE))
        page.close_curated_notice()
        self.assertFalse(page.curated_notice.winfo_manager())
        page.curated_notice_hosts = ()  # as on the next start of the app
        self.assertEqual(page.show_curated_notice(self.app.host_statuses(refresh=True)), (), "once")
        self.assertFalse(page.curated_notice.winfo_manager())

    def test_no_notice_when_the_tool_is_already_in_auto_memory_and_curated(self):
        self.connections.control.set_mode(self.connections.grant.connection_id, "auto_memory")
        self.app.show_page("connections")
        self.root.update()
        self.assertEqual(self.app.connections.curated_notice_hosts, ())
        self.assertFalse(self.connections.control.notice_shown(self.app.connections.CURATED_NOTICE),
                         "kept for a later change")

    def test_the_message_after_connecting_says_whether_auto_memory_is_on(self):
        page = self.app.connections
        for auto, expected in ((True, "자동 기억이 켜져 있습니다"), (False, "읽기 전용으로 연결했습니다")):
            with self.subTest(auto=auto), patch.object(self.app, "notify") as told:
                page._connected("codex", ConnectionResult("codex", True, False, None, None, auto))
                self.assertIn(expected, told.call_args.args[1])


if __name__ == "__main__":
    unittest.main()
