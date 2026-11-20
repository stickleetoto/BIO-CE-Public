# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The quick check of a captured candidate against one existing memory (v0.4.5 design R2 §7.3a, owner 2026-11-20).

Q3: the direction decides. A candidate that says the same or less than a memory is already there; one that says the
memory and more is an update suggestion, so what it adds is never thrown away. Q4: the quick check never takes a
different fact for one already there (a release blocker), so when words were changed rather than added or left
out it decides nothing and the user judges with the search results.
"""

from __future__ import annotations

import unittest

from bio_ce.capture.match import EXISTS, UPDATE, quick_match

TEA = ("Tea", "The user drinks barley tea every morning.")
TEA_KO = ("차", "사용자는 매일 아침 보리차를 마신다.")


class DirectionTests(unittest.TestCase):
    """The four rows of the R2 §7.3a direction table (checked against the v0.4.4 code on 2026-11-20)."""

    def test_a_candidate_inside_the_memory_is_already_there(self):
        found = quick_match("Tea", "The user drinks barley tea", [("m1", *TEA)])
        self.assertEqual((found.kind, found.memory_id, found.judged_by), (EXISTS, "m1", "quick"))

    def test_a_candidate_that_adds_a_sentence_is_an_update(self):
        found = quick_match("Tea", "The user drinks barley tea every morning. They stopped drinking coffee in 2025.",
                            [("m1", *TEA)])
        self.assertEqual((found.kind, found.memory_id), (UPDATE, "m1"))

    def test_a_near_copy_that_adds_a_word_is_an_update_not_already_there(self):
        # v0.4.4's decide_create calls this a duplicate (similarity 0.926) and the added word is lost.
        found = quick_match("Tea", "The user drinks barley tea every single morning.", [("m1", *TEA)])
        self.assertEqual(found.kind, UPDATE)

    def test_korean_that_adds_a_sentence_is_an_update(self):
        found = quick_match("차", "사용자는 매일 아침 보리차를 마신다. 커피는 2025년에 끊었다.", [("m1", *TEA_KO)])
        self.assertEqual(found.kind, UPDATE)

    def test_the_same_text_is_already_there(self):
        self.assertEqual(quick_match(*TEA, [("m1", *TEA)]).kind, EXISTS)
        self.assertEqual(quick_match(*TEA_KO, [("m1", *TEA_KO)]).kind, EXISTS)


class NeverADifferentFactTests(unittest.TestCase):
    """Q4 ②: the quick check never calls a different fact the same (release blocker)."""

    DIFFERENT = (
        ("Standup", "The team meets on Fridays at 10.", "Deploys", "The team deploys on Fridays at 10."),
        ("Theme", "사용자는 다크 테마를 선호한다.", "Language", "사용자는 한국어 답변을 선호한다."),
        ("Bike", "시험용: 사용자는 주말에 자전거를 탄다.",
         "Indent", "시험용: 사용자는 들여쓰기에 탭보다 스페이스 네 칸을 선호한다."),
        ("Editor", "The user edits in helix with a dark theme.", "Editor", "The user edits in vim with a dark theme."),
        ("Swim", "주 3회 수영을 한다.", "Swim", "주 1회 수영을 한다."),
    )

    def test_changed_words_decide_nothing(self):
        for title, content, other_title, other in self.DIFFERENT:
            with self.subTest(content=content, other=other):
                self.assertIsNone(quick_match(title, content, [("m1", other_title, other)]))
                self.assertIsNone(quick_match(other_title, other, [("m1", title, content)]))

    def test_a_short_word_or_two_inside_a_memory_is_not_enough(self):
        # "Tea" is inside many memories; a one-word candidate says nothing to compare.
        self.assertIsNone(quick_match("Tea", "tea", [("m1", *TEA)]))


class ManyMemoriesTests(unittest.TestCase):
    def test_already_there_wins_over_an_update_and_the_first_match_is_named(self):
        existing = [("m1", "Coffee", "The user stopped drinking coffee."), ("m2", *TEA), ("m3", *TEA)]
        found = quick_match("Tea", "The user drinks barley tea", existing)
        self.assertEqual((found.kind, found.memory_id), (EXISTS, "m2"))
        found = quick_match("Tea", "The user drinks barley tea every morning, without sugar.", existing)
        self.assertEqual((found.kind, found.memory_id), (UPDATE, "m2"))

    def test_nothing_to_compare_decides_nothing(self):
        self.assertIsNone(quick_match("Tea", "The user drinks barley tea every morning.", []))


if __name__ == "__main__":
    unittest.main()
