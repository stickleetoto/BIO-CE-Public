# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Design R2 R8 (§5.4) and the automatic hand-off count (§10.4 item 3), over ``capture_repeats`` (§11.1).

- a message of 40 characters or more typed again in another session within 14 days becomes an R8 candidate
  (``recurring_fact``; over 1,200 characters it is marked ``long``); the first time it is only remembered;
- what is remembered is its signature, where (tool, session) and when, and its length: never its text, and only
  for 14 days;
- 200 characters or more typed again in the *other* tool within 7 days counts ``handoff.detected`` (a number);
- "Turn off and clear" removes that tool's rows; a backup keeps none of them, nor the file positions (§11.4)."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from bio_ce.capture.collector import collect_once, turn_off_and_clear, upkeep
from bio_ce.capture.repeats import note
from bio_ce.capture.sanitize import clean_person
from bio_ce.capture.service import CaptureService
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.storage.backup import create_backup, pair_path
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from tests.capture_fixtures import _claude_user, _write, make

CLAUDE, CODEX = "claude-code", "codex"
CONTEXT = ("이 프로젝트는 텃밭 계획 앱이고 배포는 금요일에만 하며 릴리스 노트는 영어로 쓰고 "
           "커밋 메시지도 영어로 쓴다는 점을 먼저 알아 둬")  # over 40 characters, typed in each new session


class CaptureRepeatTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-repeats-")
        self.fixture = make(Path(self.temp.name))
        self.data = Path(self.temp.name) / "data"
        self.database = self.data / "memories.sqlite3"
        self.store = SQLiteMemoryStore(self.database)
        self.control = ControlStore(control_database_for(self.database))
        self.control.create_grant("claude")
        self.service = CaptureService(self.store, self.control, self.control.spaces())
        self.now = datetime.now(timezone.utc)

    def tearDown(self) -> None:
        self.store.close()
        self.control.close()
        self.temp.cleanup()

    def say(self, text: str, *, host: str = CLAUDE, session: str, at: datetime):
        return note(self.service, host=host, session_id=session, said_at=at,
                    sentences=clean_person(text, profile=None).sentences)

    def rows(self) -> list[tuple]:
        with closing(sqlite3.connect(self.control.path)) as db:
            return db.execute("SELECT * FROM capture_repeats ORDER BY said_at").fetchall()

    def test_typed_again_in_another_session_is_an_r8_candidate(self):
        first = self.say(CONTEXT, session="s1", at=self.now - timedelta(days=3))
        self.assertIsNone(first.found, "the first time it is only remembered")
        again = self.say(CONTEXT, session="s1", at=self.now - timedelta(days=2))
        self.assertIsNone(again.found, "the same session again is not a repeat")
        other = self.say(CONTEXT, session="s2", at=self.now)
        self.assertIsNotNone(other.found)
        self.assertEqual((other.found.rule_id, other.found.category, other.found.content),
                         ("R8", "recurring_fact", CONTEXT))
        self.assertNotIn("long", other.found.flags)

    def test_the_same_text_means_nfc_without_punctuation_and_extra_spaces(self):
        """Owner 2026-11-21 (D-92, case folding added the same day): only the same text after NFC, case folding,
        punctuation removed and white space made single spaces is typed again; nothing else is folded, and no
        similarity is measured."""
        import unicodedata

        from bio_ce.capture.repeats import normalized

        base = "Deploy the garden planner only on Fridays and write the release notes in English"
        # Expected value lower-cased by the owner's case-folding rule (2026-11-21, dev7 bundle).
        self.assertEqual(normalized("  Deploy, the garden planner!  only on Fridays... "),
                         "deploy the garden planner only on fridays")
        self.assertEqual(normalized(unicodedata.normalize("NFD", "배포는 금요일")), "배포는 금요일")
        self.say(base, session="s1", at=self.now - timedelta(days=1))
        spaced = "Deploy the garden planner, only on Fridays —  and write the release notes in English!"
        self.assertIsNotNone(self.say(spaced, session="s2", at=self.now).found, "a dash is punctuation too")
        plus = "Deploy the garden planner only on Fridays + write the release notes in English"
        self.assertIsNone(self.say(plus, session="s5", at=self.now).found, "a symbol is not punctuation: kept")
        same = "Deploy the garden planner only on Fridays, and write the release notes in English."
        self.assertIsNotNone(self.say(same, session="s3", at=self.now).found, "commas and a full stop")
        # Owner rule change 2026-11-21 (dev7 bundle): letter case is folded now (casefold after NFC), so the same
        # message in lower case is typed again. Until then this asserted that case was not folded.
        self.assertIsNotNone(self.say(base.lower(), session="s4", at=self.now).found, "letter case is folded")
        self.assertEqual(normalized("STRASSE Straße"), "strasse strasse", "casefold, not only lower()")
        decomposed = unicodedata.normalize("NFD", CONTEXT)
        self.say(CONTEXT, session="k1", at=self.now - timedelta(days=1))
        self.assertIsNotNone(self.say(decomposed, session="k2", at=self.now).found, "NFD is the same as NFC")
        self.assertIsNone(self.say(CONTEXT.replace("금요일", "목요일"), session="k3", at=self.now).found,
                          "one word changed: not the same text")

    def test_a_copy_with_the_same_time_is_not_typed_again(self):
        """Review 2026-11-21: a resumed or forked conversation can copy earlier messages into a new file with their
        original time. Typed again means at another time."""
        at = self.now - timedelta(hours=1)
        long = " ".join([CONTEXT] * 4)
        self.say(long, session="s1", at=at)
        copy = self.say(long, session="s2", at=at)
        self.assertIsNone(copy.found)
        self.assertFalse(self.say(long, host=CODEX, session="x1", at=at).handed_off)
        self.assertIsNotNone(self.say(long, session="s3", at=self.now).found, "typed again later: a repeat")

    def test_the_limits_are_where_r2_puts_them(self):
        """Mutation run 2026-11-21: 40 and 200 characters, 7 and 14 days, 1,200 characters were not pinned, and a
        message too short to remember must never count as moved by hand."""
        short = self.say("x" * 39, session="s0", at=self.now)
        self.assertEqual((short.found, short.handed_off), (None, False))
        self.assertEqual(self.rows(), [], "39 characters: not remembered")
        exactly = "가" * 40
        self.say(exactly, session="s1", at=self.now - timedelta(days=1))
        self.assertIsNotNone(self.say(exactly, session="s2", at=self.now).found, "40 characters is enough")
        edge = "나" * 199
        self.say(edge, host=CLAUDE, session="c1", at=self.now - timedelta(days=1))
        self.assertFalse(self.say(edge, host=CODEX, session="x1", at=self.now).handed_off, "199: not a hand-off")
        handoff = "다" * 200
        self.say(handoff, host=CLAUDE, session="c2", at=self.now - timedelta(days=6, hours=23))
        self.assertTrue(self.say(handoff, host=CODEX, session="x2", at=self.now).handed_off, "200, within 7 days")
        late = "라" * 200
        self.say(late, host=CLAUDE, session="c3", at=self.now - timedelta(days=7, hours=1))
        self.assertFalse(self.say(late, host=CODEX, session="x3", at=self.now).handed_off, "more than 7 days")
        window = "마" * 40
        self.say(window, session="w1", at=self.now - timedelta(days=13, hours=23))
        self.assertIsNotNone(self.say(window, session="w2", at=self.now).found, "within 14 days")
        long = "바" * 1_200
        self.say(long, session="l1", at=self.now - timedelta(hours=1))
        self.assertNotIn("long", self.say(long, session="l2", at=self.now).found.flags, "1,200 is not over 1,200")

    def test_short_old_or_long_messages(self):
        self.say("배포는 금요일에만 하자", session="s1", at=self.now)
        self.assertEqual(self.rows(), [], "under 40 characters: nothing remembered")
        self.say(CONTEXT, session="s1", at=self.now - timedelta(days=15))
        self.assertIsNone(self.say(CONTEXT, session="s2", at=self.now).found, "more than 14 days apart")
        long = " ".join([CONTEXT] * 20)
        self.say(long, session="s3", at=self.now)
        self.assertIn("long", self.say(long, session="s4", at=self.now + timedelta(minutes=1)).found.flags)

    def test_only_a_signature_where_when_and_length_are_kept_for_14_days(self):
        self.say(CONTEXT, session="s1", at=self.now - timedelta(days=15))
        self.say(CONTEXT, session="s2", at=self.now)
        for signature, host, session, said_at, length in self.rows():
            self.assertRegex(signature, r"^[0-9a-f]{64}$")
            self.assertEqual((host, length), (CLAUDE, len(CONTEXT)))
        with closing(sqlite3.connect(self.control.path)) as db:
            columns = [row[1] for row in db.execute("PRAGMA table_info(capture_repeats)")]
        self.assertEqual(columns, ["signature", "host", "session_id", "said_at", "length"])
        upkeep(self.service, self.now)
        self.assertEqual([row[2] for row in self.rows()], ["s2"], "older than 14 days: gone")

    def test_long_text_typed_again_in_the_other_tool_is_counted_as_moved_by_hand(self):
        long = " ".join([CONTEXT] * 4)  # over 200 characters
        self.say(long, host=CLAUDE, session="c1", at=self.now - timedelta(days=1))
        self.say(long, host=CLAUDE, session="c2", at=self.now)  # the same tool: not a hand-off
        self.assertEqual(self.say(long, host=CODEX, session="x1", at=self.now).handed_off, True)
        self.assertFalse(self.say(long, host=CODEX, session="x1", at=self.now).handed_off, "counted once")
        self.say(CONTEXT, host=CLAUDE, session="c3", at=self.now)
        self.assertFalse(self.say(CONTEXT, host=CODEX, session="x2", at=self.now).handed_off, "under 200")

    def test_through_a_pass_and_turn_off_and_clear(self):
        self.control.set_capture_setting(f"capture.enabled.{CLAUDE}", "1")
        self.control.set_capture_setting(f"capture.consent.{CLAUDE}", json.dumps(
            {"version": 1, "at": (self.now - timedelta(days=1)).isoformat(), "backfill_days": 0}))
        folder = self.fixture.claude_dir / "projects" / "C--work-garden-planner"
        for minute, session in enumerate(("aaaaaaaa-0000-4000-8000-000000000001",
                                          "aaaaaaaa-0000-4000-8000-000000000002")):  # typed at two times
            _write(folder / f"{session}.jsonl", [_claude_user(
                CONTEXT, at=(self.now + timedelta(minutes=minute)).isoformat(), sessionId=session)])
        collect_once(self.service, host=CLAUDE, root=self.fixture.claude_dir, data_folder=self.data,
                     now=self.now + timedelta(minutes=20))
        found = [c for status in ("held", "pending") for c in self.control.capture_candidates(status=status)
                 if c.rule_id == "R8"]
        self.assertEqual([c.content for c in found], [CONTEXT])
        self.assertEqual(sorted(row[2] for row in self.rows() if row[2].startswith("aaaaaaaa")),
                         ["aaaaaaaa-0000-4000-8000-000000000001", "aaaaaaaa-0000-4000-8000-000000000002"])
        turn_off_and_clear(self.control, CLAUDE)
        self.assertEqual(self.rows(), [])

    def test_a_backup_keeps_no_repeat_and_no_file_position(self):
        self.say(CONTEXT, session="s1", at=self.now)
        self.control.save_capture_file({"file_key": "k", "host": CLAUDE, "session_id": "s1", "rel_path": "p.jsonl",
                                        "state": "active", "skip_reason": "", "read_offset": 10,
                                        "last_assistant_offset": None, "head_sha256": "", "size_seen": 10,
                                        "last_growth_at": None})
        destination = Path(self.temp.name) / "backups" / "b.sqlite3"
        destination.parent.mkdir()
        create_backup(self.database, destination, control=self.control.path)
        with closing(sqlite3.connect(pair_path(destination))) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM capture_repeats").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM capture_files").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
