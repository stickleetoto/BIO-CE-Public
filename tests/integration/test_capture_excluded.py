# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Design R2 §3.3 "excluded folders": a conversation whose working folder is under a folder the user excluded in
Settings is never used — no candidate, no remembered repeat — and the folder is kept as its ``folder_key`` hash with
only its last name as a label (like a space's linked folders), never its path."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from bio_ce.capture.collector import collect_once, exclude_folder, excluded_folders, include_folder
from bio_ce.capture.service import CaptureService
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.spaces import folder_key
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from tests.capture_fixtures import make

CLAUDE, CODEX = "claude-code", "codex"


class CaptureExcludedFolderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-excluded-")
        self.fixture = make(Path(self.temp.name))
        self.data = Path(self.temp.name) / "data"
        self.store = SQLiteMemoryStore(self.data / "memories.sqlite3")
        self.control = ControlStore(control_database_for(self.data / "memories.sqlite3"))
        for host in ("claude", "codex"):
            self.control.create_grant(host)
        self.service = CaptureService(self.store, self.control, self.control.spaces())
        for host in (CLAUDE, CODEX):  # the last 30 days: the fixture's conversations are read
            self.control.set_capture_setting(f"capture.enabled.{host}", "1")
            self.control.set_capture_setting(f"capture.consent.{host}", json.dumps(
                {"version": 1, "at": datetime.now(timezone.utc).isoformat(), "backfill_days": 30}))

    def tearDown(self) -> None:
        self.store.close()
        self.control.close()
        self.temp.cleanup()

    def collect(self, host: str):
        root = self.fixture.claude_dir if host == CLAUDE else self.fixture.codex_home
        return collect_once(self.service, host=host, root=root, data_folder=self.data,
                            now=datetime.now(timezone.utc) + timedelta(minutes=20))

    def found(self) -> list:
        return [c for status in ("held", "pending", "duplicate") for c in self.control.capture_candidates(status=status)]

    def test_a_conversation_under_an_excluded_folder_is_not_used(self):
        key = exclude_folder(self.control, r"C:\Work")  # the fixture's conversations are in C:\work\garden-planner
        self.assertEqual(key, folder_key(r"c:\work"))
        for host in (CLAUDE, CODEX):
            result = self.collect(host)
            self.assertGreater(result.said, 0, host)
            self.assertEqual(result.candidates, 0, host)
            self.assertEqual(result.excluded, result.said, host)
        self.assertEqual(self.found(), [])
        with closing(sqlite3.connect(self.control.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM capture_repeats").fetchone()[0], 0)

    def test_another_folder_does_not_stop_it(self):
        exclude_folder(self.control, r"C:\work\other-project")
        self.assertGreater(self.collect(CLAUDE).candidates, 0)

    def test_only_a_hash_and_the_last_name_are_kept_and_it_can_be_taken_back(self):
        key = exclude_folder(self.control, r"C:\Users\someone\secret-project")
        self.assertEqual(excluded_folders(self.control), [(key, "secret-project")])
        stored = self.control.capture_setting("capture.excluded_folders") or ""
        self.assertNotIn("someone", stored)
        self.assertNotIn("Users", stored)
        self.assertEqual(exclude_folder(self.control, r"c:\users\someone\secret-project\\"), key, "the same folder")
        self.assertEqual(len(excluded_folders(self.control)), 1)
        include_folder(self.control, key)
        self.assertEqual(excluded_folders(self.control), [])

    def test_the_label_is_the_last_name_as_written_never_a_path(self):
        """Review 2026-11-21: the label kept its letters' case only lower-cased, and a share root kept its path."""
        for folder, label in ((r"C:\Work\MyProject", "MyProject"), (r"\\fileserver\TeamShare", "TeamShare"),
                              (r"\\fileserver\TeamShare\Plans" + "\\", "Plans"), ("D:\\", "D:")):
            key = exclude_folder(self.control, folder)
            self.assertEqual(dict(excluded_folders(self.control))[key], label, folder)
        self.assertNotIn("fileserver", self.control.capture_setting("capture.excluded_folders"))


if __name__ == "__main__":
    unittest.main()
