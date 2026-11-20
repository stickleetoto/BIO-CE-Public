# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Edges of the quick check that a mutation run (spare A, 2026-11-21) showed no test held:

- the shortest text it judges is exactly ``MIN_CHARS`` characters (one fewer is left to the user);
- a candidate that is exactly a memory's title is already there;
- a single long word inside a memory is a contiguous run of one word;
- its verdict can't be changed after it is made."""

from __future__ import annotations

import dataclasses
import unittest

from bio_ce.capture.match import EXISTS, MIN_CHARS, QuickMatch, quick_match


class QuickMatchEdgeTests(unittest.TestCase):
    def test_exactly_min_chars_is_judged_and_one_fewer_is_not(self):
        self.assertEqual(MIN_CHARS, 12, "the import check's length (R2 §7.3a)")
        word = "a" * (MIN_CHARS - 2)
        exact = f"{word} b"  # MIN_CHARS characters with the space
        self.assertEqual(len(exact), MIN_CHARS)
        memory = ("m1", "Note", f"{exact} c d e")
        self.assertEqual(quick_match("", exact, [memory]).kind, EXISTS)
        shorter = f"{word[1:]} b"
        self.assertIsNone(quick_match("", shorter, [("m2", "Note", f"{shorter} c d e")]))

    def test_a_candidate_that_is_exactly_a_title_is_already_there(self):
        title = "The user prefers metric units"
        self.assertEqual(quick_match("", title, [("m1", title, "Kilometres, kilograms and Celsius everywhere.")]).kind,
                         EXISTS)

    def test_one_long_word_inside_a_memory_is_already_there(self):
        word = "internationalization"
        self.assertGreaterEqual(len(word), MIN_CHARS)
        self.assertEqual(quick_match("", word, [("m1", "Docs", f"The {word} guide is in the wiki.")]).kind, EXISTS)

    def test_the_verdict_cant_be_changed(self):
        verdict = QuickMatch(EXISTS, "m1")
        with self.assertRaises(dataclasses.FrozenInstanceError):
            verdict.kind = "update"  # type: ignore[misc]


if __name__ == "__main__":
    unittest.main()
