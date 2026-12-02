# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""DAY 2026-11-19 item A: an error from an Auto memory write means nothing was changed.

The night run found that bio_memory_create stored the memory and then failed on the audit entry when control.sqlite3
stayed write-locked past busy_timeout, so the MCP answer "nothing was changed" was false. The writer now takes the
control write lock first (ControlStore.held_write). These tests hold that lock from another connection for longer
than busy_timeout and check every Auto memory write path in process: the call fails and neither file changed.
"""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from bio_ce.auto_memory import AutoMemoryWriter
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from tests import legacy_v04

SCOPE = MemoryScope("bio-ce-personal", "default")
def _hold(path: Path):
    """Lock the control file (BEGIN IMMEDIATE) until the returned function is called. Held for as long as the call
    under test runs, not for a fixed time: on 2026-12-03 a loaded machine started the write after most of a fixed
    6.5 s hold had passed, the lock was gone before the 5 s busy_timeout ran out, and the write went through."""
    connection = sqlite3.connect(str(path), timeout=30, isolation_level=None, check_same_thread=False)
    connection.execute("BEGIN IMMEDIATE")

    def release() -> None:
        connection.execute("ROLLBACK")
        connection.close()

    return release


def _snapshot(path: Path, tables: tuple[str, ...]) -> dict[str, list[tuple]]:
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=30)) as connection:
        return {table: connection.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall() for table in tables}


class HeldWriteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-day-a-")
        self.database = Path(self.temp.name) / "data" / "memories.sqlite3"
        store = SQLiteMemoryStore(self.database)
        self.seed = store.add(SCOPE, title="Seed note", content="A synthetic seed memory about green tea.",
                              source=SourceProvenance("user-entered", "user-input"))
        store.close()
        self.control_path = control_database_for(self.database)
        self.control = ControlStore(self.control_path)
        self.grant, _token = self.control.create_grant("codex")
        self.control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)
        self.writer = AutoMemoryWriter(self.database, self.control, scope=SCOPE,
                                       connection_id=self.grant.connection_id)

    def tearDown(self) -> None:
        self.control.close()
        self.temp.cleanup()

    def _both(self) -> tuple[dict, dict]:
        return (_snapshot(self.database, ("memories", "revisions")),
                _snapshot(self.control_path, ("audit_log", "review_queue")))

    def _fails_and_changes_nothing(self, call) -> None:
        before = self._both()
        release = _hold(self.control_path)
        try:
            with self.assertRaises(sqlite3.OperationalError):
                call()
        finally:
            release()
        self.assertEqual(self._both(), before, "the write failed but changed a file")

    def test_create_under_a_locked_control_file_stores_nothing(self):
        self._fails_and_changes_nothing(lambda: self.writer.create(
            title="Coffee", content="The user drinks coffee without sugar.", category="preference",
            confidence="high", evidence="user_stated"))
        # And without the lock the same call goes through with its audit entry.
        result = self.writer.create(title="Coffee", content="The user drinks coffee without sugar.",
                                    category="preference", confidence="high", evidence="user_stated")
        self.assertEqual(result["status"], "created")
        created = [entry for entry in self.control.recent_activity() if entry.outcome == "created"]
        self.assertEqual([entry.memory_id for entry in created], [result["memory_id"]])

    def test_update_under_a_locked_control_file_changes_nothing(self):
        self._fails_and_changes_nothing(lambda: self.writer.update(
            memory_id=self.seed.memory_id, expected_revision_id=self.seed.revision_id, title="Seed note",
            content="A synthetic seed memory about green tea, now with honey.", change_type="refinement",
            confidence="high", evidence="user_stated"))

    def test_collect_create_and_update_under_a_locked_control_file_change_nothing(self):
        # Rule change, v0.5 V4b/V5 (owner 2026-11-28: "a setting value an old version left is ignored"): the
        # connection's row still says "collect", as an earlier version left it; nothing reads it, so this is the
        # ordinary write path, which still fails and changes nothing under the lock.
        legacy_v04.leave_collect_mode(self.control, self.grant.connection_id)
        self._fails_and_changes_nothing(lambda: self.writer.create(
            title="Bike", content="The user rides a bike to work on Fridays.", category="work_context",
            confidence="medium", evidence="user_stated"))
        created = self.writer.create(title="Bike", content="The user rides a bike to work on Fridays.",
                                     category="work_context", confidence="medium", evidence="user_stated")
        self.assertEqual(created["status"], "created")
        self.assertNotIn("stage", created)
        self._fails_and_changes_nothing(lambda: self.writer.update(
            memory_id=created["memory_id"], expected_revision_id=created["revision_id"], title="Bike",
            content="The user rides a bike to work on Fridays and Mondays.", change_type="refinement",
            confidence="medium", evidence="user_stated"))
        self.assertEqual(legacy_v04.save_mode_left(self.control, self.grant.connection_id), "collect",
                         "the old value is ignored, not rewritten (a rollback still finds it)")

    def test_a_review_item_and_its_audit_entry_are_written_together(self):
        # A retraction always waits for review: enqueue_review and its audit entry share one transaction.
        self._fails_and_changes_nothing(lambda: self.writer.request_retract(
            memory_id=self.seed.memory_id, expected_revision_id=self.seed.revision_id, reason="no longer true"))

    def test_held_write_rolls_back_every_write_inside_it(self):
        before = _snapshot(self.control_path, ("audit_log", "review_queue"))
        with self.assertRaises(RuntimeError):
            with self.control.held_write():
                self.control.record(host="codex", connection_id=self.grant.connection_id, action="create",
                                    outcome="created", title="one")
                # v0.5 V5: the review writer is gone; its SQL (tests.legacy_v04) stands in for a second write
                legacy_v04.enqueue_review(self.control, host="codex", connection_id=self.grant.connection_id,
                                          kind="create", title="two", content="two", review_reason="test")
                raise RuntimeError("stop")
        self.assertEqual(_snapshot(self.control_path, ("audit_log", "review_queue")), before)
        # After the block, plain writes commit on their own again.
        self.control.record(host="codex", connection_id=self.grant.connection_id, action="create",
                            outcome="created", title="three")
        self.assertEqual(self.control.recent_activity(limit=1)[0].title, "three")


if __name__ == "__main__":
    unittest.main()
