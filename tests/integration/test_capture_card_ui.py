# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Design R2 §7.3a B on screen (owner Q2 and Q5, 2026-11-20): the card of a candidate found in a conversation.

- the top similar memory is open with "A similar memory exists" when it reaches the related line; the rest fold;
- below the line everything folds behind "Show n similar memories";
- buttons Already there · Update this memory · Save as new, the main one from the card view;
- the radio picks which memory the first two mean; the user's edits go into the judgement;
- every judgement from the card says ``judged_by`` = ``user``; the card writes nothing."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import tempfile
import tkinter as tk
import unittest

from bio_ce.capture.judge import NEW, USER, card_view
from bio_ce.capture.match import EXISTS, UPDATE
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import SourceProvenance
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from bio_ce.ui.hub.captured import CaptureCard
from bio_ce.ui.i18n import set_language
from bio_ce.ui.theme import Theme
from tests.tk_support import new_tk_root

SOURCE = SourceProvenance("user-entered", "test")


@dataclass
class Candidate:
    title: str
    content: str
    quote: str = "그건 매일 아침 보리차야"
    host: str = "claude"
    said_at: str = "2026-11-20T09:00:00Z"
    space_id: str = "general"
    rule_id: str = "R4"


class CaptureCardUiTests(unittest.TestCase):
    def setUp(self) -> None:
        set_language("ko")
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-card-")
        path = Path(self.temp.name) / "data" / "memories.sqlite3"
        self.store = SQLiteMemoryStore(path)
        self.control = ControlStore(control_database_for(path))
        self.space = self.control.spaces()[0]
        self.tea = self.store.add(self.space.curated, title="Tea", content="The user drinks barley tea every morning.",
                                  source=SOURCE)
        self.green = self.store.add(self.space.curated, title="Green tea",
                                    content="The user drinks green tea at the office.", source=SOURCE)
        self.root = new_tk_root()
        self.theme = Theme(self.root)
        self.judged = []

    def tearDown(self) -> None:
        self.root.destroy()
        self.store.close()
        self.control.close()
        self.temp.cleanup()

    def card(self, content: str, title: str = "Tea habit") -> CaptureCard:
        view = card_view(self.store, self.space, title, content)
        card = CaptureCard(self.root, self.theme, Candidate(title, content), view, space_name="일반",
                           on_judge=self.judged.append)
        card.pack(fill="x")
        self.root.update()
        return card

    def test_the_top_one_is_open_and_the_rest_fold(self):
        card = self.card("Every morning the user has a cup of barley tea before work.")
        self.assertIsNotNone(card.band)
        self.assertTrue(card.band.winfo_ismapped())
        self.assertIn(self.tea.memory_id, card.rows)
        self.assertTrue(card.rows[self.tea.memory_id].winfo_ismapped())
        folded = [memory_id for memory_id in card.rows if memory_id != self.tea.memory_id]
        self.assertTrue(folded, "the other similar memory is there, folded")
        self.assertFalse(card.rows[folded[0]].winfo_ismapped())
        self.assertIn("더 보기", card.more.text)
        self.assertTrue(card.toggle_more())
        self.root.update()
        self.assertTrue(card.rows[folded[0]].winfo_ismapped())
        self.assertFalse(card.toggle_more())
        self.assertEqual(card.buttons[UPDATE].variant, "primary")
        self.assertEqual(card.buttons[NEW].variant, "secondary")

    def test_below_the_line_everything_folds_and_new_is_the_main_button(self):
        card = self.card("The user buys barley tea bags online.")  # overlap 0.38 and 0.18
        self.assertIsNone(card.band)
        self.assertTrue(all(not row.winfo_ismapped() for row in card.rows.values()))
        self.assertIn("보기", card.more.text)
        self.assertEqual(card.buttons[NEW].variant, "primary")

    def test_the_buttons_say_what_the_user_chose_and_that_the_user_judged(self):
        card = self.card("Every morning the user has a cup of barley tea before work.")
        self.assertEqual([card.buttons[kind].text for kind in (EXISTS, UPDATE, NEW)],
                         ["이미 있음", "이 기억 고치기", "새 기억으로"])
        card.buttons[EXISTS].command()
        card.text.set("The user drinks barley tea every morning before work.")
        card.buttons[UPDATE].command()
        card.target.set(self.green.memory_id)
        card.buttons[UPDATE].command()
        card.buttons[NEW].command()
        self.assertEqual([(j.kind, j.judged_by, j.memory_id) for j in self.judged],
                         [(EXISTS, USER, self.tea.memory_id), (UPDATE, USER, self.tea.memory_id),
                          (UPDATE, USER, self.green.memory_id), (NEW, USER, None)])
        self.assertEqual(self.judged[1].content, "The user drinks barley tea every morning before work.")
        self.assertEqual(self.judged[1].revision_id, self.tea.revision_id)
        self.assertEqual({tuple(j.flags()) for j in self.judged}, {("judged_by_user",)})

    def test_with_nothing_similar_only_new_works(self):
        card = self.card("The user deploys the web app on Fridays.", title="Deploys")
        self.assertFalse(card.buttons[EXISTS].enabled)
        self.assertFalse(card.buttons[UPDATE].enabled)
        self.assertIsNone(card.judge(EXISTS))
        card.buttons[NEW].command()
        self.assertEqual((self.judged[0].kind, self.judged[0].title), (NEW, "Deploys"))

    def test_the_host_is_named_as_on_every_screen_never_as_stored(self):
        """Self screen check 2026-11-21: the card said "claude-code" (the stored value, R2 §11.1)."""
        view = card_view(self.store, self.space, "Deploys", "The user deploys on Fridays.")
        for stored, shown in (("claude-code", "Claude Code"), ("codex", "Codex"), ("web-paste", "붙여넣은 대화"),
                              ("something-else", None)):
            card = CaptureCard(self.root, self.theme, Candidate("Deploys", "x", host=stored), view, space_name="일반",
                               on_judge=self.judged.append)
            line = card.head_line.cget("text")
            self.assertNotIn(stored, line)
            if shown:
                self.assertIn(shown, line)
            card.destroy()

    def test_an_update_found_by_the_quick_check_is_open_with_update_as_the_main_button(self):
        card = self.card("The user drinks barley tea every morning and stopped coffee in 2025.")
        self.assertTrue(card.band.winfo_ismapped())
        self.assertEqual(card.target.get(), self.tea.memory_id)
        self.assertEqual(card.buttons[UPDATE].variant, "primary")


if __name__ == "__main__":
    unittest.main()
