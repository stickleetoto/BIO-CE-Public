# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Said again in the same session (owner 2026-11-21, replacing R2 §7.1's "the later one replaces"):

- a later sentence on the same topic that says something else replaces nothing: "라멘 좋아함", then
  "돈코츠는 싫음" — both wait, and both come up;
- a later one replaces an earlier held one only when the quick check finds the earlier one already there in it
  (its words in order, the same negations): the later one says all it said;
- the other way round (the later one is part of the earlier one) or with a negation on one side only, both wait."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

from bio_ce.capture.collector import upkeep
from bio_ce.capture.service import CaptureService
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

CLAUDE = "claude-code"


class RestatedKeptTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-restated-")
        database = Path(self.temp.name) / "data" / "memories.sqlite3"
        self.store = SQLiteMemoryStore(database)
        self.control = ControlStore(control_database_for(database))
        self.service = CaptureService(self.store, self.control, self.control.spaces())
        self.general = next(space for space in self.control.spaces() if space.space_id == "general")
        self.now = datetime.now(timezone.utc)

    def tearDown(self) -> None:
        self.store.close()
        self.control.close()
        self.temp.cleanup()

    def held(self, content: str, *, minutes: int):
        return self.service.submit(self.general, title="", content=content, rule_id="R4", host=CLAUDE,
                                   now=self.now + timedelta(minutes=minutes), session_id="s1", hold=True)

    def status(self, candidate) -> str:
        return self.control.capture_candidate(candidate.candidate_id).status

    def test_ramen_then_tonkotsu_both_stay(self):
        ramen = self.held("라멘 좋아함", minutes=0)
        tonkotsu = self.held("돈코츠는 싫음", minutes=2)
        self.assertEqual((self.status(ramen), self.status(tonkotsu)), ("held", "held"))
        upkeep(self.service, self.now + timedelta(minutes=30))
        self.assertEqual((self.status(ramen), self.status(tonkotsu)), ("pending", "pending"))
        self.assertEqual(self.control.capture_candidate(ramen.candidate_id).content, "라멘 좋아함")

    def test_a_correction_on_the_same_topic_keeps_the_earlier_one(self):
        friday = self.held("배포는 매주 금요일에 하자", minutes=0)
        thursday = self.held("아니다, 배포는 매주 목요일에 하자", minutes=2)
        self.assertEqual((self.status(friday), self.status(thursday)), ("held", "held"))
        values = {key: value for _day, key, value in self.control.metrics("2000-01-01")}
        self.assertNotIn("restated", values)

    def test_the_earlier_one_already_there_in_the_later_one_is_replaced(self):
        earlier = self.held("배포는 매주 금요일에 하자", minutes=0)
        later = self.held("배포는 매주 금요일에 하자, 오후 세 시 이후에만", minutes=2)
        gone = self.control.capture_candidate(earlier.candidate_id)
        self.assertEqual((gone.status, gone.title, gone.content, gone.quote), ("duplicate", "", "", ""))
        self.assertIn("restated", gone.flags)
        self.assertEqual(self.status(later), "held")
        values = {key: value for _day, key, value in self.control.metrics("2000-01-01")}
        self.assertEqual(values.get("restated"), 1)

    def test_a_shorter_later_one_or_a_negation_replaces_nothing(self):
        longer = self.held("배포는 매주 금요일에 하자, 오후 세 시 이후에만", minutes=0)
        shorter = self.held("배포는 매주 금요일에 하자", minutes=2)
        self.assertEqual((self.status(longer), self.status(shorter)), ("held", "held"))
        coffee = self.held("커피는 아침마다 꼭 마신다", minutes=4)
        denied = self.held("커피는 아침마다 꼭 마신다 그런데 이제는 안 마신다", minutes=6)
        self.assertEqual((self.status(coffee), self.status(denied)), ("held", "held"))


if __name__ == "__main__":
    unittest.main()
