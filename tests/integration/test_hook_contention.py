# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""D-111 (owner 2026-11-22, item 2): hooks under contention (synthetic data only).

The 200-run investigation found two causes: every ``ControlStore()`` took the write lock when it opened, also for a
hook that only reads (under load past the 5-second wait: "database is locked"), and the Stop hook raised when it gave
up waiting 2 seconds for another hook's count. Now:

- a read-only open takes no write lock: it opens and reads while another process holds the write lock, and refuses
  to write; a control file not at this version yet is opened the usual way (and brought up to it);
- the hooks open the control file read-only;
- a hook that gives up waiting is not an error: it prints nothing, exits 0, and is counted as a missed recall (one
  line in ``runtime/hooks``: no prompt, no session ID), which the daily summary keeps per connection.
"""

from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, timedelta
from io import StringIO
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from bio_ce import host_hooks, recalls
from bio_ce.control_store import MODE_AUTO_MEMORY, SAVE_COLLECT, ControlStore, ControlStoreError, \
    control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.host_hooks import SESSION_START, STOP, STOP_EXTRACT_ENV, USER_PROMPT, HookRequest, run_hook
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


class _Fixture(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-contention-")
        self.addCleanup(temp.cleanup)
        self.database = Path(temp.name) / "data" / "memories.sqlite3"
        store = SQLiteMemoryStore(self.database)
        store.add(MemoryScope("bio-ce-personal", "default"), title="Editor", content="The user edits in helix.",
                  source=SourceProvenance("user-entered", "t"))
        store.close()
        self.control_path = control_database_for(self.database)
        with ControlStore(self.control_path) as control:
            self.grant, self.token = control.create_grant("claude")
            control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)
            control.set_connection_settings(self.grant.connection_id, save_mode=SAVE_COLLECT)

    def holding_the_write_lock(self):
        """Another process's writer, as a raw connection that holds BEGIN IMMEDIATE until closed."""
        raw = sqlite3.connect(self.control_path, timeout=1, isolation_level=None)
        raw.execute("BEGIN IMMEDIATE")
        self.addCleanup(raw.close)
        return raw

    def request(self, event: str) -> HookRequest:
        return HookRequest(event, "claude", self.database, self.grant.connection_id, self.token)

    def lines(self) -> list[dict]:
        folder = recalls.hooks_folder(self.database.parent)
        return [json.loads(line) for path in sorted(folder.glob("*.jsonl"))
                for line in path.read_text(encoding="utf-8").splitlines()]


class ReadOnlyControlTests(_Fixture):
    def test_a_read_only_open_takes_no_write_lock(self):
        writer = self.holding_the_write_lock()
        started = time.monotonic()
        control = ControlStore(self.control_path, read_only=True)
        try:
            grant = control.authenticate(self.grant.connection_id, self.token)
            self.assertEqual(control.connection_settings(grant.connection_id)["save_mode"], SAVE_COLLECT)
        finally:
            control.close()
        self.assertLess(time.monotonic() - started, 1.0, "it waited for the writer")
        writer.execute("ROLLBACK")

    def test_a_read_only_store_refuses_to_write(self):
        control = ControlStore(self.control_path, read_only=True)
        self.addCleanup(control.close)
        with self.assertRaises(ControlStoreError):
            control.set_mode(self.grant.connection_id, "paused")
        with ControlStore(self.control_path) as again:
            self.assertEqual(again.grant(self.grant.connection_id).mode, MODE_AUTO_MEMORY)

    def test_a_control_file_of_an_earlier_version_opens_the_usual_way(self):
        with closing(sqlite3.connect(self.control_path)) as raw:
            raw.execute("PRAGMA user_version = 1")
            raw.commit()
        control = ControlStore.for_reading(self.control_path)
        self.addCleanup(control.close)
        self.assertEqual(control.authenticate(self.grant.connection_id, self.token).connection_id,
                         self.grant.connection_id)
        with closing(sqlite3.connect(self.control_path)) as raw:
            self.assertEqual(raw.execute("PRAGMA user_version").fetchone()[0], 2, "brought up to this version")

    def test_the_recall_hooks_work_while_another_process_writes(self):
        self.holding_the_write_lock()
        for event in (SESSION_START, USER_PROMPT):
            with self.subTest(event=event):
                out = StringIO()
                started = time.monotonic()
                self.assertEqual(run_hook(self.request(event), StringIO(json.dumps(
                    {"session_id": "s1", "prompt": "Which editor?", "cwd": "C:/work"})), out), 0)
                self.assertLess(time.monotonic() - started, 2.0)
                self.assertIn("helix", out.getvalue())


