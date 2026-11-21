# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Design R2 §7.3 (last row): waiting candidates of one space on the same topic (overlap 0.6 or more) are one card;
the most detailed one is chosen at first (v0.4.4 §9.1). Owner 2026-11-21 (D-103): the card shows every one of them
in full, with how many days each has left, and the user chooses which to save. Deciding decides only the chosen one,
after the 8-second wait; the others keep waiting, as the next card. Undo leaves all of them waiting."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import tempfile
import unittest
from unittest.mock import patch

from bio_ce.capture.judge import NEW
from bio_ce.control_store import MODE_AUTO_MEMORY
from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.ui.hub.captured import days_left
from tests.integration.test_auto_memory_ui import FakeManagedConnections
from tests.integration.test_desktop_ui_redesign import new_root

SHORT = "배포는 금요일에만 하자"
LONG = "배포는 금요일에만 하자, 월요일 배포는 사고가 잦았음"
OTHER = "다크 모드는 별로야"


def _labels(widget):
    for child in widget.winfo_children():
        if child.winfo_class() == "Label":
            yield child
        yield from _labels(child)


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
        self.app.open_check("capture")  # D-110: a chip of "To check" (was the Suggestions tab)
        self.root.update()
        self.app.tasks.wait(10)  # dev7: the cards are prepared off the Tk thread
        self.root.update()
        return self.app.memories.suggestions

    def test_the_same_topic_is_one_card_led_by_the_most_detailed(self):
        groups = {lead.candidate_id: [o.candidate_id for o in others]
                  for lead, others in self.capture.group(self.control.capture_candidates(status="pending"))}
        self.assertEqual(groups, {self.long.candidate_id: [self.short.candidate_id], self.other.candidate_id: []})
        view = self.open_tab()
        self.assertEqual(set(view.capture_cards), {self.long.candidate_id, self.other.candidate_id})
        self.assertIn("2", view.capture_cards[self.long.candidate_id].group_note.cget("text"),
                      "D-103: the note counts every candidate on the card")

    def test_the_card_shows_every_one_with_its_days_left(self):
        card = self.open_tab().capture_cards[self.long.candidate_id]
        self.assertEqual(set(card.member_rows), {self.long.candidate_id, self.short.candidate_id})
        shown = [label.cget("text") for row in card.member_rows.values() for label in _labels(row)]
        self.assertIn(SHORT, shown, "in full, not shortened")
        self.assertIn(LONG, shown)
        self.assertIn("Erased in 14 days if not decided", " ".join(shown), "the one made now: 14 days")
        self.assertEqual(card.expires_note.cget("text"),
                         f"Erased in {days_left(self.long.expires_at)} days if not decided")
        self.assertIn("2", card.group_note.cget("text"))

    def test_days_left_round_up_and_stay_at_least_one(self):
        now = datetime(2026, 11, 21, 9, 0, tzinfo=timezone.utc)
        self.assertEqual(days_left("2026-12-05T09:00:00Z", now), 14)
        self.assertEqual(days_left("2026-12-05T08:59:00Z", now), 14)
        self.assertEqual(days_left("2026-11-21T09:30:00Z", now), 1, "the last day")
        self.assertEqual(days_left("2026-11-21T08:00:00Z", now), 1, "expiry runs at the next pass")
        self.assertIsNone(days_left(None, now))

    def test_deciding_the_card_decides_only_the_chosen_one(self):
        """D-103 (owner 2026-11-21): the earlier "the others are closed as grouped" lost what they said."""
        view = self.open_tab()
        card = view.capture_cards[self.long.candidate_id]
        card.title_var.set("Deploy day")
        with patch.object(self.app, "notify"):
            card.buttons[NEW].command()
            self.root.update()
            self.app.pending.flush()
        self.assertEqual(self.control.capture_candidate(self.long.candidate_id).status, "approved")
        kept = self.control.capture_candidate(self.short.candidate_id)
        self.assertEqual((kept.status, kept.content), ("pending", SHORT), "not decided with it")
        self.assertEqual(self.control.capture_candidate(self.other.candidate_id).status, "pending", "not its group")
        self.assertIn(self.short.candidate_id, self.open_tab().capture_cards, "the next card")

    def test_the_user_may_choose_another_one_of_the_card(self):
        card = self.open_tab().capture_cards[self.long.candidate_id]
        card.choose(self.short.candidate_id)
        self.assertEqual((card.chosen.candidate_id, card.text.get().strip()), (self.short.candidate_id, SHORT))
        with patch.object(self.app, "notify"):
            card.buttons[NEW].command()
            self.root.update()
            self.app.pending.flush()
        self.assertEqual(self.control.capture_candidate(self.short.candidate_id).status, "approved")
        self.assertEqual(self.control.capture_candidate(self.long.candidate_id).status, "pending")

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
