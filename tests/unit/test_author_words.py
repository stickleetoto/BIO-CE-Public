# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The app's words for revision authors (work A-6; owner A2/A3 2026-11-22): a text BIO CE put together reads as
"BIO CE (cleanup)", several authors (dev8 data) are named, an undo that retracted a memory reads as an undo, and
nothing reads as a stored key."""

from __future__ import annotations

import unittest

from bio_ce.ui import authors
from bio_ce.ui import i18n

CODEX = {"kind": "ai", "host": "codex"}
CLAUDE = {"kind": "ai", "host": "claude"}
SEVERAL = {"kind": "multiple", "authors": [CODEX, CLAUDE, {"kind": "unknown"}]}
CLEANUP = {"kind": "curation"}


class AuthorWordsTests(unittest.TestCase):
    def tearDown(self) -> None:
        i18n.set_language("en")

    def test_english(self):
        i18n.set_language("en")
        self.assertEqual(authors.summary([CLEANUP]), "Saved by BIO CE (cleanup)")
        self.assertEqual(authors.name(CLEANUP), "BIO CE (cleanup)")
        self.assertEqual(authors.name(SEVERAL), "Several authors (Codex, Claude Code, Author unknown)")
        self.assertEqual(authors.name({"kind": "revert", "undo_of": "rev_" + "1" * 64}), "Undo")

    def test_korean(self):
        i18n.set_language("ko")
        self.assertEqual(authors.summary([CODEX, CLEANUP]), "Codex가 저장 · BIO CE(정리)가 수정")
        self.assertEqual(authors.name(CLEANUP), "BIO CE(정리)")
        self.assertEqual(authors.name(SEVERAL), "여러 작성자 (Codex, Claude Code, 작성자 알 수 없음)")


if __name__ == "__main__":
    unittest.main()
