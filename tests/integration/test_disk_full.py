"""A full drive (owner 2026-11-24 item 6 ③): save, revise, import, backup, capture, and the D-127 checkpoint path.

The invariants: the action fails with a clear error; the memories and their revision history are as they were; once
there is room again, the same action works. A path that breaks one is not fixed here: it is an expected failure
(strict), reported at the top of the report.

How "full" is made (no real full drive on this PC without administrator rights; the small virtual drive is a
separate run): SQLite can't grow the data files (``max_page_count`` at their size now, which gives SQLite's own
"database or disk is full"), and any file BIO CE creates or replaces inside the data folder fails with Windows'
"There is not enough space on the disk" (WinError 112). What this can't show: SQLite failing to append to a -wal it
already has (the real drive run covers that).
"""

from __future__ import annotations

import builtins
from contextlib import closing, contextmanager
import errno
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.desktop import AppDataPaths, DesktopMemoryService
from bio_ce.importer import ImportPlanner, ImportService, parse_text
from bio_ce.storage.backup import BackupError
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

SRC = Path(__file__).resolve().parents[2] / "src"
SCOPE = MemoryScope("bio-ce-personal", "default")
BIG = "A long memory that needs new pages in the file. " * 400  # about 20 KB
NO_SPACE = (errno.ENOSPC, "There is not enough space on the disk")


def _writes(mode: str) -> bool:
    return any(flag in mode for flag in "wax+")


@contextmanager
def full_drive(folder: Path, *connections: sqlite3.Connection):
    """``folder`` is on a full drive while inside (see the module text)."""
    folder = Path(os.path.abspath(folder))
    inside = lambda path: os.path.abspath(os.fspath(path)).startswith(str(folder))  # noqa: E731
    real_connect, real_open, real_replace = sqlite3.connect, builtins.open, os.replace
    limited: list[sqlite3.Connection] = []

    def limit(connection: sqlite3.Connection) -> None:
        pages = int(connection.execute("PRAGMA page_count").fetchone()[0])
        connection.execute(f"PRAGMA max_page_count = {max(pages, 1)}")
        limited.append(connection)

    def connect(target, *args, **kwargs):
        connection = real_connect(target, *args, **kwargs)
        name = str(target)
        name = name[5:].split("?", 1)[0].lstrip("/") if name.startswith("file:") else name
        if name != ":memory:" and inside(name):
            limit(connection)
        return connection

    def open_(file, mode="r", *args, **kwargs):
        if isinstance(file, (str, os.PathLike)) and _writes(mode) and inside(file):
            raise OSError(*NO_SPACE, os.fspath(file))
        return real_open(file, mode, *args, **kwargs)

    def replace(source, target, *args, **kwargs):
        if inside(target):
            raise OSError(*NO_SPACE, os.fspath(target))
        return real_replace(source, target, *args, **kwargs)

    for connection in connections:
        limit(connection)
    with patch("sqlite3.connect", connect), patch("builtins.open", open_), patch("os.replace", replace):
        yield
    for connection in limited:
        try:
            connection.execute("PRAGMA max_page_count = 1073741823")
        except sqlite3.Error:
            pass


def history(database: Path) -> list[tuple]:
    """Every revision as stored (what must stay as it was)."""
    with closing(sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True)) as raw:
        return raw.execute("SELECT revision_id, memory_id, revision_number, title, content FROM revisions "
                           "ORDER BY revision_id").fetchall()


