# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Measurements of design R2 §10 (stage C7): numbers only, by week.

- approving (as is and edited), rejecting, "already there", and expiring are counted by rule and tool, and the
  approval rate is approved ÷ (approved + rejected + expired);
- a collection pass counts dropped secrets by kind and near misses, and keeps today's waiting count;
- a pasted conversation and "Copy my context" are counted;
- "Copy measurements" and the stored keys hold no sentence, title, or path;
- Settings → Measurements shows the last four weeks and copies them."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bio_ce.capture.collector import collect_once, turn_on
from bio_ce.capture.judge import NEW, USER, Judgement
from bio_ce.capture.match import EXISTS
from bio_ce.capture.metrics import as_text, weeks
from bio_ce.capture.paste import suggest
from bio_ce.capture.service import CaptureService
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from bio_ce.ui.i18n import t
from tests.capture_fixtures import _claude_user, _write, make
from tests.integration.test_auto_memory_ui import FakeManagedConnections
from tests.tk_support import new_tk_root

SECRET = "my token is " + "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"


class MetricsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-metrics-")
        self.fixture = make(Path(self.temp.name))
        self.data = Path(self.temp.name) / "data"
        self.store = SQLiteMemoryStore(self.data / "memories.sqlite3")
        self.control = ControlStore(control_database_for(self.data / "memories.sqlite3"))
        self.control.create_grant("claude")
        self.service = CaptureService(self.store, self.control, self.control.spaces())
        self.space = self.control.spaces()[0]

    def tearDown(self) -> None:
        self.store.close()
        self.control.close()
        self.temp.cleanup()

    def submit(self, text: str):
        return self.service.submit(self.space, title="", content=text, rule_id="R3", host="claude-code",
                                   now=datetime.now(timezone.utc))

    def test_decisions_are_counted_and_make_the_approval_rate(self):
        first, second, third, fourth, fifth = (self.submit(f"The user prefers option number {n} for notes.")
                                               for n in range(5))
        self.service.approve(first.candidate_id, Judgement(NEW, USER, title=first.title, content=first.content))
        self.service.approve(second.candidate_id, Judgement(NEW, USER, title="Edited", content="Edited text here."))
        self.service.reject(third.candidate_id)
        tea = self.store.add(self.space.curated, title="Tea", content="The user drinks barley tea every morning.",
                             source=__import__("bio_ce.core.models", fromlist=["SourceProvenance"]).SourceProvenance(
                                 "user-entered", "t"))
        self.service.approve(fourth.candidate_id, Judgement(EXISTS, USER, tea.memory_id, tea.revision_id))
        self.service.expire(datetime.now(timezone.utc) + timedelta(days=15))
        (week,) = weeks(self.control, count=1)
        self.assertEqual((week.approved, week.rejected, week.already_there, week.edited), (2, 1, 1, 1))
        self.assertEqual(week.expired, 1)  # the fifth
        self.assertEqual(week.approval_rate, round(2 / 4, 3))
        keys = {key for _day, key, _value in self.control.metrics("2000-01-01")}
        self.assertIn("decided.approved.R3.claude-code", keys)

    def test_a_pass_counts_dropped_secrets_by_kind_and_keeps_the_waiting_count(self):
        turn_on(self.control, "claude-code", self.fixture.claude_dir, backfill_days=0)
        collect_once(self.service, host="claude-code", root=self.fixture.claude_dir, data_folder=self.data)
        _write(self.fixture.claude_file, [_claude_user(f"{SECRET}\n다크 모드는 별로야",
                                                       at=datetime.now(timezone.utc).isoformat())], append=True)
        collect_once(self.service, host="claude-code", root=self.fixture.claude_dir, data_folder=self.data,
                     now=datetime.now(timezone.utc) + timedelta(minutes=16))  # R2 §7.1: the session is quiet
        values = {key: value for _day, key, value in self.control.metrics("2000-01-01")}
        self.assertEqual(values["secret_dropped.GitHub token"], 1)
        self.assertEqual(values["pending.count"], 1)
        self.assertEqual(weeks(self.control, count=1)[0].waiting, 1)

    def test_paste_is_counted_and_nothing_stored_holds_text(self):
        suggest(self.service, self.space, "You said:\n다크 모드는 별로야\n")
        (week,) = weeks(self.control, count=1)
        self.assertEqual(week.pastes, 1)
        text = as_text(weeks(self.control))
        stored = json.dumps(self.control.metrics("2000-01-01"), ensure_ascii=False)
        for leaked in ("다크", "별로", "ghp_", self.temp.name):
            self.assertNotIn(leaked, text)
            self.assertNotIn(leaked, stored)
        self.assertEqual(len(text.splitlines()), 1 + 4)

    def test_recalls_per_session_by_week(self):
        """R2 §10.3 (dev7): (MCP calls + memories the hooks added) ÷ sessions, by week; none without a session."""
        self.control.bump_metric("recall.sessions", 4, day="2026-11-23")
        self.control.bump_metric("recall.mcp_calls", 3, day="2026-11-23")
        self.control.bump_metric("recall.hook_items", 7, day="2026-11-25")
        current, = weeks(self.control, count=1, today=date(2026, 11, 26))
        self.assertEqual((current.sessions, current.recalls), (4, 10))
        self.assertEqual(current.recalls_per_session, 2.5)
        empty, = weeks(self.control, count=1, today=date(2026, 12, 2))
        self.assertIsNone(empty.recalls_per_session)
        text = as_text(weeks(self.control, count=2, today=date(2026, 12, 2)))
        self.assertIn("recalls per session", text.splitlines()[0])
        self.assertTrue(text.splitlines()[1].endswith("| 4 | 2.5"), text)
        self.assertTrue(text.splitlines()[2].endswith("| 0 | -"), text)

    def test_weeks_start_on_monday(self):
        self.control.bump_metric("handoff.context_copy", day="2026-11-23")  # a Monday
        self.control.bump_metric("handoff.context_copy", day="2026-11-29")  # its Sunday
        self.control.bump_metric("handoff.context_copy", day="2026-11-30")  # the next Monday
        rows = weeks(self.control, count=2, today=date(2026, 11, 30))
        self.assertEqual([(row.start, row.copies) for row in rows], [("2026-11-23", 2), ("2026-11-30", 1)])


class MeasurementsScreenTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-measure-ui-")
        self.paths = AppDataPaths.under(self.temp.name)
        self.service = DesktopMemoryService(self.paths.user_database)
        self.connections = FakeManagedConnections(self.paths.user_database)
        self.connections.control.set_mode(self.connections.grant.connection_id, MODE_AUTO_MEMORY)
        self.root = new_tk_root()
        self.app = BIOCEDesktop(self.root, self.service, self.paths, self.connections)
        self.root.after_cancel(self.app._maintenance_after)

    def tearDown(self) -> None:
        self.app.tasks.wait(10)
        self.app.editor.load(None)
        self.app.close()
        self.connections.close()
        self.temp.cleanup()

    def test_the_card_shows_four_weeks_and_copies_numbers(self):
        self.connections.control.bump_metric("handoff.context_copy")
        page = self.app.pages["settings"]
        self.app.show_page("settings")
        page.refresh()
        self.assertEqual(len(page.measure_rows), 4)
        with patch.object(self.app, "notify"):
            text = page.copy_measurements()
        self.assertEqual(self.root.clipboard_get(), text)
        self.assertIn("| 1 | 0", text.splitlines()[-1])

    def test_the_card_shows_recalls_per_session(self):
        control = self.connections.control
        control.bump_metric("recall.sessions", 2)
        control.bump_metric("recall.mcp_calls", 1)
        control.bump_metric("recall.hook_items", 2)
        page = self.app.pages["settings"]
        self.app.show_page("settings")
        page.refresh()
        shown = [child.cget("text") for child in page.measure_table.winfo_children()]
        self.assertIn(t("settings.measure.recalls"), shown)
        self.assertIn("1.5", shown, "this week: 3 recalls in 2 sessions")

    def test_daily_maintenance_sums_the_recalls_of_earlier_days(self):
        from bio_ce import recalls

        data = Path(self.paths.user_database).parent
        yesterday = datetime.now().astimezone() - timedelta(days=1)
        recalls.note_hook(data, connection_id="c1", event="session-start", session_id="s1", items=3, now=yesterday)
        (written,) = recalls.hooks_folder(data).glob("*.jsonl")
        self.app.inbox_maintenance()
        values = {key: value for day, key, value in self.connections.control.metrics("2000-01-01")
                  if day == yesterday.date().isoformat()}
        self.assertEqual((values.get("recall.sessions"), values.get("recall.hook_items")), (1, 3))
        self.assertFalse(written.exists(), "summed, then deleted")


if __name__ == "__main__":
    unittest.main()
