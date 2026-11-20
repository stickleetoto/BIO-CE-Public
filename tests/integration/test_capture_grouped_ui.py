# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Design R2 §7.3 (last row): waiting candidates of one space on the same topic (overlap 0.6 or more) are one card;
the most detailed one speaks for them (v0.4.4 §9.1). Deciding the card decides them all after the 8-second wait:
the lead as chosen, the others closed as ``duplicate`` (flag ``grouped``) with their text emptied. Undo leaves all
of them waiting."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import tempfile
import unittest
from unittest.mock import patch

from bio_ce.capture.judge import NEW
from bio_ce.control_store import MODE_AUTO_MEMORY
from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.ui.hub.data import SUGGESTIONS
from tests.integration.test_auto_memory_ui import FakeManagedConnections
from tests.integration.test_desktop_ui_redesign import new_root

SHORT = "배포는 금요일에만 하자"
LONG = "배포는 금요일에만 하자, 월요일 배포는 사고가 잦았음"
OTHER = "다크 모드는 별로야"


class CaptureGroupedTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-capture-group-")
        self.paths = AppDataPaths.under(self.temp.name)
        self.service = DesktopMemoryService(self.paths.user_database)
        self.connections = FakeManagedConnections(self.paths.user_database)
        self.control = self.connections.control
        self.control.set_mode(self.connections.grant.connection_id, MODE_AUTO_MEMORY)
        self.root = new_root()
        self.app = BIOCEDesktop(self.root, self.service, self.paths, self.connections)
        self.root.update()
        self.capture = self.service.capture(self.control, self.app.spaces())
        self.general = next(space for space in self.app.spaces() if space.is_general)
        now = datetime.now(timezone.utc)
        self.short = self.submit(SHORT, now, session="s1")
        self.long = self.submit(LONG, now + timedelta(minutes=1), session="s2")
        self.other = self.submit(OTHER, now + timedelta(minutes=2), session="s2")

    def tearDown(self) -> None:
        self.app.tasks.wait(10)
        self.app.editor.load(None)
        self.app.close()
        self.connections.close()
        self.temp.cleanup()

    def submit(self, content: str, now: datetime, *, session: str):
        return self.capture.submit(self.general, title="", content=content, rule_id="R4", host="claude-code",
                                   quote=content, now=now, session_id=session)

    def open_tab(self):
        self.app.open_state(SUGGESTIONS)
        self.root.update()
        return self.app.memories.suggestions

    def test_the_same_topic_is_one_card_led_by_the_most_detailed(self):
        groups = {lead.candidate_id: [o.candidate_id for o in others]
                  for lead, others in self.capture.group(self.control.capture_candidates(status="pending"))}
        self.assertEqual(groups, {self.long.candidate_id: [self.short.candidate_id], self.other.candidate_id: []})
        view = self.open_tab()
        self.assertEqual(set(view.capture_cards), {self.long.candidate_id, self.other.candidate_id})
        self.assertIn("1", view.capture_cards[self.long.candidate_id].group_note.cget("text"))

    def test_deciding_the_card_decides_the_group_after_the_wait(self):
        view = self.open_tab()
        card = view.capture_cards[self.long.candidate_id]
        card.title_var.set("Deploy day")
        with patch.object(self.app, "notify"):
            card.buttons[NEW].command()
            self.root.update()
            self.assertEqual(self.control.capture_candidate(self.short.candidate_id).status, "pending",
                             "nothing changes while it waits")
            self.app.pending.flush()
        self.assertEqual(self.control.capture_candidate(self.long.candidate_id).status, "approved")
        grouped = self.control.capture_candidate(self.short.candidate_id)
        self.assertEqual((grouped.status, grouped.title, grouped.content, grouped.quote), ("duplicate", "", "", ""))
        self.assertIn("grouped", grouped.flags)
        self.assertEqual(self.control.capture_candidate(self.other.candidate_id).status, "pending", "not its group")

    def test_undo_leaves_the_whole_group_waiting(self):
        view = self.open_tab()
        with patch.object(self.app, "notify"):
            view.capture_cards[self.long.candidate_id].buttons[NEW].command()
            self.root.update()
            self.assertTrue(self.app.pending.undo())
        for candidate in (self.long, self.short):
            self.assertEqual(self.control.capture_candidate(candidate.candidate_id).status, "pending")
        self.assertIn(self.long.candidate_id, self.open_tab().capture_cards)


if __name__ == "__main__":
    unittest.main()
