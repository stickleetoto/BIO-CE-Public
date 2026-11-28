# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v0.4.2: inbox items are deleted from the files as far as the app can, and backups are two files.

Every database here is synthetic and lives in a temporary folder.
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import uuid

from bio_ce.control_store import (
    CURATION_CLEANUP_PENDING,
    CURATION_DISCARDED,
    CURATION_PENDING,
    GENERAL_SPACE_ID,
    MODE_AUTO_MEMORY,
    MODE_READ_ONLY,
    PRE_UPGRADE_SNAPSHOT,
    ControlStore,
    control_database_for,
)
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.desktop import DesktopMemoryService
from bio_ce.inbox import discard_inbox_items, finish_pending_cleanups, inbox_scope
from bio_ce.storage import backup as backup_module
from bio_ce.storage.backup import (
    PAIR_MATCHED,
    PAIR_MISMATCH,
    PAIR_MISSING,
    BackupConflictError,
    BackupError,
    check_pair,
    create_backup,
    file_sha256,
    pair_path,
    validate_database,
)
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from tests import legacy_v04


CURATED = MemoryScope("bio-ce-personal", "default")
INBOX = inbox_scope(CURATED)
USER = SourceProvenance("user-entered", "test")
REPO = Path(__file__).resolve().parents[2]


def marker() -> str:
    return f"PURGEMARK{uuid.uuid4().hex}"


def file_bytes(path: Path) -> bytes:
    data = b""
    for candidate in (path, Path(f"{path}-wal")):
        if candidate.is_file():
            data += candidate.read_bytes()
    return data


class BackupPairTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-pair-")
        self.root = Path(self.temp.name)
        self.database = self.root / "data" / "memories.sqlite3"
        self.service = DesktopMemoryService(self.database)
        self.control = ControlStore(control_database_for(self.database))
        self.memory = self.service.add(title="Backed up note", content="A synthetic memory in the backup.",
                                       source_ref="test")

    def tearDown(self) -> None:
        self.service.close()
        self.control.close()
        self.temp.cleanup()

    def raw_control(self) -> sqlite3.Connection:
        return closing(sqlite3.connect(self.control.path))

    def test_backup_writes_two_files_that_belong_together(self):
        backup = self.service.create_backup(self.root / "out" / "bio ce 백업.sqlite3")
        pair = pair_path(backup)
        self.assertEqual(pair.name, "bio ce 백업.control.sqlite3")
        validate_database(backup, standalone=True)
        self.assertEqual(check_pair(backup), (PAIR_MATCHED, pair))
        with closing(sqlite3.connect(f"file:{pair.as_posix()}?mode=ro&immutable=1", uri=True)) as raw:
            info = raw.execute("SELECT format, memory_sha256, app_version FROM backup_info").fetchone()
        self.assertEqual(info[:2], (1, file_sha256(backup)))
        self.assertTrue(info[2])
        self.assertEqual(sorted(p.name for p in backup.parent.iterdir()), sorted([backup.name, pair.name]))

    def test_neither_file_is_overwritten_and_a_failed_pair_leaves_nothing(self):
        backup = self.service.create_backup(self.root / "one.sqlite3")
        with self.assertRaises(BackupConflictError):
            self.service.create_backup(backup)
        pair_path(self.root / "two.sqlite3").write_bytes(b"someone else's file")
        with self.assertRaises(BackupConflictError):
            self.service.create_backup(self.root / "two.sqlite3")
        self.assertFalse((self.root / "two.sqlite3").exists())
        with mock.patch.object(backup_module, "_copy_control_snapshot", side_effect=BackupError("synthetic")):
            with self.assertRaises(BackupError):
                self.service.create_backup(self.root / "three.sqlite3")
        self.assertFalse((self.root / "three.sqlite3").exists())
        self.assertFalse(pair_path(self.root / "three.sqlite3").exists())
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith(".bio-ce-")], [])

    def test_pair_check_missing_and_mismatched(self):
        first = self.service.create_backup(self.root / "first.sqlite3")
        self.service.add(title="Second note", content="Only in the second backup.", source_ref="test")
        second = self.service.create_backup(self.root / "second.sqlite3")
        pair_path(first).unlink()
        self.assertEqual(check_pair(first), (PAIR_MISSING, None))
        shutil.copyfile(pair_path(second), pair_path(first))
        self.assertEqual(check_pair(first), (PAIR_MISMATCH, None))
        pair_path(first).write_bytes(b"not a database")
        self.assertEqual(check_pair(first), (PAIR_MISMATCH, None))

    def test_restore_never_brings_back_a_revoked_connection_or_a_wider_permission(self):
        revoked, _token = self.control.create_grant("codex")
        self.control.set_mode(revoked.connection_id, MODE_AUTO_MEMORY)
        narrowed, _token = self.control.create_grant("claude-code")
        self.control.set_mode(narrowed.connection_id, MODE_AUTO_MEMORY)
        self.control.set_connection_settings(narrowed.connection_id, save_mode="collect")
        with self.raw_control() as raw:
            # New connections get General access by default.
            self.assertEqual(raw.execute("SELECT can_read, can_write FROM connection_spaces WHERE connection_id = ?",
                                         (narrowed.connection_id,)).fetchall(), [(1, 1)])
        backup = self.service.create_backup(self.root / "before.sqlite3")
        self.control.revoke(revoked.connection_id)
        self.control.set_mode(narrowed.connection_id, MODE_READ_ONLY)
        with self.raw_control() as raw:
            raw.execute("UPDATE connection_spaces SET can_write = 0")
            raw.execute("UPDATE connection_settings SET save_mode = 'curated'")
            raw.commit()
        audit_before = len(self.control.recent_activity(limit=1000))
        report = self.service.restore_backup(backup, control=self.control)
        self.assertEqual(report["pair"], PAIR_MATCHED)
        self.assertFalse(self.control.grant(revoked.connection_id).active)
        self.assertEqual(self.control.grant(narrowed.connection_id).mode, MODE_READ_ONLY)
        with self.raw_control() as raw:
            self.assertEqual(raw.execute("SELECT DISTINCT can_write FROM connection_spaces").fetchall(), [(0,)])
            self.assertEqual(raw.execute("SELECT DISTINCT save_mode FROM connection_settings").fetchall(),
                             [("curated",)])
        activity = self.control.recent_activity(limit=1000)
        self.assertEqual(len(activity), audit_before + 1)
        self.assertEqual((activity[0].action, activity[0].outcome), ("restore", "restored"))

    def test_pending_discards_come_back_with_a_fresh_wait_and_orphaned_reviews_fail(self):
        # v0.5 V5: back from test_removed_v05_backup_pair_and_discard.py. The discard and the review are rows an
        # earlier version left (tests.legacy_v04); a restore still handles them as before, until the migration.
        store = SQLiteMemoryStore(self.database)
        try:
            item = store.add(INBOX, title="Collected", content="An inbox item kept in the backup.", source=USER)
        finally:
            store.close()
        self.control.open_discard([item.memory_id], status=CURATION_PENDING, due_at="2026-01-01T00:00:00Z")
        backup = self.service.create_backup(self.root / "with-inbox.sqlite3")
        for pending in self.control.curation_items():
            self.control.set_curation_status(pending["item_id"], CURATION_DISCARDED)
        later = self.service.add(title="Made after the backup", content="Not in the backup file.", source_ref="t")
        review_id = legacy_v04.enqueue_review(self.control, host="codex", connection_id=None, kind="update",
                                              title="Edit", content="Change it.", review_reason="test",
                                              memory_id=later.memory_id, expected_revision_id=later.revision_id)
        report = self.service.restore_backup(backup, control=self.control)
        self.assertEqual((report["discards_restored"], report["reviews_failed"]), (1, 1))
        restored = self.control.curation_items()
        self.assertEqual(restored[0]["memory_ids"], [item.memory_id])
        due = datetime.fromisoformat(restored[0]["due_at"].replace("Z", "+00:00"))
        self.assertGreater(due, datetime.now(timezone.utc) + timedelta(days=6, hours=23))
        self.assertEqual(self.control.review(review_id).status, "failed")

    def test_restore_keeps_the_current_app_settings(self):
        # The backup holds looser settings than the user has now; restoring must not bring them back.
        self.control.set_inbox_setting("inbox_expire_days", 90)
        self.control.set_inbox_setting("file_content_limit", 2000)
        backup = self.service.create_backup(self.root / "settings.sqlite3")
        self.control.set_inbox_setting("inbox_expire_days", 14)
        self.control.set_inbox_setting("file_content_limit", 500)
        report = self.service.restore_backup(backup, control=self.control)
        self.assertEqual(report["pair"], PAIR_MATCHED)
        settings = self.control.inbox_settings()
        self.assertEqual((settings["inbox_expire_days"], settings["file_content_limit"]), (14, 500))

    def test_spaces_and_folders_merge_and_current_rows_win(self):
        with self.raw_control() as raw:
            # v0.5 V2 added columns to spaces (added only); the rows name their columns.
            raw.execute("INSERT INTO spaces (space_id, kind, project, display_name, created_at, archived_at) VALUES ('p1', 'project', 'project:alpha', 'Alpha', 'then', NULL)")
            raw.execute("INSERT INTO spaces (space_id, kind, project, display_name, created_at, archived_at) VALUES ('p3', 'project', 'project:gamma', 'Gamma (old)', 'then', NULL)")
            raw.execute("INSERT INTO space_folders VALUES ('p1', 'hash-alpha', 'alpha', 'then')")
            raw.commit()
        backup = self.service.create_backup(self.root / "spaces.sqlite3")
        with self.raw_control() as raw:
            raw.execute("DELETE FROM space_folders")
            raw.execute("DELETE FROM spaces WHERE space_id = 'p1'")
            raw.execute("UPDATE spaces SET display_name = 'Gamma' WHERE space_id = 'p3'")
            raw.execute("INSERT INTO spaces (space_id, kind, project, display_name, created_at, archived_at) VALUES ('p2', 'project', 'project:beta', 'Beta', 'now', NULL)")
            raw.commit()
        report = self.service.restore_backup(backup, control=self.control)
        with self.raw_control() as raw:
            names = dict(raw.execute("SELECT space_id, display_name FROM spaces").fetchall())
            folders = raw.execute("SELECT space_id, folder_key FROM space_folders").fetchall()
        self.assertEqual(names, {GENERAL_SPACE_ID: "General", "p1": "Alpha", "p2": "Beta", "p3": "Gamma"})
        self.assertEqual(folders, [("p1", "hash-alpha")])
        self.assertEqual(report["restored_spaces"], ["project:alpha"])

    def test_memory_only_restore_names_unknown_project_spaces_and_older_backups_still_restore(self):
        store = SQLiteMemoryStore(self.database)
        try:
            store.add(MemoryScope("project:alpha", "default"), title="Alpha note", content="Project memory.",
                      source=USER)
        finally:
            store.close()
        older = create_backup(self.database, self.root / "made-like-0.4.1.sqlite3")  # no pair file
        report = self.service.restore_backup(older, control=self.control)
        self.assertEqual(report["pair"], PAIR_MISSING)
        with self.raw_control() as raw:
            row = raw.execute("SELECT kind, display_name FROM spaces WHERE project = 'project:alpha'").fetchone()
        self.assertEqual(row, ("project", "Restored: alpha"))
        self.assertEqual(self.service.read(self.memory.memory_id).title, "Backed up note")


class ControlUpgradeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-upgrade-")
        self.path = Path(self.temp.name) / "control.sqlite3"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def released_module(self, name: str):
        """control_store.py exactly as released in v0.4.1-rc1, loaded under another name.

        The copy lives in tests/fixtures because CI checkouts have no tags. SHA-256 of
        `git show v0.4.1-rc1:src/bio_ce/control_store.py`: ab538556...a63a66a.
        """
        source = (REPO / "tests" / "fixtures" / "released_v041" / f"{name}.py").read_bytes()
        self.assertEqual(hashlib.sha256(source).hexdigest(),
                         "ab538556962c7209eee47158a6bc2f63f89f7ee203861076186b36191a63a66a")
        target = Path(self.temp.name) / f"released_{name}.py"
        target.write_bytes(source)
        spec = importlib.util.spec_from_file_location(f"released_{name}", target)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module

    def test_upgrade_snapshots_the_old_file_once_and_adds_tables_without_a_version_change(self):
        released = self.released_module("control_store")
        old = released.ControlStore(self.path)
        grant, token = old.create_grant("codex")
        old.close()
        upgraded = ControlStore(self.path)
        upgraded.close()
        snapshot = self.path.with_name(PRE_UPGRADE_SNAPSHOT)
        with closing(sqlite3.connect(snapshot)) as raw:
            tables = {row[0] for row in raw.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            self.assertEqual(raw.execute("SELECT connection_id FROM connections").fetchall(), [(grant.connection_id,)])
        self.assertNotIn("spaces", tables)
        stamp = snapshot.stat().st_mtime_ns
        ControlStore(self.path).close()
        self.assertEqual(snapshot.stat().st_mtime_ns, stamp)
        with closing(sqlite3.connect(self.path)) as raw:
            self.assertEqual(raw.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertEqual(raw.execute("SELECT space_id, project FROM spaces").fetchall(),
                             [(GENERAL_SPACE_ID, "bio-ce-personal")])
        # Rollback: the released v0.4.1 code still opens the file and authenticates the same connection.
        rolled_back = released.ControlStore(self.path)
        try:
            self.assertEqual(rolled_back.authenticate(grant.connection_id, token).host, "codex")
        finally:
            rolled_back.close()

    def test_a_new_file_needs_no_snapshot(self):
        ControlStore(self.path).close()
        self.assertFalse(self.path.with_name(PRE_UPGRADE_SNAPSHOT).exists())


if __name__ == "__main__":
    unittest.main()
