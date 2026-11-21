# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Design R2 §7.4 / §7.3a B in the app (owner 2-B, 2026-11-21): candidates found in conversations are cards in the
Suggestions tab, and their three buttons really decide.

- the card is in the tab, and the tab's count includes it;
- every button waits 8 seconds with Undo, like a delete: nothing is written while it waits, the card is hidden;
- Save as new writes one memory (judged_by user) when the wait ends; Update this memory revises the chosen memory
  and Undo leaves everything as it was; Already there writes no memory."""

from __future__ import annotations

from datetime import datetime, timezone
import tempfile
import unittest
from unittest.mock import patch

from bio_ce.capture.match import EXISTS, UPDATE
from bio_ce.capture.judge import NEW
from bio_ce.control_store import MODE_AUTO_MEMORY
from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.ui.hub.data import SUGGESTIONS
from tests.integration.test_auto_memory_ui import FakeManagedConnections
from tests.integration.test_desktop_ui_redesign import new_root


class CaptureSuggestionsUiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-capture-ui-")
        self.paths = AppDataPaths.under(self.temp.name)
        self.service = DesktopMemoryService(self.paths.user_database)
        self.tea = self.service.add(title="Tea", content="The user drinks barley tea every morning.", source_ref="test")
        self.connections = FakeManagedConnections(self.paths.user_database)
        self.control = self.connections.control
        self.control.set_mode(self.connections.grant.connection_id, MODE_AUTO_MEMORY)
        self.root = new_root()
        self.app = BIOCEDesktop(self.root, self.service, self.paths, self.connections)
        self.root.update()
        self.capture = self.service.capture(self.control, self.app.spaces())
        self.general = next(space for space in self.app.spaces() if space.is_general)

    def tearDown(self) -> None:
        self.app.tasks.wait(10)
        self.app.editor.load(None)
        self.app.close()
        self.connections.close()
        self.temp.cleanup()

    def submit(self, content: str):
        return self.capture.submit(self.general, title="Tea habit", content=content, rule_id="R4",
                                   host="claude-code", quote=content, now=datetime.now(timezone.utc))

    def open_tab(self):
        self.app.open_check("capture")  # D-110: a chip of "To check" (was the Suggestions tab)
        self.root.update()
        self.settle()
        return self.app.memories.suggestions

    def settle(self) -> None:
        """dev7: the cards are prepared off the Tk thread; wait until they are drawn."""
        self.app.tasks.wait(10)
        self.root.update()

    def titles(self) -> list[str]:
        return [item.title for item in self.service._store.list_current(self.general.curated, limit=100)]

    def test_the_card_is_in_the_tab_and_counted(self):
        candidate = self.submit("Every morning the user has a cup of barley tea before work.")
        view = self.open_tab()
        self.assertIn(candidate.candidate_id, view.capture_cards)
        self.assertGreaterEqual(self.app.memories.counts[SUGGESTIONS], 1)
        card = view.capture_cards[candidate.candidate_id]
        self.assertEqual(card.target.get(), self.tea.memory_id)

    def test_an_empty_title_says_it_is_made_from_the_text(self):
        """Self screen check 2026-11-21: a candidate found in a conversation has no title, and its field was an
        empty bar with no word on it."""
        untitled = self.capture.submit(self.general, title="", content="The user deploys only on Fridays.",
                                       rule_id="R4", host="claude-code", now=datetime.now(timezone.utc))
        titled = self.submit("Every morning the user has a cup of barley tea before work.")
        view = self.open_tab()
        self.assertTrue(view.capture_cards[untitled.candidate_id].title_hint.winfo_manager())
        self.assertIn("text", view.capture_cards[untitled.candidate_id].title_hint.cget("text"))
        self.assertFalse(view.capture_cards[titled.candidate_id].title_hint.winfo_manager())

    def test_save_as_new_waits_then_writes_one_memory_judged_by_the_user(self):
        candidate = self.submit("The user deploys only on Fridays.")
        view = self.open_tab()
        card = view.capture_cards[candidate.candidate_id]
        card.title_var.set("Deploy day")
        with patch.object(self.app, "notify"):
            card.buttons[NEW].command()
            self.root.update()
            self.settle()
            self.assertNotIn(candidate.candidate_id, self.app.memories.suggestions.capture_cards, "hidden")
            self.assertNotIn("Deploy day", self.titles(), "nothing written while it waits")
            self.app.pending.flush()
        self.assertEqual(self.titles().count("Deploy day"), 1)
        decided = self.control.capture_candidate(candidate.candidate_id)
        self.assertEqual(decided.status, "approved")
        self.assertIn("judged_by_user", decided.flags)

    def test_update_this_memory_then_undo_changes_nothing(self):
        candidate = self.submit("Every morning the user has a cup of barley tea before work.")
        card = self.open_tab().capture_cards[candidate.candidate_id]
        card.text.set("The user drinks barley tea every morning before work.")
        with patch.object(self.app, "notify"):
            card.buttons[UPDATE].command()
            self.assertTrue(self.app.pending.undo())
        self.root.update()
        self.settle()
        self.assertEqual(self.service._store.read(self.general.curated, self.tea.memory_id).revision_id,
                         self.tea.revision_id)
        self.assertEqual(self.control.capture_candidate(candidate.candidate_id).status, "pending")
        self.assertIn(candidate.candidate_id, self.app.memories.suggestions.capture_cards, "the card is back")

    def test_update_this_memory_revises_it_when_the_wait_ends(self):
        candidate = self.submit("Every morning the user has a cup of barley tea before work.")
        card = self.open_tab().capture_cards[candidate.candidate_id]
        card.text.set("The user drinks barley tea every morning before work.")
        with patch.object(self.app, "notify"):
            card.buttons[UPDATE].command()
            self.app.pending.flush()
        current = self.service._store.read(self.general.curated, self.tea.memory_id)
        self.assertEqual(current.content, "The user drinks barley tea every morning before work.")
        self.assertEqual(current.source.metadata["judged_by"], "user")

    def test_already_there_writes_no_memory(self):
        candidate = self.submit("Every morning the user has a cup of barley tea before work.")
        card = self.open_tab().capture_cards[candidate.candidate_id]
        before = self.titles()
        with patch.object(self.app, "notify"):
            card.buttons[EXISTS].command()
            self.app.pending.flush()
        self.assertEqual(self.titles(), before)
        self.assertEqual(self.control.capture_candidate(candidate.candidate_id).status, "duplicate")


if __name__ == "__main__":
    unittest.main()
