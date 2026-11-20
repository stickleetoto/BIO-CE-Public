# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Turning collection on, pausing, and off (design R2 §9.2-§9.3), on the C0 synthetic files.

- turning on records the consent (its version, time, and where to start) and only then reads;
- what is said during a pause is never read, also after it ends (D13);
- turning off keeps candidates and positions; turning on again skips what was said while off;
- "turn off and clear" removes the host's waiting candidates and positions, keeps decided ones, and asks again;
- each pass that ran leaves one activity entry with counts only."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest

from bio_ce.capture.collector import (
    CONSENT_VERSION,
    collect_once,
    pause,
    record_run,
    resume,
    turn_off,
    turn_off_and_clear,
    turn_on,
)
from bio_ce.capture.judge import NEW, USER, Judgement
from bio_ce.capture.service import CaptureService
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from tests.capture_fixtures import _claude_user, _write, make

CLAUDE = "claude-code"


class CaptureSwitchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-switch-")
        self.fixture = make(Path(self.temp.name))
        self.data = Path(self.temp.name) / "data"
        self.store = SQLiteMemoryStore(self.data / "memories.sqlite3")
        self.control = ControlStore(control_database_for(self.data / "memories.sqlite3"))
        # Capture follows the tool's connection (R2 §9.2): both tools are connected, Read only.
        for host in ("claude", "codex"):
            self.control.create_grant(host)
        self.service = CaptureService(self.store, self.control, self.control.spaces())
        self.root = self.fixture.claude_dir

    def tearDown(self) -> None:
        self.store.close()
        self.control.close()
        self.temp.cleanup()

    def collect(self, now=None):
        result = collect_once(self.service, host=CLAUDE, root=self.root, data_folder=self.data,
                              now=now or datetime.now(timezone.utc) + timedelta(minutes=16))  # R2 §7.1: quiet
        record_run(self.control, CLAUDE, result)
        return result

    def say(self, text: str) -> None:
        _write(self.fixture.claude_file, [_claude_user(text, at=datetime.now(timezone.utc).isoformat())],
               append=True)

    def pending(self) -> list[str]:
        return [c.content for c in self.control.capture_candidates(status="pending")]

    def test_turning_on_records_the_consent_then_reads(self):
        self.assertEqual(self.collect().skipped, "off")
        turn_on(self.control, CLAUDE, self.root, backfill_days=0)
        consent = json.loads(self.control.capture_setting(f"capture.consent.{CLAUDE}"))
        self.assertEqual((consent["version"], consent["backfill_days"]), (CONSENT_VERSION, 0))
        self.assertEqual(self.collect().skipped, "")
        with self.assertRaises(ValueError):
            turn_on(self.control, CLAUDE, self.root, backfill_days=7)

    def test_what_is_said_during_a_pause_is_never_read(self):
        turn_on(self.control, CLAUDE, self.root, backfill_days=0)
        self.collect()
        pause(self.control, datetime.now(timezone.utc) + timedelta(hours=1))
        self.say("다크 모드는 별로야")
        self.assertEqual(self.collect().skipped, "paused")
        resume(self.control, {CLAUDE: self.root})
        self.say("탭은 안 씀")
        self.collect()
        self.assertEqual(self.pending(), ["탭은 안 씀"])

    def test_off_keeps_everything_and_on_again_skips_what_was_said_while_off(self):
        turn_on(self.control, CLAUDE, self.root, backfill_days=0)
        self.collect()
        self.say("다크 모드는 별로야")
        self.collect()
        turn_off(self.control, CLAUDE)
        self.say("탭은 안 씀")
        self.assertEqual(self.collect().skipped, "off")
        turn_on(self.control, CLAUDE, self.root, backfill_days=0)
        self.say("v0.5는 12월 30일로 가자")
        self.collect()
        self.assertEqual(sorted(self.pending()), sorted(["다크 모드는 별로야", "v0.5는 12월 30일로 가자"]))

    def test_off_and_clear_removes_waiting_candidates_and_positions_and_asks_again(self):
        turn_on(self.control, CLAUDE, self.root, backfill_days=0)
        self.collect()
        self.say("다크 모드는 별로야")
        self.say("탭은 안 씀")
        self.collect()
        approved = next(c for c in self.control.capture_candidates(status="pending") if c.content == "탭은 안 씀")
        self.service.approve(approved.candidate_id, Judgement(NEW, USER, title="Tabs", content="탭은 안 씀"))
        removed = turn_off_and_clear(self.control, CLAUDE)
        self.assertEqual(removed[0], 1)
        self.assertGreaterEqual(removed[1], 1)
        self.assertEqual(self.pending(), [])
        self.assertEqual(self.control.capture_candidate(approved.candidate_id).status, "approved")
        self.assertIsNone(self.control.capture_setting(f"capture.consent.{CLAUDE}"))
        self.assertEqual(self.control.capture_files_of(CLAUDE), [])

    def test_a_paused_or_disconnected_connection_stops_capture(self):
        turn_on(self.control, CLAUDE, self.root, backfill_days=0)
        self.control.pause_all()
        self.assertEqual(self.collect().skipped, "connection paused")
        for grant in self.control.grants():
            if grant.host == "claude":
                self.control.revoke(grant.connection_id)
        self.assertEqual(self.collect().skipped, "disconnected")

    def test_each_pass_leaves_one_activity_entry_with_counts_only(self):
        turn_on(self.control, CLAUDE, self.root, backfill_days=30)
        self.collect()
        entries = [entry for entry in self.control.recent_activity(limit=50) if entry.action == "capture-run"]
        self.assertEqual(len(entries), 1)
        self.assertIsNone(entries[0].title)
        self.assertGreater(entries[0].detail["candidates"], 0)
        self.assertNotIn("다크", json.dumps(entries[0].detail, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
