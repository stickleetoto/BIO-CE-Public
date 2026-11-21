# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Design R2 §7.1-§7.2 in the running app: candidates expire and held ones come up without anyone calling a test
helper.

- a candidate older than 14 days is emptied and expired by a pass (``run_pass``), also when every host is off
  (turning capture off keeps the candidates, so their 14 days must still run);
- a candidate found while its session is still going waits ``held``; once the host has not written the
  conversation file for 15 minutes, a pass brings it up (pending);
- held candidates come up in the §7.2 order within the daily limit: seen most often, then R1·R2·R4, then
  R3·R5·R6·R7·R8, then R4b, then R9 (at most 3 a day)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import tempfile
import unittest

from bio_ce.capture.collector import collect_once, run_pass, upkeep
from bio_ce.capture.service import CaptureService, _stamp
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from tests.capture_fixtures import _claude_user, _write, make

CLAUDE = "claude-code"


class CaptureUpkeepTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-upkeep-")
        self.fixture = make(Path(self.temp.name))
        self.data = Path(self.temp.name) / "data"
        self.database = self.data / "memories.sqlite3"
        self.store = SQLiteMemoryStore(self.database)
        self.control = ControlStore(control_database_for(self.database))
        self.control.create_grant("claude")
        self.service = CaptureService(self.store, self.control, self.control.spaces())
        self.general = next(space for space in self.control.spaces() if space.space_id == "general")

    def tearDown(self) -> None:
        self.store.close()
        self.control.close()
        self.temp.cleanup()

    def turn_on(self) -> None:
        self.control.set_capture_setting(f"capture.enabled.{CLAUDE}", "1")
        self.control.set_capture_setting(f"capture.consent.{CLAUDE}", json.dumps(
            {"version": 1, "at": datetime.now(timezone.utc).isoformat(), "backfill_days": 0}))

    def collect(self, now: datetime):
        return collect_once(self.service, host=CLAUDE, root=self.fixture.claude_dir, data_folder=self.data, now=now)

    def statuses(self) -> dict[str, str]:
        return {c.content: c.status for status in ("held", "pending", "expired")
                for c in self.control.capture_candidates(status=status)}

    def submit(self, content: str, rule_id: str, *, now: datetime, hold: bool = True):
        return self.service.submit(self.general, title="", content=content, rule_id=rule_id, host=CLAUDE, now=now,
                                   hold=hold)

    def test_a_pass_expires_old_candidates_even_with_every_host_off(self):
        old = datetime.now(timezone.utc) - timedelta(days=15)
        self.submit("다크 모드는 별로야", "R3", now=old, hold=False)
        self.assertEqual(self.statuses(), {"다크 모드는 별로야": "pending"})
        self.assertEqual(run_pass(self.database, {}, []), 0)
        self.control.close()
        self.control = ControlStore(control_database_for(self.database))
        (expired,) = self.control.capture_candidates(status="expired")
        self.assertEqual((expired.title, expired.content, expired.quote), ("", "", ""))

    def test_a_candidate_waits_while_its_session_goes_on(self):
        self.turn_on()
        start = datetime.now(timezone.utc)
        self.collect(start + timedelta(seconds=30))  # from now on: nothing yet
        _write(self.fixture.claude_file, [_claude_user("탭은 안 씀", at=start.isoformat())], append=True)
        os.utime(self.fixture.claude_file, (start.timestamp(), start.timestamp()))
        self.collect(start + timedelta(minutes=1))
        self.assertEqual(self.statuses(), {"탭은 안 씀": "held"}, "the session is still going")
        later = start + timedelta(minutes=10)  # the host writes again (an answer, another message)
        _write(self.fixture.claude_file, [_claude_user("ok", at=later.isoformat())], append=True)
        os.utime(self.fixture.claude_file, (later.timestamp(), later.timestamp()))
        self.collect(start + timedelta(minutes=16))
        self.assertEqual(self.statuses(), {"탭은 안 씀": "held"}, "6 minutes since the last write")
        self.collect(start + timedelta(minutes=26))
        self.assertEqual(self.statuses(), {"탭은 안 씀": "pending"}, "15 minutes quiet: it comes up")

    def test_held_ones_come_up_in_the_design_order_within_the_limits(self):
        # Midday UTC: the daily limits count by UTC day, and a run near midnight crossed into the next day between
        # the steps (failed at 00:00 UTC on 2026-11-21, D-107).
        now = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
        for index in range(5):
            self.submit(f"그 보고서는 매주 금요일 {index}시에 보내자", "R9a", now=now - timedelta(minutes=index))
        self.submit("배포는 늘 수동으로 해", "R4b", now=now)
        self.submit("다크 모드는 별로야", "R3", now=now)
        self.submit("앞으로 커밋 메시지는 영어로 써", "R1", now=now)
        self.submit("나는 문서를 한국어로 읽어", "R2", now=now)
        self.assertEqual(set(self.statuses().values()), {"held"})
        self.assertEqual(upkeep(self.service, now + timedelta(minutes=1)), (0, 7))
        statuses = self.statuses()
        for content in ("배포는 늘 수동으로 해", "다크 모드는 별로야", "앞으로 커밋 메시지는 영어로 써",
                        "나는 문서를 한국어로 읽어"):
            self.assertEqual(statuses[content], "pending", content)
        r9 = sorted(content for content, status in statuses.items() if status == "pending" and "보고서" in content)
        self.assertEqual(r9, [f"그 보고서는 매주 금요일 {index}시에 보내자" for index in range(3)],
                         "R9 at most 3 a day, the most recent first")
        self.assertEqual(upkeep(self.service, now + timedelta(minutes=2)), (0, 0), "R9 is full today")
        self.assertEqual(upkeep(self.service, now + timedelta(days=1)), (0, 2), "the next day")

    def held(self, content: str, *, session: str, now: datetime):
        return self.service.submit(self.general, title="", content=content, rule_id="R4", host=CLAUDE, now=now,
                                   session_id=session, hold=True)

    def test_said_again_in_the_same_session_both_wait(self):
        """Owner 2026-11-21 (D-103), replacing R2 §7.1's "the later one replaces": a later sentence on the same topic
        that says something else replaces nothing; the card of their topic shows both and the user chooses
        (``test_capture_restated_kept``)."""
        now = datetime.now(timezone.utc)
        first = self.held("배포는 금요일에 하자", session="s1", now=now)
        other = self.held("다크 모드는 별로야", session="s1", now=now)
        elsewhere = self.held("배포는 금요일에 하자 정말로", session="s2", now=now)
        later = self.held("아니다, 배포는 목요일에 하자", session="s1", now=now + timedelta(minutes=2))
        self.assertIsNotNone(later)
        for kept in (first, other, elsewhere, later):
            self.assertEqual(self.control.capture_candidate(kept.candidate_id).status, "held", kept.content)
        values = {key: value for _day, key, value in self.control.metrics("2000-01-01")}
        self.assertNotIn("restated", values)

    def test_a_session_is_quiet_only_once_its_file_was_looked_at_again(self):
        """Review 2026-11-21: after the app was closed for a while, the remembered file times are old; nothing of
        that session comes up until a pass has checked its file again (the conversation may have gone on)."""
        now = datetime.now(timezone.utc)
        held = self.held("탭은 안 씀", session="s1", now=now - timedelta(hours=2))
        row = {"file_key": "k1", "host": CLAUDE, "session_id": "s1", "rel_path": "s1.jsonl", "state": "active",
               "skip_reason": "", "read_offset": 10, "last_assistant_offset": None, "head_sha256": "",
               "size_seen": 10, "last_growth_at": _stamp(now - timedelta(hours=2))}
        self.control.save_capture_file({**row, "updated_at": _stamp(now - timedelta(hours=2))})
        self.assertEqual(upkeep(self.service, now), (0, 0), "not looked at since the app was closed")
        self.assertEqual(self.control.capture_candidate(held.candidate_id).status, "held")
        self.control.save_capture_file({**row, "updated_at": _stamp(now)})  # a pass looked at it: no growth
        self.assertEqual(upkeep(self.service, now), (0, 1))

    def test_a_pass_says_how_many_came_up(self):
        """Review 2026-11-21: the app refreshes when held ones come up, not only when new ones are found."""
        self.held("탭은 안 씀", session="", now=datetime.now(timezone.utc))
        counts: dict = {}
        self.assertEqual(run_pass(self.database, {}, [], counts=counts), 0)
        self.assertEqual(counts, {"expired": 0, "came_up": 1})

    def test_a_sentence_of_the_same_message_does_not_replace_its_r8_candidate(self):
        """Review 2026-11-21: R8 keeps the whole message; a sentence found in that same message is not a
        correction of it."""
        now = datetime.now(timezone.utc)
        whole = self.service.submit(self.general, title="", content="배포는 금요일에만 하자 그리고 릴리스 노트는 영어로 쓰자",
                                    rule_id="R8", host=CLAUDE, now=now, session_id="s1", record_ref="m1", hold=True)
        self.service.submit(self.general, title="", content="배포는 금요일에만 하자", rule_id="R4", host=CLAUDE,
                            now=now, session_id="s1", record_ref="m1", hold=True)
        self.assertEqual(self.control.capture_candidate(whole.candidate_id).status, "held")

    def test_one_already_shown_is_not_replaced(self):
        now = datetime.now(timezone.utc)
        shown = self.service.submit(self.general, title="", content="배포는 금요일에 하자", rule_id="R4", host=CLAUDE,
                                    now=now, session_id="s1")
        self.assertEqual(shown.status, "pending")
        self.held("아니다, 배포는 목요일에 하자", session="s1", now=now + timedelta(minutes=2))
        self.assertEqual(self.control.capture_candidate(shown.candidate_id).status, "pending",
                         "the user may be looking at its card")


if __name__ == "__main__":
    unittest.main()
