# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Design R2 D22 on the Connections screen (owner 2026-11-21; replaces the D18 notice of the same day):

- the connect dialog says what connecting sets up and that a failure puts everything back;
- a card's summary is one status line and one button; a failed setup says which step and why;
- a tool connected before keeps its settings; "Switch to automatic" (one button for all of them) sets up the rest;
- the first start with tools found offers "Connect all" with every tool ticked, once;
- the default screen never says hook, skill, or MCP (Korean and English)."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

from bio_ce.connections import HostStatus
from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.host_setup import SetupResult, Step
from tests.integration.test_auto_memory_ui import FakeManagedConnections
from tests.integration.test_desktop_ui_redesign import new_root

BANNED = ("훅", "스킬", "MCP", "hook", "Hook", "skill", "Skill")


def _texts(widget):
    """Every text the user can see in ``widget`` right now (shown widgets only)."""
    for child in widget.winfo_children():
        if not child.winfo_viewable():
            continue
        try:
            text = child.cget("text")
        except Exception:  # noqa: BLE001 - a frame has no text
            text = ""
        if text:
            yield str(text)
        yield from _texts(child)


class _ScreenCase(unittest.TestCase):
    language = "ko"

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-d22-ui-")
        self.paths = AppDataPaths.under(self.temp.name)
        self.service = DesktopMemoryService(self.paths.user_database)
        self.connections = FakeManagedConnections(self.paths.user_database)  # Codex connected before, Read only
        self.root = new_root()
        self.root.geometry("1200x900+0+0")
        with patch.dict(os.environ, {"BIO_CE_UI_LANGUAGE": self.language}):
            self.app = BIOCEDesktop(self.root, self.service, self.paths, self.connections)
        self.root.update()
        self.page = self.app.connections

    def tearDown(self) -> None:
        self.app.tasks.wait(10)
        self.app.editor.load(None)
        self.app.close()
        self.connections.close()
        self.temp.cleanup()

    def show(self) -> None:
        self.app.show_page("connections")
        self.page.refresh()
        for _ in range(4):
            self.root.update()


