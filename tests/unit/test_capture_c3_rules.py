# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Design R2 stage C3 (2026-11-21), from R2 §12 "C3 시험" and its completion criterion: precision 0.8 or more on a
synthetic sentence set (80+ that should be caught, 160+ that should not, more than half of the Korean casual).

- casual Korean is caught by each rule ("다크 모드는 별로야", "탭은 안 씀", "v0.5는 12월 30일로 가자", "수집부터
  하는 게 맞을듯"); one-off and about-this-output sentences are not ("이건 별로야", "일단 그렇게 하자", "테스트
  돌려보자");
- R7 (a correction) only with a related memory;
- R9a: "2번" after numbered items takes item 2; no items or "둘 다", nothing; R9b off gives nothing, on gives the
  last proposal, never an operational one; "ㄴㄴ", "잠깐" nothing; R9 candidates are ``ai_text`` and
  ``user_confirmed``;
- what nearly matched is counted by kind only."""

from __future__ import annotations

import re
import unittest

from bio_ce.capture.extract import AI_TEXT, extract_person, extract_reply, match_rule, reply_kind
from bio_ce.capture.sanitize import clean_person
from tests.capture_rule_set import NEGATIVE, POSITIVE, REPLY_CASES


def found(text: str, related=None):
    return extract_person(clean_person(text, profile=None).sentences, related=related).found


class RuleSetTests(unittest.TestCase):
    def test_the_set_is_as_large_as_the_criterion_asks(self):
        self.assertGreaterEqual(len(POSITIVE), 80)
        self.assertGreaterEqual(len(NEGATIVE), 160)
        korean = [text for text, _ in POSITIVE + NEGATIVE if re.search(r"[가-힣]", text)]
        casual = [text for text in korean if not re.search(r"(?:니다|세요|어요|아요|예요|이에요)[.!?]?$", text)]
        self.assertGreater(len(casual), len(korean) / 2)

    def test_precision_is_at_least_0_8(self):
        true_positive = sum(1 for text, _rule in POSITIVE if found(text))
        false_positive = [text for text, _why in NEGATIVE if found(text)]
        precision = true_positive / max(1, true_positive + len(false_positive))
        recall = true_positive / len(POSITIVE)
        print(f"\nC3 rules: precision {precision:.3f} recall {recall:.3f} "
              f"(tp {true_positive}, fp {len(false_positive)})")
        self.assertGreaterEqual(precision, 0.8, false_positive)

    def test_the_rule_named_is_the_expected_one_for_most(self):
        right = sum(1 for text, rule in POSITIVE if (hits := found(text)) and hits[0].rule_id == rule)
        self.assertGreaterEqual(right / len(POSITIVE), 0.7)


class R2ExampleTests(unittest.TestCase):
    def test_casual_korean_is_caught(self):
        for text, rule in (("다크 모드는 별로야", "R3"), ("탭은 안 씀", "R3"), ("v0.5는 12월 30일로 가자", "R4b"),
                           ("수집부터 하는 게 맞을듯", "R4b")):
            with self.subTest(text=text):
                hits = found(text)
                self.assertEqual([hit.rule_id for hit in hits], [rule])
                self.assertEqual(hits[0].evidence, "user_stated")
                self.assertEqual(hits[0].content, text)

    def test_one_off_and_about_this_output_are_not(self):
        for text in ("이건 별로야", "일단 그렇게 하자", "테스트 돌려보자"):
            with self.subTest(text=text):
                self.assertEqual(found(text), [])

    def test_a_correction_needs_a_related_memory(self):
        text = "아니, 나는 부산에 살아"
        self.assertEqual(found(text), [])
        hits = found(text, related=lambda _text: True)
        self.assertEqual((hits[0].rule_id, hits[0].category), ("R7", "correction"))

    def test_near_misses_are_counted_without_text(self):
        result = extract_person(clean_person("일단 SQLite로 하자", profile=None).sentences)
        self.assertEqual(result.found, [])
        self.assertTrue(result.near_miss)
        self.assertNotIn("SQLite", repr(result.near_miss))

    def test_an_english_standing_order_is_marked_as_a_directive(self):
        hits = found("From now on answer in Korean.")
        self.assertIn("directive", hits[0].flags)


AI_CHOICES = "두 가지 방법이 있어요.\n1. 금요일에 배포한다.\n2. 리뷰를 마치고 월요일에 배포한다.\n어느 쪽이 좋을까요?"


class R9Tests(unittest.TestCase):
    def test_reply_kinds(self):
        for kind, replies in REPLY_CASES.items():
            for reply in replies:
                with self.subTest(reply=reply):
                    self.assertEqual(reply_kind(reply), None if kind == "none" else kind)

    def test_r9a_takes_the_chosen_item(self):
        result = extract_reply("2번", AI_CHOICES, profile=None)
        (hit,) = result.found
        self.assertEqual(hit.rule_id, "R9a")
        self.assertEqual(hit.content, "리뷰를 마치고 월요일에 배포한다.")
        self.assertEqual((hit.category, hit.evidence), ("decision", "user_confirmed"))
        self.assertIn(AI_TEXT, hit.flags)
        self.assertEqual(hit.quote, "AI: «리뷰를 마치고 월요일에 배포한다.» / 나: «2번»")

    def test_r9a_without_items_or_with_both_gives_nothing(self):
        self.assertEqual(extract_reply("2번", "금요일에 배포할까요?", profile=None).found, [])
        self.assertEqual(extract_reply("둘 다", AI_CHOICES, profile=None).found, [])
        self.assertEqual(extract_reply("5번", AI_CHOICES, profile=None).found, [])

    def test_r9b_is_off_unless_asked_and_then_takes_the_last_proposal(self):
        ai = "지금 구조로도 됩니다. 저장은 SQLite 한 파일로 두는 걸 추천합니다."
        self.assertEqual(extract_reply("ㅇㅇ", ai, profile=None).found, [])
        (hit,) = extract_reply("ㅇㅇ", ai, profile=None, r9b=True).found
        self.assertEqual(hit.rule_id, "R9b")
        self.assertIn("SQLite 한 파일로 두는 걸 추천합니다.", hit.content)

    def test_r9b_never_takes_an_operational_proposal(self):
        result = extract_reply("ㅇㅇ", "변경을 마쳤습니다. 테스트를 돌릴까요?", profile=None, r9b=True)
        self.assertEqual(result.found, [])
        self.assertEqual(result.near_miss["R9b.operational"], 1)

    def test_no_and_wait_give_nothing(self):
        for reply in ("ㄴㄴ", "잠깐"):
            self.assertEqual(extract_reply(reply, AI_CHOICES, profile=None, r9b=True).found, [])

    def test_the_ai_excerpt_is_cleaned_strictly(self):
        ai = "1. 설정은 D:\\work\\garden\\settings.toml 에 둔다.\n2. 설정은 앱 안에 둔다."
        self.assertEqual(extract_reply("1번", ai, profile=None).found, [], "a path in the AI's item: dropped")
        self.assertEqual(extract_reply("2번", ai, profile=None).found[0].content, "설정은 앱 안에 둔다.")


if __name__ == "__main__":
    unittest.main()
