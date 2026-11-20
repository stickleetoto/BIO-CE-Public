# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""A pasted web conversation → suggestions (design R2 stage C6, §8.2).

- speaker lines split the turns (English and Korean copies); only what the person said is used, and a short pick
  takes the AI's numbered item;
- without speaker lines the user is asked first; "not all mine" does nothing;
- candidates come up at once and outside the daily limit, as host "web-paste", without a position;
- the pasted text is kept nowhere (byte search of both databases)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest

from bio_ce.capture.paste import AI, ME, split_turns, suggest
from bio_ce.capture.service import DAILY_LIMIT, CaptureService
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

MARK = "pasted-marker-4471"
ENGLISH = f"""You said:
다크 모드는 별로야
ChatGPT said:
Two options:
1. Keep the light theme.
2. Use the dark theme only at night.
You said:
2번
ChatGPT said:
Done. {MARK}
"""
KOREAN = f"""나의 말:
v0.5는 12월 30일로 가자
ChatGPT의 말:
좋아요. {MARK} 일정표를 만들까요?
"""


class PasteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-paste-")
        self.database = Path(self.temp.name) / "data" / "memories.sqlite3"
        self.store = SQLiteMemoryStore(self.database)
        self.control = ControlStore(control_database_for(self.database))
        self.space = self.control.spaces()[0]
        self.service = CaptureService(self.store, self.control, self.control.spaces())

    def tearDown(self) -> None:
        self.store.close()
        self.control.close()
        self.temp.cleanup()

    def pending(self):
        return self.control.capture_candidates(status="pending")

    def test_speaker_lines_split_the_turns(self):
        turns = split_turns(ENGLISH)
        self.assertEqual([turn.speaker for turn in turns], [ME, AI, ME, AI])
        self.assertEqual([turn.speaker for turn in split_turns(KOREAN)], [ME, AI])
        self.assertIsNone(split_turns("Just some text I wrote.\nAnother line."))

    def test_only_what_the_person_said_and_the_picked_item(self):
        result = suggest(self.service, self.space, ENGLISH)
        self.assertEqual(result.candidates, 2)
        found = {(c.rule_id, c.content, c.host) for c in self.pending()}
        self.assertEqual(found, {("R3", "다크 모드는 별로야", "web-paste"),
                                 ("R9a", "Use the dark theme only at night.", "web-paste")})
        self.assertTrue(all(c.session_id == "" and c.record_ref == "" for c in self.pending()))

    def test_without_speaker_lines_ask_first(self):
        text = "다크 모드는 별로야\n탭은 안 씀"
        self.assertTrue(suggest(self.service, self.space, text).ask_whose)
        self.assertEqual(suggest(self.service, self.space, text, all_mine=False).candidates, 0)
        self.assertEqual(self.pending(), [])
        self.assertEqual(suggest(self.service, self.space, text, all_mine=True).candidates, 2)

    def test_outside_the_daily_limit(self):
        for index in range(DAILY_LIMIT):
            self.service.submit(self.space, title="", content=f"The user keeps note number {index} in the wiki.",
                                rule_id="R3", host="claude-code", now=datetime.now(timezone.utc))
        suggest(self.service, self.space, KOREAN)
        pasted = [c for c in self.pending() if c.host == "web-paste"]
        self.assertEqual(len(pasted), 1)
        held = self.service.submit(self.space, title="", content="The user keeps another note in the wiki.",
                                   rule_id="R3", host="claude-code", now=datetime.now(timezone.utc))
        self.assertEqual(held.status, "held", "the day's ten were the collected ones, not the pasted one")

    def test_the_pasted_text_is_kept_nowhere(self):
        suggest(self.service, self.space, ENGLISH)
        suggest(self.service, self.space, KOREAN)
        self.control.checkpoint()
        for path in (self.database, self.control.path):
            for file in (path, path.with_name(path.name + "-wal")):
                if file.exists():
                    self.assertNotIn(MARK.encode(), file.read_bytes(), file.name)


if __name__ == "__main__":
    unittest.main()
