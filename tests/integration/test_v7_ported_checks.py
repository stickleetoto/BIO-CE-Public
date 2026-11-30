# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v0.5 V7: the checks that only Tk screen tests made, before those tests go with the Tk screens.

Each class names the Tk test it replaces. They run against the webview bridge (bio_ce.webview.bridge) or the service
objects below it, without a window:

- the person's move makes an automatic backup first, and a move to the same space makes none (test_hub_ui);
- refusals are counted for 7 days by reason, and releasing a brake is recorded (test_v1_refusals_ui);
- what one tool wrote is undone only from a preview the person saw (test_bulk_revert_ui);
- the memory skill ZIP for the Claude app never overwrites a file (test_claude_desktop_ui);
- BIO CE's MCP servers are counted, idle ones end only when the person asks, nothing ends them on its own
  (test_connections_servers_ui);
- sensitive marks and created dates are read per space, and the stored memory-screen view falls back to the default
  when damaged (test_hub_conveniences, whose StoreFactsTests never needed Tk);
- a restarted app waits for the closing one (test_settings_language, no Tk either).
"""

from __future__ import annotations

from contextlib import closing
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid

from bio_ce import server_registry
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import SourceProvenance
from bio_ce.desktop import AppDataPaths, DesktopMemoryService, claim_single_instance
from bio_ce.server_registry import ServerRecord, folder
from bio_ce.webview.bridge import Bridge, Context
from tests.integration.test_webview_bridge import FakeDialogs, ai


class _Connections:
    """Stands in for the connection manager: one connected host, a skill ZIP of fixed bytes."""

    def __init__(self, connection_id: str) -> None:
        self.connection_id = connection_id

    def status(self, host):
        return type("Status", (), {"connection_id": self.connection_id})()

    def skill_zip(self, host):
        return b"PK fixed skill bytes"


class _Fixture(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-v7-ported-")
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.paths = AppDataPaths.under(self.folder / "BIO-CE")
        self.service = DesktopMemoryService(self.paths.user_database)
        self.addCleanup(self.service.close)
        self.control = ControlStore(control_database_for(self.paths.user_database))
        self.addCleanup(self.control.close)
        self.control.set_ui_language("en")
        self.grant, _token = self.control.create_grant("claude")
        self.dialogs = FakeDialogs()
        self.bridge = Bridge(Context(paths=self.paths, dialogs=self.dialogs, service=self.service,
                                     control=self.control, connections=_Connections(self.grant.connection_id)))
        self.store = self.service._store
        self.general = next(s for s in self.control.spaces() if s.is_general)
        self.alpha = self.control.create_space("Alpha")
        self.tea = self.store.add(self.general.curated, title="Tea", content="The user drinks green tea.",
                                  source=ai("claude"))

    def backups(self) -> list[str]:
        found = self.paths.user_database.parent / "backups"
        return sorted(p.name for p in found.glob("*.sqlite3")) if found.is_dir() else []


class MoveBackupTests(_Fixture):
    """Was test_hub_ui (the drag-move made an auto-before-move backup; no move, no backup)."""

    def test_a_move_makes_an_automatic_backup_first(self):
        self.assertEqual(self.backups(), [])
        result = self.bridge.move(self.general.space_id, self.tea.memory_id, self.alpha.space_id)
        self.assertEqual(result["result"]["moved"], 1, result)
        made = [name for name in self.backups() if "before-move" in name and ".control." not in name]
        self.assertEqual(len(made), 1, self.backups())
        backup = self.paths.user_database.parent / "backups" / made[0]
        with closing(sqlite3.connect(f"file:{backup.as_posix()}?mode=ro", uri=True)) as raw:
            where = raw.execute("SELECT namespace FROM memories WHERE memory_id = ?", (self.tea.memory_id,)).fetchone()
        self.assertEqual(where[0], self.general.curated.namespace, "the backup has the memory where it was")

    def test_a_move_to_the_same_space_makes_no_backup(self):
        self.bridge.move(self.general.space_id, self.tea.memory_id, self.general.space_id)
        self.assertEqual(self.backups(), [])


class RefusalAndBrakeTests(_Fixture):
    """Was test_v1_refusals_ui (the card's refusal line and the brake release)."""

    def refuse(self, code: str, *, days_ago: int = 0) -> None:
        self.control.record(host="claude", connection_id=self.grant.connection_id, action="update",
                            outcome="rejected", detail={"code": code})
        if days_ago:
            with closing(sqlite3.connect(self.control.path)) as raw:
                raw.execute("UPDATE audit_log SET recorded_at = strftime('%Y-%m-%dT%H:%M:%fZ', recorded_at, ?) "
                            "WHERE entry_id = (SELECT MAX(entry_id) FROM audit_log)", (f"-{days_ago} days",))
                raw.commit()

    def test_the_last_seven_days_are_counted_by_reason(self):
        self.refuse("brake")
        self.refuse("brake")
        self.refuse("marked_wrong")
        self.refuse("policy", days_ago=8)  # older than 7 days: not counted
        self.assertEqual(self.control.refusals(self.grant.connection_id), {"brake": 2, "marked_wrong": 1})

    def test_a_person_releases_a_brake_and_it_is_recorded(self):
        self.control.trip_brake(self.grant.connection_id, "retract")
        result = self.bridge.release_brake("claude")
        self.assertEqual(result["released"], ["retract"], result)
        self.assertEqual(self.control.brakes(self.grant.connection_id), {})
        outcomes = [(entry.action, entry.outcome) for entry in self.control.recent_activity()]
        self.assertIn(("brake", "released"), outcomes)


class BulkUndoNeedsThePreviewTests(_Fixture):
    """Was test_bulk_revert_ui (nothing changed without the confirmation)."""

    def test_nothing_changes_without_a_preview_the_person_saw(self):
        before = self.store.read(self.general.curated, self.tea.memory_id).revision_id
        result = self.bridge.bulk_apply("not-a-preview")
        self.assertFalse(result["ok"])
        self.assertEqual(self.store.read(self.general.curated, self.tea.memory_id).revision_id, before)


class SkillZipTests(_Fixture):
    """Was test_claude_desktop_ui (the skill ZIP never overwrites a file)."""

    def test_the_zip_is_saved_where_the_person_chose(self):
        target = self.folder / "bio-ce-memory.zip"
        self.dialogs.ask_save_file = lambda name: str(target)
        self.assertTrue(self.bridge.save_skill_zip("claude_desktop")["ok"])
        self.assertEqual(target.read_bytes(), b"PK fixed skill bytes")

    def test_an_existing_file_is_never_overwritten(self):
        target = self.folder / "bio-ce-memory.zip"
        target.write_bytes(b"the person's own file")
        self.dialogs.ask_save_file = lambda name: str(target)
        result = self.bridge.save_skill_zip("claude_desktop")
        self.assertFalse(result["ok"])
        self.assertTrue(result["exists"])
        self.assertEqual(target.read_bytes(), b"the person's own file")

    def test_cancelling_saves_nothing(self):
        self.assertTrue(self.bridge.save_skill_zip("claude_desktop")["cancelled"])


def _sleeper() -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])


