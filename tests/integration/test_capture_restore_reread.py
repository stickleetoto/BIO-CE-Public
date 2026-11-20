# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""A backup restored, then the same conversation files read again: no candidate twice (owner 2026-11-21).

A restore replaces the memories and keeps the live control file's candidates, file positions and signatures (a
backup keeps none of them, R2 §11.4). Whatever way the files are read again after it,

- the next pass, from the remembered positions;
- every position forgotten, so each file is read from its start;
- "Turn off and clear", then on again with the last 30 days read,

no sentence becomes a second candidate (the same signature twice), and none waits that was already decided:
approved before the backup (its memory is back), approved after it, or rejected."""

from __future__ import annotations

from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest

from bio_ce.capture.collector import run_pass, turn_off_and_clear, turn_on
from bio_ce.capture.judge import NEW, USER, Judgement
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.desktop import AppDataPaths, DesktopMemoryService
from tests.capture_fixtures import _claude_user, _write, make

CLAUDE = "claude-code"


class CaptureRestoreRereadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-restore-reread-")
        self.fixture = make(Path(self.temp.name) / "hosts")
        self.paths = AppDataPaths.under(Path(self.temp.name) / "app")
        self.database = self.paths.user_database
        self.service = DesktopMemoryService(self.database)
        self.control = ControlStore(control_database_for(self.database))
        self.control.create_grant("claude")
        # A third sentence to decide (approved before the backup, rejected, approved after it); the file stays an
        # hour old, so its session is quiet.
        _write(self.fixture.claude_file, [_claude_user("앞으로 커밋 메시지는 영어로 써", at="2026-12-02T09:02:00Z")],
               append=True)
        hour_ago = time.time() - 3600
        os.utime(self.fixture.claude_file, (hour_ago, hour_ago))
        self.control.set_capture_setting(f"capture.enabled.{CLAUDE}", "1")
        self.control.set_capture_setting(f"capture.consent.{CLAUDE}", json.dumps(
            {"version": 1, "at": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),
             "backfill_days": 0}))

    def tearDown(self) -> None:
        self.control.close()
        self.service.close()
        self.temp.cleanup()

    def collect(self) -> int:
        return run_pass(self.database, {CLAUDE: self.fixture.claude_dir}, [CLAUDE])

    def capture(self):
        return self.service.capture(self.control, self.control.spaces())

    def rows(self) -> list[tuple[int, str, str, str]]:
        with closing(sqlite3.connect(self.control.path)) as db:
            return db.execute("SELECT candidate_id, signature, status, content FROM capture_candidates "
                              "ORDER BY candidate_id").fetchall()

    def read_through(self) -> bool:
        """The conversation file's position is at its end again: the pass read all of it."""
        with closing(sqlite3.connect(self.control.path)) as db:
            offsets = [row[0] for row in db.execute("SELECT read_offset FROM capture_files WHERE rel_path LIKE ?",
                                                    (f"%{self.fixture.claude_file.name}",))]
        return offsets == [self.fixture.claude_file.stat().st_size]

    def waiting(self) -> list[str]:
        return [content for _id, _signature, status, content in self.rows() if status in ("held", "pending")]

    def assert_no_candidate_twice(self, decided: set[str]) -> None:
        twice = [signature for signature, count in Counter(row[1] for row in self.rows()).items() if count > 1]
        self.assertEqual(twice, [], "a sentence became a second candidate")
        self.assertEqual(sorted(set(self.waiting()) & decided), [], "a decided candidate is waiting again")

    def test_reading_the_files_again_after_a_restore_makes_no_candidate_twice(self):
        self.assertGreaterEqual(self.collect(), 3)
        first = [(row[0], row[3]) for row in self.rows() if row[2] in ("held", "pending")]
        self.assertGreaterEqual(len(first), 3, first)
        (before_id, before), (rejected_id, rejected), (after_id, after) = first[:3]
        capture = self.capture()
        capture.approve(before_id, Judgement(NEW, USER, None, None, False, title="Before the backup",
                                             content=before))
        capture.reject(rejected_id)
        backup = Path(self.temp.name) / "backups" / "b.sqlite3"
        backup.parent.mkdir()
        self.service.create_backup(backup)
        capture.approve(after_id, Judgement(NEW, USER, None, None, False, title="After the backup", content=after))
        made = len(self.rows())

        self.service.restore_backup(backup, control=self.control)
        titles = {memory.title for memory in self.service.list(limit=100)}
        self.assertIn("Before the backup", titles)
        self.assertNotIn("After the backup", titles, "the backup is older than this approval")
        decided = {before, rejected, after}

        self.assertEqual(self.collect(), 0, "the next pass: from the remembered positions")
        self.assertEqual(len(self.rows()), made)
        self.assert_no_candidate_twice(decided)

        with closing(sqlite3.connect(self.control.path)) as db, db:
            db.execute("DELETE FROM capture_files")  # every position forgotten: each file is read from its start
        self.assertEqual(self.collect(), 0, "read from the start")
        self.assertTrue(self.read_through(), "the file was read again")
        self.assertEqual(len(self.rows()), made)
        self.assert_no_candidate_twice(decided)

        turn_off_and_clear(self.control, CLAUDE)
        turn_on(self.control, CLAUDE, self.fixture.claude_dir, backfill_days=30)
        self.collect()
        self.assertTrue(self.read_through(), "the file was read again")
        self.assert_no_candidate_twice(decided)
        for content in decided:
            self.assertNotIn(content, self.waiting())


if __name__ == "__main__":
    unittest.main()
