# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v1.1 stage C (owner 2026-12-05): the dates the AI tools see.

- ``bio_ce.dates``: the day a memory's text last changed — a revert takes the day of the revision it put back, a v0.5
  migration revision the day before it, an old undo without a target the day of the same earlier text, a retraction
  the day before it; moves make no revision; ``days_ago`` never below 0; imported memories say so.
- MCP: search, read and history give ``today`` and each memory's ``first_saved``, ``last_changed``, ``days_ago``.
- Hooks: a "Today is …" first line and "(N days ago)" at the end of each memory line; recall counting still counts.

Synthetic data in a scratch folder only; the clock is fixed (UTC noon, so local days do not depend on the time zone).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import tempfile
import types
import unittest
from unittest import mock

from bio_ce import dates
from bio_ce.authorship import revert_author, user_author, with_author
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.host_hooks import HookRequest, run_hook
from bio_ce.mcp_server import create_mcp_server
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

GENERAL = MemoryScope("bio-ce-personal", "default")
NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)


def at(days_before: int) -> str:
    return (NOW - timedelta(days=days_before)).isoformat().replace("+00:00", "Z")


def day(days_before: int) -> str:
    return (NOW - timedelta(days=days_before)).astimezone().date().isoformat()


def rev(revision_id: str, when: str, source_type: str = "user-entered", author=None, title: str = "T",
        content: str | None = "text"):
    metadata = {"author": author} if author else {}
    return types.SimpleNamespace(revision_id=revision_id, recorded_at=when, title=title, content=content,
                                 source=SourceProvenance(source_type, "t", metadata))


class DateRuleTests(unittest.TestCase):
    def test_a_revert_takes_the_day_of_the_revision_it_put_back(self):
        revisions = [rev("r1", at(10), content="a"), rev("r2", at(5), content="b"),
                     rev("r3", at(1), "user-undo", revert_author("r1"), content="a")]
        self.assertEqual(dates.fields(revisions, NOW)["last_changed"], day(10))
        self.assertEqual(dates.fields(revisions, NOW)["days_ago"], 10)

    def test_a_migration_revision_keeps_the_day_before_it(self):
        revisions = [rev("r1", at(20)), rev("r2", at(2), "v05-migration-undo", content="again")]
        self.assertEqual(dates.fields(revisions, NOW)["last_changed"], day(20))

    def test_an_old_undo_without_a_target_finds_the_same_earlier_text(self):
        revisions = [rev("r1", at(30), content="a"), rev("r2", at(9), content="b"),
                     rev("r3", at(3), "user-undo", content="a")]
        self.assertEqual(dates.fields(revisions, NOW)["last_changed"], day(30))
        lone = [rev("r1", at(30), content="a"), rev("r2", at(3), "user-undo", content="c")]
        self.assertEqual(dates.fields(lone, NOW)["last_changed"], day(3), "no same text: its own day")

    def test_an_approved_review_keeps_the_day_it_was_approved(self):
        revisions = [rev("r1", at(40)), rev("r2", at(6), "ai-review-approved", content="approved")]
        self.assertEqual(dates.fields(revisions, NOW)["last_changed"], day(6))

    def test_days_ago_is_never_below_zero_and_reads_well(self):
        revisions = [rev("r1", (NOW + timedelta(days=3)).isoformat())]
        self.assertEqual(dates.fields(revisions, NOW)["days_ago"], 0)
        self.assertEqual([dates.days_ago_text(n) for n in (0, 1, 5)], ["(today)", "(1 day ago)", "(5 days ago)"])

    def test_an_imported_memory_says_so_and_keeps_its_claimed_date(self):
        first = types.SimpleNamespace(revision_id="r1", recorded_at=at(2), title="T", content="x",
                                      source=SourceProvenance("user-imported", "t",
                                                              {"imported_at": at(2), "claimed_date": "2024-03"}))
        found = dates.fields([first], NOW)
        self.assertTrue(found["imported"])
        self.assertEqual(found["claimed_date"], "2024-03")
        self.assertEqual(found["first_saved"], day(2), "the claimed date is never used as a day")


