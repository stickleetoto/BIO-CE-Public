# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v1.1 stage B (owner 2026-12-05): bio_memory_list — a space's memories without a search word, newest change first.

- Without space: every space this connection may read except Personal; with space: that one (Personal only by name).
- Order and the day filters use the day the text last changed (bio_ce.dates): a move never makes a memory "recent".
- ``days`` or ``since``/``until`` (local days), not both; ``limit`` 20 by default, 100 at most; ``cursor`` for the next
  page; ``total`` counts every match. Items: memory_id, title, space, first_saved, last_changed, days_ago (no text).
- Memories the user marked wrong, retracted memories and inbox items are not listed.
- The tool is among BIO CE's tools a connection allows (N1 (a)); one allowed before it says the approval is outdated.

Synthetic data in a scratch folder only; the clock is fixed.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from mcp.server.mcpserver.exceptions import ToolError

from bio_ce import host_hooks
from bio_ce.authorship import user_author, with_author
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.mcp_server import TOOL_NAMES, create_mcp_server
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

GENERAL = MemoryScope("bio-ce-personal", "default")
NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
ITEM_FIELDS = {"memory_id", "title", "space", "first_saved", "last_changed", "days_ago"}


def at(days_before: int) -> str:
    return (NOW - timedelta(days=days_before)).isoformat().replace("+00:00", "Z")


def day(days_before: int) -> str:
    return (NOW - timedelta(days=days_before)).astimezone().date().isoformat()


class ListToolTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(prefix="bio-ce-v11-b-")
        self.addCleanup(folder.cleanup)
        self.database = Path(folder.name) / "BIO-CE" / "data" / "memories.sqlite3"
        SQLiteMemoryStore(self.database).close()
        control = ControlStore(control_database_for(self.database))
        self.garden = control.create_space("Garden")
        self.grant, self.token = control.create_grant("claude_desktop")
        control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)
        control.set_personal_enabled(True)
        control.set_personal_access(self.grant.connection_id, can_read=True, can_write=False)
        self.control = control
        self.addCleanup(control.close)
        store = SQLiteMemoryStore(self.database)
        source = with_author(SourceProvenance("user-entered", "test"), user_author())

        def add(scope, title, days_before):
            with mock.patch("bio_ce.storage.sqlite_store.utc_now", return_value=at(days_before)):
                return store.add(scope, title=title, content=f"The user said something about {title}.",
                                 source=source)
        self.tea = add(GENERAL, "Tea", 30)
        self.coffee = add(GENERAL, "Coffee", 3)
        self.roses = add(self.garden.curated, "Roses", 10)
        self.moved = add(GENERAL, "Moved old note", 20)
        self.secret = add(PERSONAL_SPACE.curated, "Doctor", 1)
        self.gone = add(GENERAL, "Gone", 2)
        self.flagged = add(GENERAL, "Marked wrong", 1)
        self.tea = store.revise(GENERAL, self.tea.memory_id, expected_revision_id=self.tea.revision_id, title="Tea",
                                content="The user likes green tea now.", source=source, recorded_at=at(5))
        store.retract(GENERAL, self.gone.memory_id, expected_revision_id=self.gone.revision_id, source=source)
        with mock.patch("bio_ce.storage.sqlite_store.utc_now", return_value=at(0)):
            store.move(GENERAL, self.garden.curated, [self.moved.memory_id])  # moved today, text 20 days old
        store.close()
        patcher = mock.patch("bio_ce.dates.now", return_value=NOW)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.server, close = create_mcp_server(self.database, connection_id=self.grant.connection_id,
                                               token=self.token)
        self.addCleanup(close)

    def call(self, **arguments):
        async def go():
            try:
                result = await self.server.call_tool("bio_memory_list", arguments)
            except ToolError as exc:
                return ("refused", str(exc))
            content = getattr(result, "content", None) or (result[0] if isinstance(result, tuple) else result)
            return ("ok", json.loads(" ".join(getattr(item, "text", "") for item in content)))
        return asyncio.run(go())

    def titles(self, answer) -> list[str]:
        return [item["title"] for item in answer["items"]]

    def test_every_readable_space_but_personal_newest_change_first(self):
        status, answer = self.call()
        self.assertEqual(status, "ok", answer)
        self.assertEqual(self.titles(answer), ["Marked wrong", "Coffee", "Tea", "Roses", "Moved old note"])
        self.assertNotIn("Doctor", self.titles(answer))
        self.assertNotIn("Gone", self.titles(answer))
        self.assertEqual(answer["total"], len(answer["items"]))
        self.assertEqual(answer["today"]["date"], NOW.astimezone().date().isoformat())
        for item in answer["items"]:
            self.assertEqual(set(item), ITEM_FIELDS, item)
        tea = next(item for item in answer["items"] if item["title"] == "Tea")
        self.assertEqual((tea["first_saved"], tea["last_changed"], tea["days_ago"], tea["space"]),
                         (day(30), day(5), 5, "General"))

    def test_a_space_and_personal_only_by_name(self):
        status, answer = self.call(space="Garden")
        self.assertEqual(self.titles(answer), ["Roses", "Moved old note"])
        status, answer = self.call(space="Personal")
        self.assertEqual(self.titles(answer), ["Doctor"])

    def test_recent_days_count_the_text_not_the_move(self):
        status, answer = self.call(days=7)
        self.assertEqual(status, "ok", answer)
        self.assertIn("Coffee", self.titles(answer))
        self.assertIn("Tea", self.titles(answer))
        self.assertNotIn("Moved old note", self.titles(answer), "moved today, but its text is 20 days old")
        self.assertNotIn("Roses", self.titles(answer))
        status, answer = self.call(since=day(12), until=day(4))
        self.assertEqual(sorted(self.titles(answer)), ["Roses", "Tea"])

    def test_days_with_since_and_a_bad_day_are_refused(self):
        for arguments in ({"days": 7, "since": day(3)}, {"since": "yesterday"}, {"until": "2026-13-40"},
                          {"limit": 101}, {"days": -1}):
            with self.subTest(arguments=arguments):
                status, answer = self.call(**arguments)
                self.assertEqual(status, "refused", answer)

    def test_pages_follow_the_cursor_without_repeats(self):
        status, first = self.call(limit=2)
        self.assertEqual(len(first["items"]), 2)
        self.assertTrue(first["next_cursor"])
        status, second = self.call(limit=2, cursor=first["next_cursor"])
        seen = self.titles(first) + self.titles(second)
        self.assertEqual(len(seen), len(set(seen)))
        status, everything = self.call(limit=100)
        self.assertEqual(seen, self.titles(everything)[:4])
        self.assertNotIn("next_cursor", everything)
        status, answer = self.call(cursor="not-a-cursor")
        self.assertEqual(status, "refused")

    def test_it_is_one_of_the_tools_a_connection_allows(self):
        self.assertIn("bio_memory_list", TOOL_NAMES)
        self.assertIn("bio_memory_list", host_hooks.BIO_TOOLS)
        self.assertIn("bio_memory_list", host_hooks.V05_TOOLS, "an approval made before it is outdated")


class MarkedWrongIsNotListedTests(ListToolTests):
    # Runs the tests above again too; only this one marks a memory wrong.
    def test_a_memory_marked_wrong_is_not_listed(self):
        from bio_ce.desktop import DesktopMemoryService

        service = DesktopMemoryService(self.database)
        try:
            service.flag_wrong(self.control, self.flagged.memory_id)
        finally:
            service.close()
        status, answer = self.call()
        self.assertNotIn("Marked wrong", self.titles(answer))


if __name__ == "__main__":
    unittest.main()