class ServerTests(_Fixture):
    """Was test_connections_servers_ui (server counts; End idle servers ends only those idle 12 hours)."""

    def setUp(self) -> None:
        super().setUp()
        self.children: list[subprocess.Popen] = []
        self.addCleanup(self._end_children)

    def _end_children(self) -> None:
        for child in self.children:
            if child.poll() is None:
                child.kill()
            child.wait(10)

    def record(self, *, idle: timedelta, connection_id: str) -> subprocess.Popen:
        child = _sleeper()
        self.children.append(child)
        stamp = (datetime.now(timezone.utc) - idle).isoformat(timespec="seconds").replace("+00:00", "Z")
        data = self.paths.user_database.parent
        record = ServerRecord(child.pid, None, "", connection_id, server_registry.process_image(child.pid),
                              stamp, stamp)
        folder(data).mkdir(parents=True, exist_ok=True)
        (folder(data) / f"{child.pid}.json").write_text(json.dumps(asdict(record)), encoding="utf-8")
        return child

    def test_servers_are_counted_per_connection_and_idle_ones_end_only_when_asked(self):
        old = self.record(idle=timedelta(hours=13), connection_id=self.grant.connection_id)
        recent = self.record(idle=timedelta(minutes=5), connection_id=self.grant.connection_id)
        counted = self.bridge.servers()
        self.assertEqual((counted["total"], counted["idle"]), (2, 1), counted)
        self.assertEqual(counted["per_connection"], {self.grant.connection_id: 2})
        # Reading the screens never ends a server (nothing ends one on its own).
        for read in ("overview", "spaces", "settings", "activity"):
            getattr(self.bridge, read)()
        self.assertIsNone(old.poll())
        self.assertEqual(self.bridge.end_idle_servers()["ended"], 1)
        old.wait(10)
        self.assertIsNone(recent.poll(), "the recent one keeps running")

    def test_only_the_end_idle_call_ends_servers(self):
        source = Path(sys.modules[Bridge.__module__].__file__).read_text(encoding="utf-8")
        self.assertEqual(source.count("end_idle_mcp_servers("), 1)
        app_source = (Path(sys.modules[Bridge.__module__].__file__).parent / "app.py").read_text(encoding="utf-8")
        self.assertNotIn("end_idle", app_source)


