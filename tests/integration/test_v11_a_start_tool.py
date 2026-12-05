# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v1.1 stage A (owner 2026-12-05): bio_memory_start — what a host without hooks needs at the start of a conversation.

- today; the "always" spaces' memories (General and the other "always" spaces, never Personal or a project space),
  chosen as the session-start hook chooses them, each with a preview of at most 220 characters (truncated: true when
  cut) and its dates;
  at most 20 memories and about 8,000 characters, at least 3 for each "always" space (N3, N4); when more are there,
  always_truncated, always_total and a pointer to bio_memory_list.
- spaces (as bio_space_list), question (the same one question per server as bio_memory_pending), guide.
- [3차] N15 (a) only: every call returns everything (a second call too); the one question goes out once.
- The server instructions and the tool descriptions say to call it once at the start, unless BIO CE's start context is
  already in the conversation; the session-start hook says it already includes it.
- It is one of the tools a connection allows; an approval made before it is outdated.

Synthetic data in a scratch folder only; the clock is fixed.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from bio_ce import host_hooks
from bio_ce.authorship import user_author, with_author
from bio_ce.control_store import MODE_AUTO_MEMORY, RECALL_ALWAYS, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.host_hooks import HookRequest, run_hook
from bio_ce.mcp_server import TOOL_NAMES, create_mcp_server
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

GENERAL = MemoryScope("bio-ce-personal", "default")
NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
ITEM_FIELDS = {"memory_id", "title", "preview", "space", "first_saved", "last_changed", "days_ago"}


def at(minutes_before: int) -> str:
    return (NOW - timedelta(minutes=minutes_before)).isoformat().replace("+00:00", "Z")


class _Data(unittest.TestCase):
    general_count = 4
    content = "The user said something about {title}."

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(prefix="bio-ce-v11-a-")
        self.addCleanup(folder.cleanup)
        self.database = Path(folder.name) / "BIO-CE" / "data" / "memories.sqlite3"
        SQLiteMemoryStore(self.database).close()
        control = ControlStore(control_database_for(self.database))
        self.habits = control.create_space("Habits")
        control.set_space_recall(self.habits.space_id, RECALL_ALWAYS)
        self.garden = control.create_space("Garden")  # a project space: not recalled at the start
        self.grant, self.token = control.create_grant("claude_desktop")
        control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)
        control.set_personal_enabled(True)
        control.set_personal_access(self.grant.connection_id, can_read=True, can_write=False)
        self.control = control
        self.addCleanup(control.close)
        store = SQLiteMemoryStore(self.database)
        source = with_author(SourceProvenance("user-entered", "test"), user_author())
        minute = iter(range(10_000, 0, -1))

        def add(scope, title):
            with mock.patch("bio_ce.storage.sqlite_store.utc_now", return_value=at(next(minute))):
                return store.add(scope, title=title, content=self.content.format(title=title), source=source)
        self.habit_ids = [add(self.habits.curated, f"Habit {n}").memory_id for n in range(5)]
        self.rose = add(self.garden.curated, "Roses")
        self.secret = add(PERSONAL_SPACE.curated, "Doctor")
        self.general_ids = [add(GENERAL, f"Note {n}").memory_id for n in range(self.general_count)]
        store.close()
        patcher = mock.patch("bio_ce.dates.now", return_value=NOW)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.server, close = create_mcp_server(self.database, connection_id=self.grant.connection_id,
                                               token=self.token)
        self.addCleanup(close)

    def call(self, tool: str = "bio_memory_start", **arguments):
        async def go():
            result = await self.server.call_tool(tool, arguments)
            content = getattr(result, "content", None) or (result[0] if isinstance(result, tuple) else result)
            return json.loads(" ".join(getattr(item, "text", "") for item in content))
        return asyncio.run(go())


