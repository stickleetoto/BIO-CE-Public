# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""One collection pass (design R2 §3.1-§3.3), on the C0 synthetic conversation files.

- off, no consent, or paused: nothing is read and nothing is kept; a second collector waits for the first;
- "only from now on": what was said before consent is never read; what is said after becomes candidates;
- a file made after consent is read from its start; "include the last 30 days" reads the older files too;
- a second pass finds nothing new (positions are kept), and the same sentence again only counts;
- Codex: only user threads; other threads are marked skipped;
- the control file keeps positions, hashes and candidates, never a text nobody typed (markers) nor any position
  row with text; the memories file is never written by a pass."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest

from bio_ce.capture.collector import collect_once
from bio_ce.capture.service import CaptureService
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from tests.capture_fixtures import MARK, _claude_user, _write, append_claude, make

CLAUDE, CODEX = "claude-code", "codex"


class CollectorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-collect-")
        root = Path(self.temp.name)
        self.fixture = make(root)
        self.data = root / "data"
        self.database = self.data / "memories.sqlite3"
        self.store = SQLiteMemoryStore(self.database)
        self.control = ControlStore(control_database_for(self.database))
        # Capture follows the tool's connection (R2 §9.2): both tools are connected, Read only.
        for host in ("claude", "codex"):
            self.control.create_grant(host)
        self.service = CaptureService(self.store, self.control, self.control.spaces())

    def tearDown(self) -> None:
        self.store.close()
        self.control.close()
        self.temp.cleanup()

    def turn_on(self, host: str, *, at: datetime | None = None, backfill: int = 0) -> datetime:
        at = at or datetime.now(timezone.utc) + timedelta(seconds=1)
        self.control.set_capture_setting(f"capture.enabled.{host}", "1")
        self.control.set_capture_setting(f"capture.consent.{host}", json.dumps(
            {"version": 1, "at": at.isoformat(), "backfill_days": backfill}))
        return at

    def collect(self, host: str = CLAUDE, now: datetime | None = None):
        root = self.fixture.claude_dir if host == CLAUDE else self.fixture.codex_home
        return collect_once(self.service, host=host, root=root, data_folder=self.data,
                            now=now or datetime.now(timezone.utc) + timedelta(minutes=1))

    def candidates(self) -> list:
        return self.control.capture_candidates(status="pending") + self.control.capture_candidates(status="held")

    def rows(self) -> str:
        digest = hashlib.sha256()
        with closing(sqlite3.connect(f"file:{self.database.as_posix()}?mode=ro", uri=True)) as db:
            for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE "
                                      "'sqlite_%' ORDER BY name").fetchall():
                for row in sorted(repr(row) for row in db.execute(f'SELECT * FROM "{name}"')):
                    digest.update(f"{name}:{row}".encode())
        return digest.hexdigest()

    def test_off_no_consent_or_paused_reads_nothing(self):
        self.assertEqual(self.collect().skipped, "off")
        self.control.set_capture_setting(f"capture.enabled.{CLAUDE}", "1")
        self.assertEqual(self.collect().skipped, "no consent")
        self.turn_on(CLAUDE)
        self.control.set_capture_setting("capture.paused_until",
                                         (datetime.now(timezone.utc) + timedelta(days=1)).isoformat())
        self.assertEqual(self.collect().skipped, "paused")
        with closing(sqlite3.connect(self.control.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM capture_files").fetchone()[0], 0)
        self.assertEqual(self.candidates(), [])

    def test_a_second_collector_waits(self):
        self.turn_on(CLAUDE)
        lock = self.data / "runtime" / "capture.lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(str(os.getppid()), encoding="ascii")  # a live process that is not this one
        self.assertEqual(self.collect().skipped, "busy")
        lock.write_text("999999", encoding="ascii")  # gone: taken over
        self.assertEqual(self.collect().skipped, "")

    def test_only_from_now_on_then_what_is_said_after(self):
        self.turn_on(CLAUDE)
        first = self.collect()
        self.assertEqual((first.said, first.candidates), (0, 0))
        append_claude(self.fixture)  # "ㅇㅇ 그렇게 하자, v0.5는 12월 30일로 가자"
        second = self.collect()
        self.assertEqual(second.said, 1)
        (candidate,) = self.candidates()
        self.assertEqual(candidate.rule_id, "R4b")
        self.assertEqual(self.collect().said, 0, "positions are kept")

    def test_a_file_made_after_consent_is_read_from_its_start(self):
        self.turn_on(CLAUDE, at=datetime.now(timezone.utc))  # after the fixture files were made
        self.collect()
        time.sleep(0.05)
        new = self.fixture.claude_dir / "projects" / "C--work-garden-planner" / "22222222-new.jsonl"
        _write(new, [_claude_user("다크 모드는 별로야", origin={"kind": "human"})])
        result = self.collect()
        self.assertEqual(result.said, 1)
        self.assertEqual([c.content for c in self.candidates()], ["다크 모드는 별로야"])

    def test_the_last_30_days_reads_older_files_too(self):
        self.turn_on(CLAUDE, backfill=30)
        result = self.collect()
        found = {(c.rule_id, c.content) for c in self.candidates()}
        self.assertIn(("R3", "다크 모드는 별로야"), found)
        self.assertIn(("R9a", "Ship on Monday after review."), found)
        self.assertEqual(result.candidates, len(found))
        again = self.collect()
        self.assertEqual((again.said, again.candidates), (0, 0))

    def test_codex_reads_user_threads_and_marks_the_others_skipped(self):
        self.turn_on(CODEX, backfill=30)
        self.collect(CODEX)
        self.assertIn("탭은 안 씀", {c.content for c in self.candidates()})
        with closing(sqlite3.connect(self.control.path)) as db:
            states = sorted(row[0] for row in db.execute("SELECT state FROM capture_files WHERE host = 'codex'"))
        self.assertEqual(states, ["active", "active", "skipped", "skipped"])

    def test_the_control_file_keeps_no_text_nobody_typed_and_memories_are_untouched(self):
        before = self.rows()
        self.turn_on(CLAUDE, backfill=30)
        self.turn_on(CODEX, backfill=30)
        self.collect()
        self.collect(CODEX)
        self.control.checkpoint()
        raw = self.control.path.read_bytes()
        wal = self.control.path.with_name(self.control.path.name + "-wal")
        raw += wal.read_bytes() if wal.exists() else b""
        self.assertNotIn(MARK.encode(), raw)
        with closing(sqlite3.connect(self.control.path)) as db:
            positions = repr(db.execute("SELECT * FROM capture_files").fetchall())
        for text in self.fixture.person[CLAUDE] + self.fixture.person[CODEX]:
            self.assertNotIn(text, positions)
        self.assertEqual(self.rows(), before, "a pass never writes the memories file")


if __name__ == "__main__":
    unittest.main()