class StoreFactsTests(unittest.TestCase):
    """Was in test_hub_conveniences (no Tk there either); the bridge lists rows with ``memory_facts``."""

    def test_sensitive_marks_and_created_dates_are_read_for_one_space(self):
        with tempfile.TemporaryDirectory(prefix="bio-ce-u4-facts-") as folder_name:
            database = Path(folder_name) / "data" / "memories.sqlite3"
            service = DesktopMemoryService(database)
            try:
                plain = service.add(title="Plain", content="Nothing sensitive.", source_ref="test")
                marked = service._store.add(service.scope, title="Clinic", content="Clinic in May.",
                                            source=SourceProvenance("user-imported", "import:1",
                                                                    {"sensitive": ["health"]}))
                facts = service.memory_facts()
                self.assertEqual((facts[plain.memory_id]["sensitive"], facts[marked.memory_id]["sensitive"]),
                                 (False, True))
                self.assertTrue(facts[plain.memory_id]["created_at"])
                text = service.export_selected([marked.memory_id, "mem_missingmissing"])
                self.assertEqual(len(text.splitlines()), 1)
            finally:
                service.close()

    def test_a_damaged_or_unknown_stored_view_reads_as_the_default(self):
        with tempfile.TemporaryDirectory(prefix="bio-ce-hub-view-") as folder_name:
            control = ControlStore(control_database_for(Path(folder_name) / "data" / "memories.sqlite3"))
            try:
                default = control.hub_view()
                kept = control.set_hub_view({"source": "imported", "sort": "title"})
                self.assertEqual(control.hub_view(), kept)
                with self.assertRaises(ValueError):
                    control.set_hub_view({"source": "everywhere"})
                control._connection.execute("INSERT OR REPLACE INTO app_settings (key, value, updated_at) "
                                            "VALUES ('hub_view', '{not json', '2026-11-17T00:00:00Z')")
                self.assertEqual(control.hub_view(), default)
            finally:
                control.close()


class SingleInstanceTests(unittest.TestCase):
    """Was in test_settings_language (no Tk there either)."""

    @unittest.skipUnless(os.name == "nt", "a Windows named mutex")
    def test_a_restarted_app_waits_for_the_closing_one(self):
        name = f"BIO-CE-test-{uuid.uuid4().hex}"
        first = claim_single_instance(name)
        self.assertTrue(first)
        self.assertIsNone(claim_single_instance(name))  # positive control: a plain second start is refused
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
        threading.Timer(0.6, kernel32.CloseHandle, args=(first,)).start()
        started = time.monotonic()
        second = claim_single_instance(name, wait_seconds=10)
        try:
            self.assertTrue(second)
            self.assertLess(time.monotonic() - started, 5)
        finally:
            kernel32.CloseHandle(second)


if __name__ == "__main__":
    unittest.main()
