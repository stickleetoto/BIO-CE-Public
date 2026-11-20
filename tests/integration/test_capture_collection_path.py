# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The quick check, the five similar ones, then the card, end to end through the collection path (owner 2-C,
2026-11-21; §7.3a Q3 and the owner's negation and word-order rule of 2026-11-20).

``CaptureService.submit`` is how a found sentence enters: a pair that differs only by a negation on one side or by
word order must never be taken as "already there" (a different fact, release-blocking Q4②). It becomes a candidate
waiting for the user, with the memory it is close to on its card. Positive control: the candidate inside a memory
is "already there" (judged_by_quick) and needs no card."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from bio_ce.capture.judge import card_view
from bio_ce.capture.service import CaptureService
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import SourceProvenance
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

SOURCE = SourceProvenance("user-entered", "test")
# (memory already kept, sentence found later): never the same fact.
DIFFERENT = [
    ("사용자는 아침에 커피를 마신다.", "사용자는 아침에 커피를 안 마신다."),
    ("사용자는 아침에 커피를 안 마신다.", "사용자는 아침에 커피를 마신다."),
    ("사용자는 회의 중에 메신저를 확인한다.", "사용자는 회의 중에 메신저를 확인하지 않는다."),
    ("사용자는 주말에 일하지 않는다.", "사용자는 주말에 일한다."),
    ("사용자는 금요일에 배포한다.", "사용자는 금요일에 배포하지 말자고 했다."),
    ("사용자는 고양이가 개보다 좋다고 했다.", "사용자는 개가 고양이보다 좋다고 했다."),
    ("The user drinks coffee in the morning.", "The user does not drink coffee in the morning."),
    ("The user drinks coffee in the morning.", "The user never drinks coffee in the morning."),
    ("The user writes tests before the code.", "The user doesn't write tests before the code."),
    ("The user likes cats more than dogs.", "The user likes dogs more than cats."),
]


class CollectionPathTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-capture-path-")
        self.database = Path(self.temp.name) / "data" / "memories.sqlite3"
        self.store = SQLiteMemoryStore(self.database)
        self.control = ControlStore(control_database_for(self.database))
        self.space = self.control.spaces()[0]
        self.service = CaptureService(self.store, self.control, self.control.spaces())

    def tearDown(self) -> None:
        self.store.close()
        self.control.close()
        self.temp.cleanup()

    def test_a_negation_or_another_word_order_is_never_already_there_end_to_end(self):
        for index, (kept, found) in enumerate(DIFFERENT):
            with self.subTest(kept=kept, found=found):
                memory = self.store.add(self.space.curated, title=f"Kept {index}", content=kept, source=SOURCE)
                candidate = self.service.submit(self.space, title="", content=found, rule_id="R4",
                                                host="claude-code")
                self.assertIsNotNone(candidate)
                self.assertNotEqual(candidate.status, "duplicate")
                self.assertNotIn("judged_by_quick", candidate.flags)
                self.assertEqual(candidate.content, found, "kept for the user to judge")
                shown = card_view(self.store, self.space, candidate.title, candidate.content)
                self.assertTrue(shown.needs_card)
                self.assertIn(memory.memory_id, {item.memory_id for item in shown.similar},
                              "the close memory is on the card")
                self.store.retract(self.space.curated, memory.memory_id, expected_revision_id=memory.revision_id,
                                   source=SOURCE)

    def test_positive_control_inside_a_memory_is_already_there_without_a_card(self):
        memory = self.store.add(self.space.curated, title="Coffee", content="사용자는 아침에 커피를 마신다.",
                                source=SOURCE)
        candidate = self.service.submit(self.space, title="", content="사용자는 아침에 커피를", rule_id="R4",
                                        host="claude-code")
        self.assertEqual(candidate.status, "duplicate")
        self.assertIn("judged_by_quick", candidate.flags)
        self.assertEqual(candidate.related_memory_id, memory.memory_id)

    def test_a_memory_inside_the_candidate_waits_as_an_update_shown_first(self):
        memory = self.store.add(self.space.curated, title="Coffee", content="사용자는 아침에 커피를 마신다.",
                                source=SOURCE)
        candidate = self.service.submit(self.space, title="", rule_id="R4", host="claude-code",
                                        content="사용자는 아침에 커피를 마신다. 오후에는 녹차를 마신다.")
        self.assertEqual(candidate.status, "pending")
        self.assertEqual(candidate.related_memory_id, memory.memory_id)
        self.assertIn("judged_by_quick", candidate.flags, "the quick check saw the update; the user decides")


if __name__ == "__main__":
    unittest.main()
