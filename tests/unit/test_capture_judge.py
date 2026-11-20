# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Design R2 §7.3a B (owner Q1-Q5, 2026-11-20): what a capture candidate's card shows, before anything is saved.

- the quick check decides "already there" (no card, judged by ``quick``) and "an update" (that memory first);
- otherwise the user judges: the top one is open from overlap 0.45 ("A similar memory exists"), the rest folded;
  "Update this memory" is the main button from 0.6, and 0.45-0.6 says it may be a different fact;
- only the candidate's own space (memories and its inbox), at most five;
- a one-sided negation is never "already there";
- the judgement says who judged (``judged_by``) for the candidate's flags and the approved memory's metadata;
- nothing is written."""

from __future__ import annotations

from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from bio_ce.capture.judge import (
    NEW,
    QUICK,
    USER,
    Judgement,
    card_view,
    similar_memories,
)
from bio_ce.capture.match import EXISTS, UPDATE
from bio_ce.core.models import SourceProvenance
from bio_ce.inbox import inbox_scope
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

USER_SOURCE = SourceProvenance("user-entered", "test")
TEA = "The user drinks barley tea every morning."


class CaptureJudgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-judge-")
        self.path = Path(self.temp.name) / "data" / "memories.sqlite3"
        self.store = SQLiteMemoryStore(self.path)
        self.control = ControlStore(control_database_for(self.path))
        self.space = self.control.spaces()[0]
        self.work = self.control.create_space("Work")
        self.tea = self.store.add(self.space.curated, title="Tea", content=TEA, source=USER_SOURCE)

    def tearDown(self) -> None:
        self.store.close()
        self.control.close()
        self.temp.cleanup()

    def view(self, content: str, title: str = ""):
        return card_view(self.store, self.space, title, content)

    def test_a_candidate_inside_a_memory_is_already_there_and_needs_no_card(self):
        view = self.view("The user drinks barley tea")
        self.assertFalse(view.needs_card)
        self.assertEqual((view.quick.kind, view.quick.judged_by, view.quick.memory_id),
                         (EXISTS, QUICK, self.tea.memory_id))
        self.assertEqual(view.quick.flags(), ["judged_by_quick"])

    def test_a_memory_inside_the_candidate_is_an_update_shown_first(self):
        view = self.view(TEA.rstrip(".") + " and stopped drinking coffee in 2025.")
        self.assertTrue(view.needs_card)
        self.assertEqual((view.quick.kind, view.quick.judged_by), (UPDATE, QUICK))
        self.assertEqual(view.similar[0].memory_id, self.tea.memory_id)
        self.assertTrue(view.expanded)
        self.assertEqual(view.main, UPDATE)

    def test_said_another_way_the_user_judges_with_the_top_one_open(self):
        view = self.view("Every morning the user has a cup of barley tea before work.")  # overlap 0.81
        self.assertIsNone(view.quick)
        self.assertTrue(view.expanded)
        self.assertEqual(view.main, UPDATE)
        self.assertFalse(view.maybe_different)
        self.assertGreaterEqual(view.similar[0].overlap, 0.6)

    def test_loosely_related_is_open_but_new_is_the_main_button_and_it_may_be_different(self):
        view = self.view("The user drinks green tea every afternoon.")  # overlap 0.571
        self.assertTrue(view.expanded)
        self.assertEqual(view.main, NEW)
        self.assertTrue(view.maybe_different)

    def test_below_the_related_line_everything_stays_folded(self):
        view = self.view("The user brews barley tea at the office.")  # overlap 0.412
        self.assertFalse(view.expanded)
        self.assertEqual(view.main, NEW)
        self.assertFalse(view.maybe_different)
        self.assertTrue(view.needs_card)

    def test_nothing_similar_is_a_new_memory(self):
        view = self.view("The user deploys the web app on Fridays.")
        self.assertFalse(view.expanded)
        self.assertEqual(view.main, NEW)

    def test_a_negation_on_one_side_is_never_already_there(self):
        self.store.add(self.space.curated, title="Coffee", content="사용자는 아침에 커피를 마신다.", source=USER_SOURCE)
        for candidate in ("사용자는 아침에 커피를 안 마신다.", "사용자는 아침에 커피를 마시지 않는다."):
            view = self.view(candidate)
            self.assertTrue(view.needs_card, candidate)
            self.assertIsNone(view.quick, candidate)

    def test_only_its_own_space_and_its_inbox_at_most_five(self):
        self.store.add(self.work.curated, title="Tea at work", content="The user drinks barley tea every morning at work.",
                       source=USER_SOURCE)
        inbox = self.store.add(inbox_scope(self.space.curated), title="Tea again",
                               content="The user drinks barley tea every morning, hot.", source=USER_SOURCE)
        for index in range(8):
            self.store.add(self.space.curated, title=f"Tea {index}",
                           content=f"The user drinks barley tea with honey number {index}.", source=USER_SOURCE)
        found = similar_memories(self.store, self.space, "", "The user drinks barley tea every morning, hot.")
        self.assertLessEqual(len(found), 5)
        ids = {item.memory_id for item in found}
        self.assertIn(inbox.memory_id, ids)
        self.assertTrue(next(item for item in found if item.memory_id == inbox.memory_id).inbox)
        self.assertNotIn("Tea at work", {item.title for item in found})
        overlaps = [item.overlap for item in found]
        self.assertEqual(overlaps, sorted(overlaps, reverse=True))

    def test_a_hit_with_nothing_in_common_is_not_shown(self):
        """Self screen check 2026-11-20: "4 more similar" listed memories that shared only "the user"."""
        # Overlap is over two-letter pieces, so the stand-in shares none ("never" and "every" share "ev").
        self.store.add(self.space.curated, title="들여쓰기", content="들여쓰기는 공백 네 칸.", source=USER_SOURCE)
        everything = self.store.list_current(self.space.curated, limit=50)
        # The search may return a memory that shares no word that matters (a stem, a stop word): stand in for it.
        with patch.object(self.store, "search", side_effect=lambda scope, query, limit: (
                everything if scope == self.space.curated else ())):
            found = similar_memories(self.store, self.space, "", "The user drinks barley tea every morning, hot.")
        self.assertEqual([item.title for item in found], ["Tea"])
        self.assertTrue(all(item.overlap > 0 for item in found))

    def test_the_judgement_says_who_judged(self):
        user = Judgement(UPDATE, USER, self.tea.memory_id, self.tea.revision_id, title="Tea", content="x")
        self.assertEqual(user.flags(), ["judged_by_user"])
        self.assertEqual(user.provenance(), {"judged_by": "user", "judgement": "update",
                                             "related_memory_id": self.tea.memory_id})
        self.assertEqual(Judgement(NEW, USER, title="t", content="c").provenance(),
                         {"judged_by": "user", "judgement": "new"})
        with self.assertRaises(ValueError):
            Judgement("merge", USER)
        with self.assertRaises(ValueError):
            Judgement(EXISTS, "someone")
        with self.assertRaises(ValueError):
            Judgement(UPDATE, USER)  # which memory?

    def rows(self) -> str:
        """Every row of every table (the file's bytes change on open and close alone, so rows are compared)."""
        digest = hashlib.sha256()
        with closing(sqlite3.connect(f"file:{self.path.as_posix()}?mode=ro", uri=True)) as db:
            tables = [name for (name,) in db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            for table in tables:
                for row in sorted(repr(row) for row in db.execute(f'SELECT * FROM "{table}"')):
                    digest.update(f"{table}:{row}".encode())
        return digest.hexdigest()

    def test_nothing_is_written(self):
        before = self.rows()
        for candidate in ("The user drinks barley tea", "Every morning the user has a cup of barley tea.",
                          TEA.rstrip(".") + " and stopped coffee in 2025."):
            self.view(candidate)
        self.assertEqual(self.rows(), before)


if __name__ == "__main__":
    unittest.main()
