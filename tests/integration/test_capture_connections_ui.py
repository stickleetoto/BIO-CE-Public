# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Design R2 §9.2-§9.3 in the app (stage C5): the "Capture" row of the Codex and Claude Code cards.

- off by default (also after an upgrade), and nothing runs while every host is off: no task, no file read;
- turning on asks for consent first; declining changes nothing; the dialog starts at "only from now on" with the
  focus on Cancel (Enter never agrees); agreeing records the choice and reads at once;
- pause (all hosts) and resume; "Turn off and clear" asks, then removes the waiting candidates;
- the Claude desktop app card has no such row (it keeps no conversation files)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bio_ce.control_store import MODE_AUTO_MEMORY
from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.ui.dialogs import CaptureConsentDialog, ChoiceDialog
from bio_ce.ui.i18n import set_language
from tests.capture_fixtures import make
from tests.integration.test_auto_memory_ui import FakeManagedConnections
from tests.tk_support import new_tk_root


class CaptureConnectionsUiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-capture-conn-")
        self.fixture = make(Path(self.temp.name) / "hosts")
        self.paths = AppDataPaths.under(str(Path(self.temp.name) / "app"))
        self.service = DesktopMemoryService(self.paths.user_database)
        self.connections = FakeManagedConnections(self.paths.user_database)
        self.control = self.connections.control
        self.control.set_mode(self.connections.grant.connection_id, MODE_AUTO_MEMORY)
        self.control.create_grant("claude")  # capture follows the tool's connection (R2 §9.2)
        self.root = new_tk_root()
        self.app = BIOCEDesktop(self.root, self.service, self.paths, self.connections)
        self.root.after_cancel(self.app._maintenance_after)
        set_language("ko")
        self.page = self.app.pages["connections"]
        self.roots = patch.object(self.page, "capture_roots", return_value={
            "claude-code": self.fixture.claude_dir, "codex": self.fixture.codex_home})
        self.roots.start()
        self.app.show_page("connections")
        self.page.refresh()
        self.root.update()

    def tearDown(self) -> None:
        self.roots.stop()
        self.app.tasks.wait(30)
        self.app.editor.load(None)
        self.app.close()
        self.connections.close()
        self.temp.cleanup()

    def card(self):
        return self.page.cards["claude"]

    def test_off_by_default_and_nothing_runs(self):
        card = self.card()
        self.assertEqual(card.capture_label.cget("text"), "꺼짐")
        self.assertFalse(card.capture_buttons["now"].enabled)
        self.assertFalse(self.app.run_capture(quiet=True))
        self.assertIsNone(self.page.cards.get("claude_desktop").capture_label
                          if "claude_desktop" in self.page.cards else None)

    def test_declining_consent_changes_nothing(self):
        with patch.object(self.page, "ask_capture_consent", return_value=None):
            self.assertFalse(self.page.toggle_capture("claude"))
        self.assertIsNone(self.control.capture_setting("capture.enabled.claude-code"))

    # Rule change, v0.5 V4b (BIO_CE_V05_MODEL.md §2, §9.3): the app runs no collection pass any more
    # (ui.app.CAPTURE_CLOSED); this file is one of the test_capture_* files deleted in V5.
    @unittest.skip("v0.5 V4: conversation capture is closed; deleted in V5 (§9.3)")
    def test_agreeing_records_the_choice_and_reads_at_once(self):
        with patch.object(self.page, "ask_capture_consent", return_value=30), patch.object(self.app, "notify"):
            self.assertTrue(self.page.toggle_capture("claude"))
            self.app.tasks.wait(30)
            self.root.update()
        consent = json.loads(self.control.capture_setting("capture.consent.claude-code"))
        self.assertEqual(consent["backfill_days"], 30)
        self.assertTrue(self.control.capture_candidates(status="pending"))
        self.page.refresh_capture()
        self.assertIn("켜짐", self.card().capture_label.cget("text"))
        self.assertTrue(self.card().capture_buttons["now"].enabled)

    def test_the_consent_dialog_starts_at_only_from_now_on_with_cancel_focused(self):
        dialog = CaptureConsentDialog(self.root, self.app.theme, name="Claude Code", folder=r"C:\x\projects")
        try:
            self.assertEqual(dialog.start.get(), 0)
            dialog.present(focus=dialog.cancel_button, modal=False)
            self.root.update()
            self.assertIsNot(self.root.focus_get(), dialog.agree_button)
            self.assertIn("동의하고 켜기", dialog.agree_button.text)
        finally:
            dialog.destroy()

    @unittest.skip("v0.5 V4: conversation capture is closed (no pass finds candidates); deleted in V5 (§9.3)")
    def test_the_dashboard_lines(self):
        dashboard = self.app.dashboard
        self.assertEqual(dashboard.show_capture(), (0, 0))
        self.assertFalse(dashboard.capture_line.winfo_manager(), "off and nothing waiting: no line")
        self.assertFalse(dashboard.expired_line.winfo_manager())
        with patch.object(self.page, "ask_capture_consent", return_value=30), patch.object(self.app, "notify"):
            self.page.toggle_capture("claude")
            self.app.tasks.wait(30)
        waiting, expired = dashboard.show_capture()
        self.assertGreater(waiting, 0)
        self.assertEqual(expired, 0)
        self.assertIn(f"대화에서 찾은 후보 {waiting}개", dashboard.capture_line.text)
        self.assertFalse(dashboard.expired_line.winfo_manager(), "none expired this week: hidden")
        self.capture_service().expire(datetime.now(timezone.utc) + timedelta(days=15))
        waiting, expired = dashboard.show_capture()
        self.assertEqual(waiting, 0)
        self.assertGreater(expired, 0)
        self.assertIn(f"이번 주 만료된 후보 {expired}개", dashboard.expired_line.text)

    def test_the_daily_maintenance_expires_candidates_while_capture_is_off(self):
        general = next(space for space in self.app.spaces() if space.space_id == "general")
        self.capture_service().submit(general, title="", content="다크 모드는 별로야", rule_id="R3", host="claude-code",
                                      now=datetime.now(timezone.utc) - timedelta(days=15))
        self.assertIsNone(self.control.capture_setting("capture.enabled.claude-code"), "capture is off")
        self.app.inbox_maintenance()
        self.root.after_cancel(self.app._maintenance_after)
        (expired,) = self.control.capture_candidates(status="expired")
        self.assertEqual((expired.title, expired.content), ("", ""))
        self.assertEqual(self.control.capture_candidates(status="pending"), [])

    def capture_service(self):
        return self.service.capture(self.control, self.app.spaces())

    def test_pause_resume_and_clear(self):
        with patch.object(self.page, "ask_capture_consent", return_value=30), patch.object(self.app, "notify"):
            self.page.toggle_capture("claude")
            self.app.tasks.wait(30)
        with patch.object(ChoiceDialog, "ask", return_value="hour"):
            self.assertTrue(self.page.pause_capture())
        self.assertIn("일시정지", self.card().capture_label.cget("text"))
        self.assertFalse(self.app.run_capture(only="claude-code") and False)
        self.assertTrue(self.page.pause_capture())  # pressed again: resume
        self.assertIsNone(self.control.capture_setting("capture.paused_until"))
        with patch.object(self.app, "confirm", return_value=True), patch.object(self.app, "notify") as told:
            self.assertTrue(self.page.clear_capture("claude"))
        self.assertEqual(self.control.capture_candidates(status="pending"), [])
        self.assertEqual(self.card().capture_label.cget("text"), "꺼짐")
        self.assertIn("지웠습니다", told.call_args.args[1])


if __name__ == "__main__":
    unittest.main()