class StartToolTests(_Data):
    def test_today_the_always_memories_the_spaces_and_a_guide(self):
        answer = self.call()
        self.assertEqual(answer["today"]["date"], NOW.astimezone().date().isoformat())
        ids = [item["memory_id"] for item in answer["always"]]
        self.assertEqual(set(ids), set(self.general_ids) | set(self.habit_ids))
        self.assertNotIn(self.rose.memory_id, ids, "a project space is not recalled at the start")
        self.assertNotIn(self.secret.memory_id, ids, "Personal never")
        for item in answer["always"]:
            self.assertEqual(set(item), ITEM_FIELDS, "a short text is not cut, so no truncated")
        self.assertEqual({item["space"] for item in answer["always"]}, {"General", "Habits"})
        self.assertFalse(answer["always_truncated"])
        self.assertEqual(answer["always_total"], len(ids))
        names = [space["name"] for space in answer["spaces"]]
        self.assertIn("Garden", names)
        self.assertIn("Habits", names)
        guide = " ".join(answer["guide"])
        for words in ("bio_memory_search", "bio_memory_list", "days_ago", "stated or confirmed"):
            self.assertIn(words, guide)
        self.assertNotIn("question", answer, "no memory is marked wrong")

    def test_a_second_call_returns_everything_too(self):
        first, second = self.call(), self.call()
        first.pop("question", None)
        second.pop("question", None)
        self.assertEqual(first, second)

    def test_the_one_question_goes_out_once_per_server(self):
        from bio_ce.desktop import DesktopMemoryService

        service = DesktopMemoryService(self.database)
        try:
            service.flag_wrong(self.control, self.general_ids[0])
        finally:
            service.close()
        first, second = self.call(), self.call()
        self.assertEqual(first["question"]["memory_id"], self.general_ids[0])
        self.assertNotIn(self.general_ids[0], [item["memory_id"] for item in first["always"]],
                         "a memory marked wrong is not recalled")
        self.assertNotIn("question", second)
        self.assertEqual(self.call("bio_memory_pending")["items"], [], "the same one question as bio_memory_pending")

    def test_the_instructions_and_descriptions_point_to_it(self):
        text = self.server.instructions
        self.assertIn("call bio_memory_start once", text)
        self.assertIn("unless BIO CE's start context is already in this conversation", text)
        self.assertNotIn("call bio_memory_pending once", text)

        async def tools():
            listed = await self.server.list_tools()
            return {tool.name: tool.description for tool in getattr(listed, "tools", listed)}
        described = asyncio.run(tools())
        self.assertTrue(described["bio_memory_start"].startswith("Call once at the start of a conversation"))
        self.assertIn("already in bio_memory_start", described["bio_memory_pending"])
        for name in ("bio_memory_search", "bio_memory_list"):
            self.assertIn("bio_memory_start", described[name], name)

    def test_it_is_one_of_the_tools_a_connection_allows(self):
        self.assertIn("bio_memory_start", TOOL_NAMES)
        self.assertIn("bio_memory_start", host_hooks.BIO_TOOLS)
        self.assertIn("bio_memory_start", host_hooks.V05_TOOLS, "an approval made before it is outdated")


class LimitTests(_Data):
    general_count = 30

    def test_twenty_at_most_three_for_each_always_space_and_the_rest_in_the_list(self):
        answer = self.call()
        self.assertEqual(len(answer["always"]), 20)
        spaces = [item["space"] for item in answer["always"]]
        self.assertEqual(spaces.count("Habits"), 3, "General full, Habits still has its three")
        self.assertTrue(answer["always_truncated"])
        self.assertEqual(answer["always_total"], 35)
        self.assertIn("bio_memory_list", answer["more"])


class LongTextTests(_Data):
    general_count = 30
    content = "The user said something about {title}. " + "More words about it. " * 20  # over 220 characters

    def test_previews_are_cut_at_220_and_the_list_stays_within_8000_characters(self):
        answer = self.call()
        for item in answer["always"]:
            self.assertLessEqual(len(item["preview"]), 220)
            self.assertTrue(item["preview"].endswith("…") and item["truncated"] is True, item)
        self.assertLessEqual(len(json.dumps(answer["always"], ensure_ascii=False)), 8000)
        self.assertLess(len(answer["always"]), 20, "20 long previews do not fit in about 8,000 characters")
        self.assertGreaterEqual([item["space"] for item in answer["always"]].count("Habits"), 3)
        self.assertTrue(answer["always_truncated"])


class SessionHookTests(_Data):
    def test_the_session_start_hook_says_it_already_has_the_start_context(self):
        grant, token = self.control.create_grant("claude")
        self.control.set_mode(grant.connection_id, MODE_AUTO_MEMORY)
        out = io.StringIO()
        request = HookRequest("session-start", "claude", self.database, grant.connection_id, token, None, None)
        payload = {"session_id": "s1", "cwd": "C:\\x", "permission_mode": "default"}
        self.assertEqual(run_hook(request, io.StringIO(json.dumps(payload)), out), 0)
        context = json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"]
        self.assertIn("This already includes what bio_memory_start returns; don't call it in this conversation.",
                      context)


if __name__ == "__main__":
    unittest.main()
