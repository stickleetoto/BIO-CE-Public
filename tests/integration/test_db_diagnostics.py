# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""D-114 a (owner 2026-11-22: "watch with the device on"): where a database error happens, BIO CE records what is
needed to tell later what went wrong, and nothing of what the memories say (synthetic data only).

- the SQLite extended error code and its name, and SQLite's own message (no SQL values, capped);
- whether the database, -wal and -shm exist, their sizes and modification times;
- the process and thread;
- one JSON line in the data folder's ``runtime/diagnostics/db-errors.jsonl`` and the log; never memory text;
- normal conditions are not recorded: a revision conflict (constraint), a busy or locked file.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest

from bio_ce.core.models import MemoryScope, RevisionConflictError, SourceProvenance
from bio_ce.db_diagnostics import DIAGNOSTICS_FILE, diagnostics_path
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

SCOPE = MemoryScope("bio-ce-personal", "default")
SECRET_TEXT = "zebra-text-5521 the user's private note"


class DatabaseDiagnosticsTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-diag-", ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.database = Path(temp.name) / "data" / "memories.sqlite3"

    def lines(self) -> list[dict]:
        path = diagnostics_path(self.database)
        if not path.is_file():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def corrupt(self) -> None:
        """A database whose table pages are garbage (as a malformed file looks to SQLite)."""
        store = SQLiteMemoryStore(self.database)
        for number in range(40):
            store.add(SCOPE, title=f"Memory {number}", content=f"{SECRET_TEXT} {number}",
                      source=SourceProvenance("t", "t"))
        store.close()
        with open(self.database, "r+b") as handle:
            handle.seek(4096)
            handle.write(os.urandom(4096 * 6))

    def test_a_malformed_database_is_recorded_without_memory_text(self):
        self.corrupt()
        store = SQLiteMemoryStore(self.database)
        self.addCleanup(store.close)
        with self.assertRaises(sqlite3.DatabaseError):
            for _ in range(3):  # a read or a write meets the garbage pages
                store.add(SCOPE, title="New", content=SECRET_TEXT, source=SourceProvenance("t", "t"))
                store.list_current(SCOPE, limit=100)
        (line, *_rest) = self.lines()
        self.assertEqual(line["file"], "memories.sqlite3")
        self.assertIn(line["where"], ("memories.write", "memories.read"))
        self.assertTrue(line["sqlite_errorname"].startswith("SQLITE_"), line)
        self.assertIsInstance(line["sqlite_errorcode"], int)
        self.assertEqual((line["pid"], line["thread"]), (os.getpid(), threading.current_thread().name))
        for name in ("db", "wal", "shm"):
            self.assertIn("exists", line["files"][name])
        self.assertTrue(line["files"]["db"]["exists"])
        self.assertIsInstance(line["files"]["db"]["size"], int)
        self.assertNotIn("zebra-text-5521", diagnostics_path(self.database).read_text(encoding="utf-8"))
        self.assertEqual(diagnostics_path(self.database).name, DIAGNOSTICS_FILE)

    def test_a_revision_conflict_is_not_an_error_to_record(self):
        store = SQLiteMemoryStore(self.database)
        self.addCleanup(store.close)
        made = store.add(SCOPE, title="One", content="text", source=SourceProvenance("t", "t"))
        with self.assertRaises(RevisionConflictError):
            store.add(SCOPE, title="One", content="text", source=SourceProvenance("t", "t"), memory_id=made.memory_id)
        self.assertEqual(self.lines(), [])


if __name__ == "__main__":
    unittest.main()
