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

from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest

from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.desktop import AppDataPaths, DesktopMemoryService
from bio_ce.storage.backup import BackupConflictError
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

    @unittest.expectedFailure  # D-127 (2026-11-22): a reproduced data-loss candidate, not fixed (report top)
    def test_a_refused_restore_never_lays_another_files_wal_over_the_memories(self):
        """D-127: the restore refuses while a -wal is left (right), but then opens the live file again with that
        -wal beside it; when the -wal belongs to another database file (no BIO CE path makes one; a hand copy or a
        sync tool could), SQLite lays its pages over the memories and the memory in use is gone. Expected failure
        until the owner decides; an unexpected pass fails the run."""
        paths = AppDataPaths.under(str(self.root))
        service = DesktopMemoryService(paths.user_database)
        self.addCleanup(service.close)
        kept = service.add(title="Live", content="The memory in use now.", source_ref="t")
        backup = self.root / "backup.sqlite3"
        service.create_backup(backup)
        leave_sidecars(self.root / "other" / "memories.sqlite3", self.root / "saved")
        original_close = service._store.close

        def close_then_a_wal_is_left():  # another program's -wal beside the file once BIO CE closed its own
            original_close()
            shutil.copy2(self.root / "saved" / "left-wal", f"{paths.user_database}-wal")
        service._store.close = close_then_a_wal_is_left
        with self.assertRaises(BackupConflictError):
            service.restore_backup(backup)
        self.assertEqual(service.read(kept.memory_id).content, "The memory in use now.")
        self.assertEqual(service.count(), 1, "nothing replaced, nothing laid over it")

    def test_canary_sqlite_lays_a_leftover_wal_over_a_replaced_file(self):
        """Why the restore refuses: SQLite applies an earlier database's -wal to a file put in its place."""
        path = self.root / "data" / "memories.sqlite3"
        leave_sidecars(path, self.root / "saved")
        path.unlink()
        other = self.root / "other.sqlite3"
        with sqlite3.connect(other) as raw:
            raw.execute("CREATE TABLE z (a)")
        shutil.copy2(other, path)
        for suffix in ("-wal", "-shm"):
            shutil.copy2(self.root / "saved" / f"left{suffix}", f"{path}{suffix}")
        store = SQLiteMemoryStore(path)
        self.addCleanup(store.close)
        self.assertEqual(len(store.list_current(SCOPE, limit=100)), 30, "the earlier pages came back over it")


if __name__ == "__main__":
    unittest.main()