class _Data(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(prefix="bio-ce-v11-c-")
        self.addCleanup(folder.cleanup)
        self.database = Path(folder.name) / "BIO-CE" / "data" / "memories.sqlite3"
        store = SQLiteMemoryStore(self.database)
        source = with_author(SourceProvenance("user-entered", "test"), user_author())
        with mock.patch("bio_ce.storage.sqlite_store.utc_now", return_value=at(12)):
            self.tea = store.add(GENERAL, title="Tea", content="The user likes green tea.", source=source)
        self.tea2 = store.revise(GENERAL, self.tea.memory_id, expected_revision_id=self.tea.revision_id,
                                 title="Tea", content="The user likes green tea in the morning.", source=source,
                                 recorded_at=at(4))
        store.close()
        control = ControlStore(control_database_for(self.database))
        self.garden = control.create_space("Garden")
        self.grant, self.token = control.create_grant("claude")
        control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)
        control.close()
        patcher = mock.patch("bio_ce.dates.now", return_value=NOW)
        patcher.start()
        self.addCleanup(patcher.stop)


class ToolDateTests(_Data):
    def call(self, tool: str, **arguments):
        server, close = create_mcp_server(self.database, connection_id=self.grant.connection_id, token=self.token)
        try:
            async def go():
                result = await server.call_tool(tool, arguments)
                content = getattr(result, "content", None) or (result[0] if isinstance(result, tuple) else result)
                return json.loads(" ".join(getattr(item, "text", "") for item in content))
            return asyncio.run(go())
        finally:
            close()

    def test_search_read_and_history_give_today_and_the_dates(self):
        expected = {"first_saved": day(12), "last_changed": day(4), "days_ago": 4}
        found = self.call("bio_memory_search", query="tea")
        self.assertEqual(found["today"]["date"], NOW.astimezone().date().isoformat())
        self.assertRegex(found["today"]["utc_offset"], r"^[+-]\d\d:\d\d$")
        hit = found["results"][0]
        self.assertEqual({key: hit[key] for key in expected}, expected)
        for tool in ("bio_memory_read", "bio_memory_history"):
            with self.subTest(tool=tool):
                answer = self.call(tool, memory_id=self.tea.memory_id)
                self.assertEqual({key: answer[key] for key in expected}, expected)
                self.assertIn("today", answer)

    def test_a_move_does_not_change_the_day(self):
        store = SQLiteMemoryStore(self.database)
        try:
            with mock.patch("bio_ce.storage.sqlite_store.utc_now", return_value=at(0)):
                self.assertEqual(store.move(GENERAL, self.garden.curated, [self.tea.memory_id]), 1)
        finally:
            store.close()
        answer = self.call("bio_memory_read", memory_id=self.tea.memory_id, space="Garden")
        self.assertEqual((answer["last_changed"], answer["days_ago"]), (day(4), 4))


class HookDateTests(_Data):
    def run_hook(self, event: str, payload: dict) -> str:
        out = io.StringIO()
        request = HookRequest(event, "claude", self.database, self.grant.connection_id, self.token, None, None)
        self.assertEqual(run_hook(request, io.StringIO(json.dumps(dict(payload, permission_mode="default"))), out), 0)
        return json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"]

    def test_the_hooks_start_with_today_and_end_memory_lines_with_days(self):
        today_line = f"Today is {NOW.astimezone().date().isoformat()} (UTC"
        for event, payload in (("session-start", {"session_id": "s1", "cwd": "C:\\x"}),
                               ("user-prompt", {"session_id": "s1", "prompt": "green tea please"})):
            with self.subTest(event=event):
                context = self.run_hook(event, payload)
                self.assertTrue(context.split("\n")[0].startswith(today_line), context[:200])
                line = next(item for item in context.split("\n") if self.tea.memory_id in item)
                self.assertTrue(line.endswith(f"[{self.tea.memory_id}] (4 days ago)"), line)

    def test_recall_counting_still_counts_the_dated_lines(self):
        from bio_ce.host_hooks import _RECALLED

        context = self.run_hook("session-start", {"session_id": "s1", "cwd": "C:\\x"})
        self.assertEqual(len(_RECALLED.findall(context)), 1)


if __name__ == "__main__":
    unittest.main()
