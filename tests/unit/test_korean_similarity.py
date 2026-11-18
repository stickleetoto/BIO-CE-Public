# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Korean stems in the duplicate, merge, and different-fact checks (night 2026-11-19). Casual and formal sentences
of one fact compare as alike; the two v0.4.3 false positives stay apart; nothing compares lower than before."""

from __future__ import annotations

from difflib import SequenceMatcher
import unittest

from bio_ce.curation import TOPIC_THRESHOLD, topic_overlap
from bio_ce.memory_policy import DUPLICATE_THRESHOLD, comparable, normalize, said_inside, similarity


def _old(left: str, right: str) -> float:
    a, b = normalize(left), normalize(right)
    if not a or not b:
        return 0.0
    return 1.0 if a == b else SequenceMatcher(None, a, b, autojunk=False).ratio()


class ComparableTests(unittest.TestCase):
    def test_the_subject_and_the_endings_go(self):
        self.assertEqual(comparable("사용자는 주말에 자전거를 탄다."), comparable("나 주말에 자전거 타"))
        self.assertEqual(comparable("The user rides a bike."), "the user rides a bike")  # English unchanged

    def test_a_casual_sentence_is_said_inside_the_formal_one(self):
        self.assertTrue(said_inside("나 주말에 자전거 타", "사용자는 주말에 자전거를 탄다.\n사용자는 주말에 자전거를 탄다."))
        self.assertFalse(said_inside("자전거 타", "사용자는 주말에 자전거를 탄다."))  # by stems, two words never count
        self.assertTrue(said_inside("Likes tea", "Likes tea a lot"))  # the earlier check as typed still holds


class SimilarityTests(unittest.TestCase):
    PAIRS = (
        ("사용자는 다크 테마를 선호한다.", "사용자는 한국어 답변을 선호한다."),
        ("사용자는 주말에 자전거를 탄다.", "나 주말에 자전거 타"),
        ("사용자는 코드에서 탭보다 스페이스 네 칸을 선호한다.", "사용자는 탭보다 스페이스를 선호한다."),
        ("The user prefers a dark theme.", "User prefers the dark theme."),
        ("회의록은 마크다운으로 써", "사용자는 회의록을 마크다운으로 쓴다."),
    )

    def test_never_lower_than_before(self):
        for left, right in self.PAIRS:
            self.assertGreaterEqual(similarity(left, right), _old(left, right), (left, right))

    def test_casual_and_formal_of_one_fact_are_a_duplicate(self):
        self.assertGreaterEqual(similarity("사용자는 주말에 자전거를 탄다.", "나 주말에 자전거 타"), DUPLICATE_THRESHOLD)

    def test_the_v043_false_positives_stay_different_topics(self):
        for left, right in (("사용자는 다크 테마를 선호한다.", "사용자는 한국어 답변을 선호한다."),
                            ("시험용: 사용자는 주말에 자전거를 탄다.", "시험용: 사용자는 들여쓰기에 탭보다 스페이스 네 칸을 선호한다.")):
            self.assertLess(topic_overlap(left, right), TOPIC_THRESHOLD, (left, right))

    def test_casual_and_formal_of_one_fact_share_the_topic(self):
        self.assertGreaterEqual(topic_overlap("사용자는 한국어 답변을 선호한다.", "사용자는 한국어로 된 답변을 선호합니다."),
                                TOPIC_THRESHOLD)


if __name__ == "__main__":
    unittest.main()
