# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Query-time ranking (night 2026-11-19): Korean stems and English words as prefixes, the title weight, and a small
boost for recent memories. Nothing about the index or what is stored changes."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.korean import search_prefixes, stem
from bio_ce.retrieval.fts5 import query_terms
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

SOURCE = SourceProvenance("fixture", "fixture:ranking")


class KoreanStemTests(unittest.TestCase):
    def test_particles_and_endings_come_off(self):
        for word, expected in (("자전거를", "자전거"), ("자전거는", "자전거"), ("주말마다", "주말"), ("선호한다", "선호"),
                               ("선호해요", "선호"), ("선호합니다", "선호"), ("탄다", "타"), ("탑니다", "타"),
                               ("먹는다", "먹"), ("마크다운으로", "마크다운"), ("금요일에는", "금요일")):
            self.assertEqual(stem(word), expected, word)

    def test_short_words_and_other_scripts_stay(self):
        for word in ("회의", "바다", "자전거", "monitor", "3시", "D2Coding", "한강"):
            self.assertEqual(stem(word), word)

    def test_search_never_uses_a_stem_that_changed_a_syllable_or_got_too_short(self):
        for word, expected in (("영어", ("영어",)), ("가을에", ("가을",)), ("사과를", ("사과",)), ("마셔", ("마셔",)),
                               ("선호한다", ("선호", "선호한다")), ("자전거를", ("자전거",)), ("monitor", ())):
            self.assertEqual(search_prefixes(word), expected, word)

    def test_the_same_word_gets_the_same_stem(self):
        self.assertEqual(stem("고양이"), stem("고양이를"))
        self.assertEqual(stem("회의는"), stem("회의"))


class QueryTermTests(unittest.TestCase):
    def test_terms_keep_the_word_and_add_its_prefix(self):
        self.assertEqual(query_terms("자전거를 monitors"), ('"자전거를"', '"자전거"*', '"monitors"', '"monitor"*'))
        self.assertEqual(query_terms("CI day"), ('"ci"', '"day"'))  # short English words stay exact
        self.assertEqual(query_terms("  ,  "), ())


class RankingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = SQLiteMemoryStore(Path(self.temp.name) / "ranking.sqlite3")
        self.scope = MemoryScope("ranking-project", "default")

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def add(self, key: str, title: str, content: str, recorded_at: str = "2026-10-01T00:00:00Z"):
        return self.store.add(self.scope, memory_id=f"mem_ranking_{key}", title=title, content=content,
                              source=SOURCE, recorded_at=recorded_at)

    def ids(self, query: str, **kwargs) -> list[str]:
        return [hit.memory_id.removeprefix("mem_ranking_")
                for hit in self.store.search(self.scope, query, valid_at="2026-11-19T00:00:00Z", **kwargs)]

    def test_a_korean_word_finds_it_with_a_particle(self):
        self.add("bike0001", "사용자는 주말에 자전거를 탄다.", "사용자는 주말에 자전거를 탄다.")
        self.add("tea00001", "사용자는 보리차를 좋아한다.", "사용자는 보리차를 좋아한다.")
        self.assertEqual(self.ids("자전거"), ["bike0001"])
        self.assertEqual(self.ids("주말에 자전거 타러 갈까"), ["bike0001"])

    def test_an_exact_word_ranks_above_a_prefix_match(self):
        self.add("prefix01", "회의록", "회의록을 마크다운으로 쓴다.")
        self.add("exact001", "회의", "회의는 30분을 넘기지 않는다.")
        self.assertEqual(self.ids("회의")[0], "exact001")

    def test_of_two_equal_matches_the_newer_comes_first(self):
        self.add("old00001", "편집기", "사용자는 VS Code를 쓴다.", "2024-01-10T00:00:00Z")
        self.add("new00001", "편집기", "사용자는 Neovim을 쓴다.", "2026-11-01T00:00:00Z")
        self.assertEqual(self.ids("편집기"), ["new00001", "old00001"])

    def test_recency_does_not_beat_a_clearly_better_match(self):
        self.add("old00002", "Release day", "Releases go out on Tuesdays.", "2023-01-10T00:00:00Z")
        self.add("new00002", "Notes", "The team talked about many things, a release among them.",
                 "2026-11-18T00:00:00Z")
        self.assertEqual(self.ids("release day")[0], "old00002")

    def test_same_day_saves_keep_the_id_order_and_the_limit_holds(self):
        for index in range(8):
            self.add(f"same{index:04d}", "Quartz", "Quartz note.", "2026-11-18T00:00:00Z")
        self.assertEqual(self.ids("quartz", limit=3), ["same0000", "same0001", "same0002"])
        hits = self.store.search(self.scope, "quartz", limit=3, valid_at="2026-11-19T00:00:00Z")
        self.assertEqual([hit.rank for hit in hits], [1, 2, 3])
        self.assertTrue(all(hit.score > 0 for hit in hits))


if __name__ == "__main__":
    unittest.main()