class MissedRecallTests(_Fixture):
    def test_a_recall_that_gave_up_on_a_lock_is_counted_not_raised(self):
        out = StringIO()
        with patch.object(host_hooks, "build_context", side_effect=sqlite3.OperationalError("database is locked")):
            self.assertEqual(run_hook(self.request(USER_PROMPT), StringIO(json.dumps(
                {"session_id": "secret-session-17", "prompt": "a private question"})), out), 0)
        self.assertEqual(out.getvalue(), "")
        (line,) = self.lines()
        self.assertEqual((line["event"], line["items"], line["missed"]), (USER_PROMPT, 0, "locked"))
        raw = json.dumps(line)
        self.assertNotIn("secret-session-17", raw)
        self.assertNotIn("private question", raw)
        self.assertEqual(recalls.missed_recalls(self.database.parent, None, self.grant.connection_id), 1)

    def test_the_stop_hook_that_gives_up_waiting_passes_quietly_and_is_counted(self):
        folder = self.database.parent / "runtime" / "extract"
        folder.mkdir(parents=True, exist_ok=True)
        holding, release = threading.Event(), threading.Event()

        def hold():
            with host_hooks._extract_lock(folder):
                holding.set()
                release.wait(10)
        holder = threading.Thread(target=hold)
        holder.start()
        self.addCleanup(holder.join)
        self.addCleanup(release.set)
        holding.wait(5)
        out = StringIO()
        with patch.dict("os.environ", {STOP_EXTRACT_ENV: "1"}), patch.object(host_hooks, "STOP_LOCK_WAIT", 0.2):
            self.assertEqual(run_hook(self.request(STOP), StringIO(json.dumps({"session_id": "s1"})), out), 0)
        self.assertEqual(out.getvalue(), "", "never asks the host to keep going")
        self.assertIn({"event": STOP, "missed": "locked"},
                      [{"event": line["event"], "missed": line.get("missed")} for line in self.lines()])
        self.assertEqual(recalls.missed_recalls(self.database.parent, None, self.grant.connection_id), 0,
                         "the Stop hook is not a recall")

    def test_a_timing_write_that_gives_up_waiting_is_counted_not_raised(self):
        """dev9 verification under load (200 rounds): the last failure left was the Stop experiment's timing write
        giving up after its 2-second wait. It passes quietly and is counted like the rest."""
        folder = self.database.parent / "runtime" / "extract"
        folder.mkdir(parents=True, exist_ok=True)
        holding, release = threading.Event(), threading.Event()

        def hold():
            with host_hooks._extract_lock(folder):
                holding.set()
                release.wait(10)
        holder = threading.Thread(target=hold)
        holder.start()
        self.addCleanup(holder.join)
        self.addCleanup(release.set)
        holding.wait(5)
        with patch.object(host_hooks, "STOP_LOCK_WAIT", 0.2):
            self.assertFalse(host_hooks.record_stop_timing(self.database, False, 1.0,
                                                           connection_id=self.grant.connection_id))
        self.assertIn({"event": STOP, "missed": "locked"},
                      [{"event": line["event"], "missed": line.get("missed")} for line in self.lines()])

    def test_the_daily_summary_keeps_missed_recalls_per_connection(self):
        yesterday = datetime.now().astimezone() - timedelta(days=1)
        recalls.note_hook(self.database.parent, connection_id=self.grant.connection_id, event=SESSION_START,
                          session_id="s1", items=0, missed="locked", now=yesterday)
        recalls.note_hook(self.database.parent, connection_id=self.grant.connection_id, event=USER_PROMPT,
                          session_id="s1", items=2, now=yesterday)
        with ControlStore(self.control_path) as control:
            totals = recalls.collect(self.database.parent, control)
            self.assertEqual(totals["hook_items"], 2)
            self.assertEqual(recalls.missed_recalls(self.database.parent, control, self.grant.connection_id), 1)
            self.assertEqual(recalls.missed_recalls(self.database.parent, control, "conn_other"), 0)
            later = date.today() + timedelta(days=9)
            self.assertEqual(recalls.missed_recalls(self.database.parent, control, self.grant.connection_id,
                                                    today=later), 0, "a week back only")


if __name__ == "__main__":
    unittest.main()
