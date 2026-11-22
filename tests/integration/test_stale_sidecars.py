# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""D-114 c (owner 2026-11-22): live database files and the -wal/-shm left beside them (synthetic data only).

The audit found one path in BIO CE that puts another file in place of a live database: restoring a backup
(``DesktopMemoryService._replace_database``). SQLite applies a -wal it finds beside a database to that database, so a
database file replaced while an earlier -wal stays would get the earlier pages laid over it (the canary below shows
SQLite doing so; its integrity check still says "ok"). The restore therefore refuses while a -wal or -shm remains.

- a new database made where an earlier one's -wal/-shm were left (the file itself deleted) starts empty and whole;
- a restore refuses while a -wal is left after BIO CE closed its own connection; it should leave the memories as they
  were, but when that -wal belongs to another database file it does not (D-127, expected failure, below).
"""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest

from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.storage.sidecars import LeftoverSidecarsError
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

SCOPE = MemoryScope("bio-ce-personal", "default")
SOURCE = SourceProvenance("t", "t")


def leave_sidecars(path: Path, saved: Path, count: int = 30) -> None:
    """A store with WAL frames not folded in yet; its -wal/-shm are copied aside while it is open."""
    store = SQLiteMemoryStore(path)
    for number in range(count):
        store.add(SCOPE, title=f"Old {number}", content=f"Old memory number {number}.", source=SOURCE)
    saved.mkdir(parents=True, exist_ok=True)
    for suffix in ("-wal", "-shm"):
        shutil.copy2(f"{path}{suffix}", saved / f"left{suffix}")
    store.close()


class StaleSidecarTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-sidecars-", ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_a_new_database_over_leftover_sidecars_starts_empty_and_whole(self):
        path = self.root / "data" / "memories.sqlite3"
        leave_sidecars(path, self.root / "saved")
        path.unlink()
        for suffix in ("-wal", "-shm"):
            shutil.copy2(self.root / "saved" / f"left{suffix}", f"{path}{suffix}")
        store = SQLiteMemoryStore(path)
        self.addCleanup(store.close)
        self.assertEqual(store.list_current(SCOPE, limit=100), ())
        store.add(SCOPE, title="New", content="The first memory of the new file.", source=SOURCE)
        self.assertEqual(len(store.list_current(SCOPE, limit=100)), 1)
        self.assertEqual(store._connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    # D-127's expected failure (a refused restore laid another file's -wal over the memories) moved to
    # tests/integration/test_foreign_sidecars.py when the owner approved the fix (2026-11-22): a rule change, the
    # reopen now refuses and changes nothing.

    def test_canary_sqlite_lays_a_leftover_wal_over_a_replaced_file(self):
        """Why BIO CE checks every open: SQLite itself applies an earlier database's -wal to a file put in its place.
        Rule change (D-127 fix, 2026-11-22): this canary uses a plain SQLite connection, because BIO CE's own open
        now refuses that -wal (tests/integration/test_foreign_sidecars.py)."""
        path = self.root / "data" / "memories.sqlite3"
        leave_sidecars(path, self.root / "saved")
        path.unlink()
        other = self.root / "other.sqlite3"
        with sqlite3.connect(other) as raw:
            raw.execute("CREATE TABLE z (a)")
        shutil.copy2(other, path)
        for suffix in ("-wal", "-shm"):
            shutil.copy2(self.root / "saved" / f"left{suffix}", f"{path}{suffix}")
        with self.assertRaises(LeftoverSidecarsError):
            SQLiteMemoryStore(path)
        with closing(sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)) as raw:
            self.assertEqual(raw.execute("SELECT COUNT(*) FROM memories").fetchone()[0], 30,
                             "the earlier pages came back over it")


if __name__ == "__main__":
    unittest.main()
