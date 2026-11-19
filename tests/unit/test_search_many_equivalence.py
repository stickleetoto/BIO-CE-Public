# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""DAY 2026-11-19 item C: the batched FTS lookup gives exactly what one search per query gives.

``SQLiteMemoryStore.search_many`` rebuilds each query's bm25 from one lookup per distinct phrase. These tests compare
it with ``search`` hit for hit (ids, revisions, ranks, scores, text) over the evaluation set's memories and queries
plus revised, retracted, expired, not-yet-valid and other-space rows, and the import preview built with the batch
against the same preview built one search per line. Synthetic data only.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
import random
import sys
import tempfile
import unittest
from unittest import mock

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.importer import ImportPlanner, _keywords, parse_text
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

ROOT = Path(__file__).resolve().parents[2]
SOURCE = SourceProvenance("fixture", "day-c")
VALID_AT = "2026-11-19T00:00:00.000000Z"


def _eval_dataset():
    spec = importlib.util.spec_from_file_location("day_c_eval_dataset", ROOT / "benchmarks" / "eval_dataset.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # its dataclasses look themselves up there
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


class SearchManyEquivalenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temp = tempfile.TemporaryDirectory(prefix="bio-ce-day-c-")
        cls.database = Path(cls.temp.name) / "data" / "memories.sqlite3"
        cls.store = SQLiteMemoryStore(cls.database)
        control = ControlStore(control_database_for(cls.database))
        cls.spaces = tuple(control.spaces())
        cls.general = cls.spaces[0]
        cls.alpha = control.create_space("Alpha")
        cls.spaces = (*cls.spaces, cls.alpha)
        control.close()
        dataset = _eval_dataset()
        cls.memories = [(memory.title, memory.content) for memory in dataset.memories()]
        cls.queries = [query.text for query in dataset.queries()]
        rng = random.Random(1119)
        days = [f"2026-{month:02d}-{day:02d}T08:00:00.000000Z" for month in range(1, 12) for day in (3, 17)]
        for index, (title, content) in enumerate(cls.memories):
            cls.store.add(cls.general.curated, title=title, content=content, source=SOURCE,
                          recorded_at=rng.choice(days))
        # Rows a search must skip or see as they are now: revised (old FTS rows), retracted, other spaces, inbox.
        for index, (title, content) in enumerate(cls.memories[:60]):
            revision = cls.store.add(cls.general.inbox, title=f"{title} 메모", content=f"{content} 다시 적음",
                                     source=SOURCE, recorded_at=rng.choice(days))
            if index % 3 == 0:
                cls.store.revise(cls.general.inbox, revision.memory_id, expected_revision_id=revision.revision_id,
                                 title=title, content=f"{content} 고쳐 적음 {index}", source=SOURCE)
            elif index % 3 == 1:
                cls.store.retract(cls.general.inbox, revision.memory_id, expected_revision_id=revision.revision_id,
                                  source=SOURCE)
            cls.store.add(cls.alpha.curated, title=title, content=content, source=SOURCE)
        cls.store.add(cls.general.curated, title="만료된 자전거 기억", content="자전거는 작년까지만 탔다.", source=SOURCE,
                      valid_until="2026-01-01T00:00:00.000000Z")
        cls.store.add(cls.general.curated, title="미래의 자전거 기억", content="자전거를 내년부터 탄다.", source=SOURCE,
                      valid_from="2027-01-01T00:00:00.000000Z")
        cls.extra = ["", "   ", "!!! ???", "자전거", "자전거를 타는 사람", "monitors monitor", "a " * 50,
                     " ".join(word for title, _content in cls.memories[:40] for word in title.split())]
        cls.keyword_queries = [_keywords(f"{title}\n{content}") for title, content in cls.memories]

    @classmethod
    def tearDownClass(cls) -> None:
        cls.store.close()
        cls.temp.cleanup()

    def check(self, scope: MemoryScope, queries: list[str], limit: int) -> int:
        batched = self.store.search_many(scope, queries, limit=limit, valid_at=VALID_AT)
        self.assertEqual(len(batched), len(queries))
        compared = 0
        for query, hits in zip(queries, batched):
            one = self.store.search(scope, query, limit=limit, valid_at=VALID_AT)
            self.assertEqual(hits, one, query)  # every field: id, revision, rank, score, title, preview, source
            compared += len(one)
        return compared

    def test_the_same_hits_for_the_evaluation_queries(self):
        compared = 0
        for scope in (self.general.curated, self.general.inbox, self.alpha.curated):
            for limit in (5, 10, 50):
                compared += self.check(scope, self.queries + self.extra, limit)
        self.assertGreater(compared, 1500)  # positive control: the comparison really saw hits (2,339 on 11-19)

    def test_the_same_hits_for_the_import_previews_keyword_queries(self):
        compared = 0
        for scope in (self.general.curated, self.general.inbox):
            compared += self.check(scope, self.keyword_queries, 5)
        self.assertGreater(compared, 1000)

    def test_repeated_and_single_queries(self):
        self.check(self.general.curated, ["자전거", "자전거", "커피", "자전거"], 5)
        self.check(self.general.curated, ["커피"], 5)
        self.assertEqual(self.store.search_many(self.general.curated, [], limit=5), [])

    def test_the_import_preview_is_the_same_with_and_without_the_batch(self):
        rng = random.Random(7)
        lines = []
        for index, (title, content) in enumerate(self.memories):
            pick = index % 4
            if pick == 0:
                lines.append(content)  # already there
            elif pick == 1:
                lines.append(content.replace(".", " 그리고 조금 다르게.", 1))  # near: conflict or new
            elif pick == 2:
                words = content.split()
                rng.shuffle(words)
                lines.append(" ".join(words))
            else:
                lines.append(f"새로 가져온 기억 {index}: {title}")
        text = "\n".join(f"[2025-0{1 + i % 9}-1{i % 10}] - {line}" for i, line in enumerate(lines))

        def preview():
            planner = ImportPlanner(self.store, self.spaces, profile=r"C:\Users\someone")
            result = planner.preview(parse_text(text), source="chatgpt", destination=self.general.space_id)
            return [(item.key, item.state, item.checked, item.match_id, item.match_revision_id, item.match_title,
                     item.reasons) for item in result.items]

        fixed = mock.patch("bio_ce.storage.sqlite_store.utc_now", return_value=VALID_AT)
        with fixed:
            batched = preview()
            with mock.patch.object(ImportPlanner, "_look_up", lambda self, items: None):
                one_by_one = preview()
        self.assertEqual(batched, one_by_one)
        states = {state for _key, state, *_rest in batched}
        self.assertTrue({"new", "exists"} <= states, states)  # positive control: both outcomes occur


if __name__ == "__main__":
    unittest.main()
