# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""BIO CE checkpoints its own -wal (D-127 follow-up: ``wal_autocheckpoint`` 0). Owner 2026-11-24: is that safe?

- a long write session keeps the -wal bounded, and each checkpoint's numbers (bytes before and after, frames folded,
  whether a reader held it back) are logged in ``runtime/diagnostics/wal.jsonl``;
- a reader that holds a snapshot a long time lets the -wal grow (as SQLite's own checkpoint did), and once it lets go
  the -wal stops growing and a normal close empties it;
- going back to v0.4.4-rc4 and up again with the session records and the token in place;
- another SQLite program (a database browser) reading or writing the same file.

Synthetic data only.
"""

from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest

from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.storage import sidecars
from bio_ce.storage.sidecars import LeftoverSidecarsError
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

ROOT = Path(__file__).resolve().parents[2]
SCOPE = MemoryScope("bio-ce-personal", "default")
SOURCE = SourceProvenance("user-entered", "t")
TEXT = "A memory long enough to take a few pages in the file and its search index. " * 12
MB = 1024 * 1024


def wal_bytes(database: Path) -> int:
    path = Path(f"{database}-wal")
    return path.stat().st_size if path.exists() else 0


def wal_log(database: Path) -> list[dict]:
    path = database.parent / "runtime" / "diagnostics" / "wal.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


class _Fixture(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-wal-", ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.database = self.root / "data" / "memories.sqlite3"
        store = SQLiteMemoryStore(self.database)
        store.add(SCOPE, title="First", content="The first memory.", source=SOURCE)
        store.close()


class BoundTests(_Fixture):
    def test_a_long_write_session_keeps_the_wal_bounded_and_logs_its_size(self):
        store = SQLiteMemoryStore(self.database)
        self.addCleanup(store.close)
        largest = 0
        for number in range(1500):
            store.add(SCOPE, title=f"Long {number}", content=f"{number}: {TEXT}", source=SOURCE)
            largest = max(largest, wal_bytes(self.database))
        self.assertLess(largest, 12 * MB, f"the -wal stayed bounded (largest {largest} bytes)")
        lines = wal_log(self.database)
        self.assertGreaterEqual(len(lines), 10, "a checkpoint at least every 100 writes, each logged")
        for line in lines:
            self.assertEqual(line["file"], "memories.sqlite3")
            for key in ("wal_bytes_before", "wal_bytes_after", "frames", "folded", "busy"):
                self.assertIsInstance(line[key], int, key)
        self.assertNotIn(TEXT[:20], json.dumps(lines), "numbers only, never what a memory says")

    def test_a_reader_holding_a_snapshot_lets_it_grow_then_it_stops_and_a_close_empties_it(self):
        store = SQLiteMemoryStore(self.database)
        reader = sqlite3.connect(f"file:{self.database.as_posix()}?mode=ro", uri=True, isolation_level=None)
        self.addCleanup(reader.close)
        reader.execute("BEGIN")
        reader.execute("SELECT COUNT(*) FROM memories").fetchone()  # held for the whole run
        for number in range(400):
            store.add(SCOPE, title=f"Held {number}", content=f"{number}: {TEXT}", source=SOURCE)
        held = wal_bytes(self.database)
        self.assertTrue(any(line["busy"] or line["folded"] < line["frames"] for line in wal_log(self.database)),
                        "the log shows the reader held the checkpoint back")
        reader.execute("COMMIT")
        sizes = []
        for number in range(250):
            store.add(SCOPE, title=f"After {number}", content=f"{number}: {TEXT}", source=SOURCE)
            sizes.append(wal_bytes(self.database))
        # D-153 (owner 2026-11-28): held back once, BIO CE tries again every CHECKPOINT_RETRY_COMMITS commits, so the
        # -wal grows for at most that many writes after the reader lets go. Their bytes vary (300 runs: 0.82 to
        # 1.11 MB in all for 10 writes), so a byte bound here failed now and then; the number of writes is the rule.
        retry = sidecars.CHECKPOINT_RETRY_COMMITS
        grew = [index for index, size in enumerate(sizes) if size > (sizes[index - 1] if index else held)]
        self.assertTrue(grew, "it grew right after the reader let go (frames were still held)")
        self.assertLess(grew[-1], retry, f"it stopped growing within {retry} writes of the reader letting go "
                                         f"(it last grew at write {grew[-1] + 1})")
        self.assertEqual(sizes[-1], sizes[100], "and the -wal is reused from then on")
        store.close()
        reader.close()
        self.assertEqual(wal_bytes(self.database), 0, "a normal close empties it")
        self.assertEqual(wal_log(self.database)[-1]["wal_bytes_after"], 0)


RC4_SCRIPT = r"""
import sys
sys.path.insert(0, sys.argv[1])
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
store = SQLiteMemoryStore(sys.argv[2])
for number in range(int(sys.argv[3])):
    store.add(MemoryScope('bio-ce-personal', 'default'), title=f'By rc4 {number}', content='Written by v0.4.4-rc4. ' * 30,
              source=SourceProvenance('user-entered', 'rc4'))
store.close()
"""


class Rc4RoundTripTests(_Fixture):
    def rc4_src(self) -> Path:
        tag = "v0.4.4-rc4"
        known = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--verify", "--quiet", f"{tag}^{{commit}}"],
                               capture_output=True, text=True, timeout=30)
        if known.returncode:
            self.skipTest(f"{tag} is not in this clone")
        archive = self.root / "rc4.tar"
        subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar", "-o", str(archive), tag, "src"],
                       check=True, timeout=60)
        with tarfile.open(archive) as bundle:
            bundle.extractall(self.root / "rc4", filter="data")
        return self.root / "rc4" / "src"

    def test_back_to_rc4_and_up_again_with_the_records_and_the_token(self):
        src = self.rc4_src()
        store = SQLiteMemoryStore(self.database)
        for number in range(150):
            store.add(SCOPE, title=f"By 0.4.5 {number}", content=TEXT, source=SOURCE)
        token = sidecars.identity(self.database).token
        store.close()
        self.assertNotEqual(token, 0)
        completed = subprocess.run([sys.executable, "-c", RC4_SCRIPT, str(src), str(self.database), "1200"],
                                   capture_output=True, text=True, timeout=300)  # past rc4's own checkpoint
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(sidecars.identity(self.database).token, token, "rc4 keeps the token")
        self.assertEqual(len(titles(self.database)), 1 + 150 + 1200)
        store = SQLiteMemoryStore(self.database)  # up again: the file rc4 changed is recorded afresh
        store.add(SCOPE, title="Up again", content="Written after going back up.", source=SOURCE)
        store.close()
        self.assertIn("Up again", titles(self.database))


def titles(database: Path) -> list[str]:
    store = SQLiteMemoryStore(database, read_only=True)
    try:
        found, offset = [], 0
        while True:
            page = store.list_current(SCOPE, limit=500, offset=offset)
            found += [r.title for r in page]
            if len(page) < 500:
                return found
            offset += 500
    finally:
        store.close()


class OtherProgramTests(_Fixture):
    """A database browser or the sqlite3 shell, with SQLite's own settings (its automatic checkpoint on)."""

    def other(self, *, read_only: bool = False) -> sqlite3.Connection:
        uri = f"file:{self.database.as_posix()}" + ("?mode=ro" if read_only else "")
        connection = sqlite3.connect(uri, uri=True, isolation_level=None)
        self.addCleanup(connection.close)
        return connection

    def test_it_reads_while_bio_ce_writes(self):
        other = self.other(read_only=True)
        store = SQLiteMemoryStore(self.database)
        self.addCleanup(store.close)
        for number in range(300):
            store.add(SCOPE, title=f"W {number}", content=TEXT, source=SOURCE)
            if number % 50 == 0:
                other.execute("SELECT COUNT(*) FROM memories").fetchone()
        self.assertEqual(other.execute("SELECT COUNT(*) FROM memories").fetchone()[0], 301)

    def test_it_writes_and_closes_then_bio_ce_opens(self):
        other = self.other()
        other.execute("CREATE TABLE IF NOT EXISTS other_notes (x)")
        for number in range(3000):  # past SQLite's own checkpoint: the file changes without BIO CE's record
            other.execute("INSERT INTO other_notes VALUES (?)", (TEXT,))
        other.close()
        self.assertIn("First", titles(self.database))
        store = SQLiteMemoryStore(self.database)
        store.add(SCOPE, title="After the other program", content="Written after it closed.", source=SOURCE)
        store.close()

    def test_it_writes_and_bio_ce_writes_while_it_stays_open(self):
        other = self.other()
        other.execute("CREATE TABLE IF NOT EXISTS other_notes (x)")
        store = SQLiteMemoryStore(self.database)
        self.addCleanup(store.close)
        for number in range(1500):
            other.execute("INSERT INTO other_notes VALUES (?)", (TEXT,))
            if number % 10 == 0:
                store.add(SCOPE, title=f"Both {number}", content=TEXT, source=SOURCE)
        self.assertEqual(len([t for t in titles(self.database) if t.startswith("Both")]), 150)

    def test_its_frames_while_it_stays_open_are_its_live_log_and_bio_ce_opens(self):
        """The other program still has the file open: SQLite's own lock in the -shm says its -wal is live (a file
        merely held open, by a scanner, doesn't take that lock: test_foreign_sidecars)."""
        other = self.other()
        other.execute("CREATE TABLE IF NOT EXISTS other_notes (x)")
        other.execute("INSERT INTO other_notes VALUES ('x')")
        self.assertTrue(sidecars.sqlite_connection_open(self.database))
        store = SQLiteMemoryStore(self.database)
        self.addCleanup(store.close)
        self.assertEqual(store._connection.execute("SELECT COUNT(*) FROM other_notes").fetchone()[0], 1)

    def test_its_frames_left_behind_when_it_was_killed_are_not_applied(self):
        """Killed with its frames in the -wal and nothing open: no BIO CE session and no live connection vouch for
        them, so BIO CE opens nothing (the refusal screen); what it wrote stays in the -wal for the person."""
        script = ("import os, sqlite3, sys\n"
                  "c = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
                  "c.execute('PRAGMA wal_autocheckpoint = 0')\n"
                  "c.execute('CREATE TABLE IF NOT EXISTS other_notes (x)')\n"
                  "c.execute(\"INSERT INTO other_notes VALUES ('x')\")\n"
                  "os._exit(9)\n")
        completed = subprocess.run([sys.executable, "-c", script, str(self.database)], capture_output=True,
                                   text=True, timeout=60)
        self.assertEqual(completed.returncode, 9, completed.stderr)
        self.assertFalse(sidecars.sqlite_connection_open(self.database))
        with self.assertRaises(LeftoverSidecarsError):
            SQLiteMemoryStore(self.database)


if __name__ == "__main__":
    unittest.main()