class _Fixture(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-full-", ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.paths = AppDataPaths.under(str(self.root / "app"))
        self.database = self.paths.user_database
        self.service = DesktopMemoryService(self.database)
        self.addCleanup(self.service.close)
        self.kept = self.service.add(title="Kept", content="A memory from before the drive filled up.",
                                     source_ref="t")
        self.folder = self.database.parent

    def full(self):
        return full_drive(self.folder, self.service._store._connection)

    def assert_fails_clearly_and_keeps(self, action, *errors) -> BaseException:
        before = history(self.database)
        with self.full():
            with self.assertRaises(errors or (sqlite3.OperationalError, OSError)) as caught:
                action()
        self.assertEqual(history(self.database), before, "the memories and their history are as they were")
        return caught.exception


class SaveAndReviseTests(_Fixture):
    def test_save_fails_clearly_keeps_everything_and_works_again(self):
        error = self.assert_fails_clearly_and_keeps(
            lambda: self.service.add(title="Big", content=BIG, source_ref="t"))
        self.assertIn("full", str(error).lower())
        self.service.add(title="Big", content=BIG, source_ref="t")
        self.assertEqual(self.service.count(), 2)

    def test_revise_fails_clearly_keeps_everything_and_works_again(self):
        self.assert_fails_clearly_and_keeps(
            lambda: self.service.revise(self.kept, title="Kept", content=BIG, source_ref="t"))
        self.assertEqual(self.service.read(self.kept.memory_id).content, self.kept.content)
        self.service.revise(self.kept, title="Kept", content=BIG, source_ref="t")
        self.assertEqual(self.service.read(self.kept.memory_id).content, BIG)


class ImportTests(_Fixture):
    def test_import_fails_clearly_with_nothing_half_imported_and_works_again(self):
        control = ControlStore(control_database_for(self.database))
        self.addCleanup(control.close)
        store = self.service._store
        spaces = control.spaces()
        text = "\n".join(f"[2026-01-{day:02d}] - Imported item {day} ({' '.join(str(day * n) for n in range(300))})"
                         for day in range(1, 21))  # under the 2,000-character limit each, unlike each other
        preview = ImportPlanner(store, spaces).preview(parse_text(text), source="chatgpt", destination="general")
        before = history(self.database)
        with self.full():  # the import reports its error in its result (the import screen shows it), no exception
            result = ImportService(store, control, spaces).commit(preview)
        self.assertIn("full", (result.error or "").lower())
        self.assertEqual((result.to_inbox, result.to_review, result.by_space), (0, 0, {}))
        self.assertEqual(history(self.database), before, "nothing half imported")
        preview = ImportPlanner(store, spaces).preview(parse_text(text), source="chatgpt", destination="general")
        self.assertEqual(len(preview.selected()), 20)
        again = ImportService(store, control, spaces).commit(preview)
        self.assertIsNone(again.error)
        self.assertEqual(len(history(self.database)), len(before) + 20, "all twenty once there is room")


class BackupTests(_Fixture):
    def test_backup_fails_clearly_leaves_no_half_backup_and_works_again(self):
        target = self.folder / "backups" / "named.sqlite3"
        error = self.assert_fails_clearly_and_keeps(lambda: self.service.create_backup(target), BackupError, OSError)
        self.assertTrue(str(error))
        self.assertEqual([p.name for p in (self.folder / "backups").glob("*")] if (self.folder / "backups").exists()
                         else [], [], "no half backup or temporary copy is left")
        self.assertTrue(self.service.create_backup(target).is_file())


class CaptureTests(_Fixture):
    def test_a_capture_pass_on_a_full_drive_loses_nothing_and_works_again(self):
        from bio_ce.capture.collector import run_pass
        from tests.capture_fixtures import make
        import json
        from datetime import datetime, timedelta, timezone

        fixture = make(self.root / "hosts")
        control = ControlStore(control_database_for(self.database))
        self.addCleanup(control.close)
        control.create_grant("claude")
        control.set_capture_setting("capture.enabled.claude-code", "1")
        control.set_capture_setting("capture.consent.claude-code", json.dumps(
            {"version": 1, "at": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(), "backfill_days": 30}))
        before = history(self.database)
        with full_drive(self.folder, self.service._store._connection, control._connection):
            try:
                run_pass(self.database, {"claude-code": fixture.claude_dir}, ["claude-code"])
            except (sqlite3.OperationalError, OSError):
                pass  # a clear error is fine; what matters is below
        self.assertEqual(history(self.database), before)
        run_pass(self.database, {"claude-code": fixture.claude_dir}, ["claude-code"])
        with closing(sqlite3.connect(control.path)) as raw:
            found = raw.execute("SELECT COUNT(*) FROM capture_candidates").fetchone()[0]
        self.assertGreater(found, 0, "once there is room, the pass reads the conversations")


KILLED_ON_A_FULL_DRIVE = r"""
import os, sys
sys.path.insert(0, sys.argv[1])
sys.path.insert(0, sys.argv[3])
from pathlib import Path
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from tests.integration.test_disk_full import full_drive
database = Path(sys.argv[2])
with full_drive(database.parent):  # the session record can't be written; the -wal it already has takes the frames
    store = SQLiteMemoryStore(database)
    store.add(MemoryScope('bio-ce-personal', 'default'), title='On a full drive', content='Small enough to fit.',
              source=SourceProvenance('user-entered', 't'))
    os._exit(9)
"""


class CheckpointPathTests(_Fixture):
    def test_a_close_on_a_full_drive_keeps_everything_and_the_next_start_opens(self):
        self.service.add(title="Before close", content="Written just before the drive filled up.", source_ref="t")
        before_titles = sorted(m.title for m in self.service.list(limit=10))
        with self.full():
            self.service.close()
        self.service = DesktopMemoryService(self.database)
        self.addCleanup(self.service.close)
        self.assertEqual(sorted(m.title for m in self.service.list(limit=10)), before_titles)

    @unittest.expectedFailure  # owner 2026-11-24 item 6: found here, not fixed (report top)
    def test_a_crash_after_the_session_record_could_not_be_written_still_opens_once_there_is_room(self):
        """When the drive is full, the session record (written before connecting) fails, but SQLite still writes
        frames into the -wal file it already has (the space is there). After a crash, once there is room again, the
        -wal has no BIO CE session record, so the next start refuses it: its own memories wait behind the refusal
        screen. Expected failure until the owner decides."""
        self.service.add(title="Grow the -wal", content=BIG, source_ref="t")  # a -wal with room in it
        self.service._store._connection.execute("PRAGMA wal_checkpoint(PASSIVE)")
        reader = sqlite3.connect(f"file:{self.database.as_posix()}?mode=ro", uri=True)
        self.addCleanup(reader.close)
        reader.execute("SELECT COUNT(*) FROM memories").fetchone()
        self.service.close()  # the reader keeps the -wal there
        reader.close()
        completed = subprocess.run([sys.executable, "-c", KILLED_ON_A_FULL_DRIVE, str(SRC), str(self.database),
                                    str(SRC.parent)], capture_output=True, text=True, timeout=60)
        self.assertEqual(completed.returncode, 9, completed.stderr)
        self.service = DesktopMemoryService(self.database)
        self.addCleanup(self.service.close)
        self.assertIn("On a full drive", [m.title for m in self.service.list(limit=10)])


if __name__ == "__main__":
    unittest.main()