class ConnectSetupUiTests(_ScreenCase):
    def test_the_connect_dialog_says_what_connecting_sets_up(self):
        self.show()
        with patch.object(self.app, "confirm", return_value=False) as asked:
            self.page.connect_host("claude_desktop")
        points = " ".join(asked.call_args.kwargs["points"])
        self.assertIn("자동 기억이 켜진 채로 시작합니다(바로 저장)", points)
        # Rule change, v0.5 V1 (owner 2026-11-24): no host is rated in the app; the Claude app's lack of session hooks
        # is stated only in Diagnose.
        self.assertNotIn("자동 회상을 지원하지 않아", points)
        self.assertIn("한 단계라도 실패하면 바꾼 것을 모두 되돌립니다", points)
        self.assertEqual(self.connections.calls, [], "nothing changes when the dialog is cancelled")

    def test_connect_runs_the_whole_setup_and_a_failure_says_which_step(self):
        self.show()
        failure = SetupResult("claude_desktop", False, (Step("register", "failed", "locked"),), "register",
                              "the settings file is locked.")
        with patch.object(self.app, "confirm", return_value=True), \
                patch.object(self.connections, "connect_all", return_value=failure) as run, \
                patch.object(self.app, "notify") as told:
            self.page.connect_host("claude_desktop")
            self.app.tasks.wait(10)
            for _ in range(3):
                self.root.update()
        run.assert_called_once_with("claude_desktop", approved=True)
        line = self.page.cards["claude_desktop"].status_line.cget("text")
        self.assertIn("연결하지 못했습니다 (AI 도구에 등록)", line)
        self.assertIn("바꾼 것은 모두 되돌렸습니다", line)
        self.assertEqual(told.call_args.args[0], "error")

    def test_a_card_is_one_status_line_and_one_button(self):
        self.connections.control.set_mode(self.connections.grant.connection_id, "auto_memory")
        self.connections.hooks, self.connections.skill = True, "current"
        self.show()
        card = self.page.cards["codex"]
        self.assertFalse(card.details.opened)
        self.assertEqual(card.status_line.cget("text"), "Codex을(를) 다시 시작하면 연결됩니다.",
                         "no server started since connecting")
        self.assertTrue(card.disconnect_button.winfo_viewable())
        self.assertFalse(card.connect_button.winfo_viewable(), "one button")
        self.assertIs(card.primary, card.disconnect_button)
        self.assertFalse(card.access.winfo_viewable(), "Auto memory, saving and the rest are under Advanced")

    def test_a_card_counts_recalls_missed_while_files_were_busy(self):
        """D-111 (owner 2026-11-22): a recall a hook gave up on (another program held the files) is counted on its
        card for a week; none, no words."""
        from bio_ce import recalls

        self.connections.control.set_mode(self.connections.grant.connection_id, "auto_memory")
        self.show()
        self.assertNotIn("놓침", self.page.cards["codex"].status_line.cget("text"))
        for _ in range(2):
            recalls.note_hook(self.app.paths.user_database.parent, connection_id=self.connections.grant.connection_id,
                              event="user-prompt", session_id="s1", items=0, missed="locked")
        self.page.refresh()
        self.root.update()
        self.assertIn("회상 2번 놓침(7일)", self.page.cards["codex"].status_line.cget("text"))

    def test_an_earlier_connection_keeps_its_settings_until_switched(self):
        self.show()
        self.assertEqual(self.connections.grant.mode, "read_only", "never changed for the user")
        self.assertEqual(self.page.switch_hosts, ("codex",), "the v0.2 Claude Code entry has no settings to switch")
        self.assertTrue(self.page.switch_card.winfo_viewable())
        self.assertIn("자동 아님", self.page.cards["codex"].status_line.cget("text"))
        with patch.object(self.app, "confirm", return_value=True):
            self.page.switch_button.invoke()
            self.app.tasks.wait(10)
            for _ in range(3):
                self.root.update()
        self.assertIn(("connect_all", "codex"), self.connections.calls)
        self.page.refresh()
        self.root.update()
        self.assertEqual(self.page.switch_hosts, ())
        self.assertFalse(self.page.switch_card.winfo_viewable())

    def test_the_first_start_offers_connect_all_once(self):
        self.connections.control.revoke(self.connections.grant.connection_id)  # nothing connected yet
        with patch.object(self.page, "setup_hosts") as set_up, \
                patch.object(self.app, "host_statuses", return_value={
                    "codex": HostStatus("codex", True, False), "claude": HostStatus("claude", True, False),
                    "claude_desktop": HostStatus("claude_desktop", True, False)}), \
                patch.object(self.app, "confirm", return_value=True) as asked:
            chosen = self.app.offer_first_setup()
            self.assertEqual(chosen, ["codex", "claude", "claude_desktop"])
            options = asked.call_args.kwargs["options"]
            self.assertTrue(all(default for _key, _label, default in options), "every tool ticked")
            self.assertEqual(asked.call_args.kwargs["confirm_text"], "모두 연결")
            set_up.assert_called_once_with(["codex", "claude", "claude_desktop"])
            self.assertIsNone(self.app.offer_first_setup(), "asked once")


class KoreanDefaultScreenTests(_ScreenCase):
    language = "ko"

    def test_the_default_screen_never_says_hook_skill_or_mcp(self):
        self.show()
        shown = " ".join(_texts(self.page))
        for word in BANNED:
            self.assertNotIn(word, shown, f"{word!r} on the default screen ({self.language})")
        card = self.page.cards["codex"]
        card.details.set_open(True)  # positive control: Advanced may name them
        self.root.update()
        self.assertTrue(any(word in " ".join(_texts(self.page)) for word in ("MCP", "코드 모드", "code mode")))


class EnglishDefaultScreenTests(KoreanDefaultScreenTests):
    """The same default-screen word check in English."""

    language = "en"


if __name__ == "__main__":
    unittest.main()
