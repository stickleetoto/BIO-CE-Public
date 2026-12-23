# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v0.5 stage V2a (owner 2026-11-24; BIO_CE_V05_MODEL.md §6): spaces carry a description, aliases and a recall kind,
names match after a narrow normalization, an unknown name is refused (never moved to General), and the AI gets the
space list (name, description, kind, count) from the server instructions, bio_space_list and the session-start
hook. Only a person makes a space "always" (the app; no MCP path). Synthetic data only.
"""

from __future__ import annotations

import asyncio
from contextlib import closing
from io import StringIO
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from mcp import Client

from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.host_hooks import SESSION_START, HookRequest, run_hook
from bio_ce.mcp_server import create_mcp_server
from bio_ce.spaces import normalize_space_name, resolve_space
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

GENERAL = MemoryScope("bio-ce-personal", "default")
USER = SourceProvenance("user-entered", "test")


def payload(result) -> dict:
    if getattr(result, "structured_content", None):
        return dict(result.structured_content)
    return json.loads(result.content[0].text)


class _Fixture(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-v2-spaces-")
        self.addCleanup(temp.cleanup)
        self.database = Path(temp.name) / "data" / "memories.sqlite3"
        self.control = ControlStore(control_database_for(self.database))
        self.addCleanup(self.control.close)
        self.alpha = self.control.create_space("Alpha App")
        self.cpp = self.control.create_space("C++")
        self.csharp = self.control.create_space("C#")
        self.control.set_space_description(self.alpha.space_id, "The Alpha App project: builds, releases, team.")
        self.control.add_space_alias(self.alpha.space_id, "알파")
        store = SQLiteMemoryStore(self.database)
        try:
            store.add(GENERAL, title="Units", content="The user prefers metric units.", source=USER)
            store.add(self.alpha.curated, title="Alpha build", content="Alpha builds with the release script.",
                      source=USER)
            store.add(self.alpha.curated, title="Alpha team", content="Alpha has three people.", source=USER)
        finally:
            store.close()
        self.grant, self.token = self.control.create_grant("codex")
        self.control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)

    def server(self):
        server, close = create_mcp_server(self.database, connection_id=self.grant.connection_id, token=self.token)
        self.addCleanup(close)
        return server

    def call(self, tool: str, arguments: dict, *, server=None):
        server = server or self.server()

        async def run():
            async with Client(server, raise_exceptions=False) as client:
                return await client.call_tool(tool, arguments)
        return asyncio.run(run())

    def count(self, scope: MemoryScope) -> int:
        store = SQLiteMemoryStore(self.database, read_only=True)
        try:
            return store.count_current(scope)
        finally:
            store.close()


class DataTests(_Fixture):
    def test_new_columns_and_tables_are_added_only(self):
        with closing(sqlite3.connect(self.control.path)) as raw:
            columns = {row[1] for row in raw.execute("PRAGMA table_info(spaces)")}
            tables = {row[0] for row in raw.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            version = raw.execute("PRAGMA user_version").fetchone()[0]
        self.assertTrue({"description", "recall"} <= columns)
        self.assertTrue({"space_aliases", "space_moves"} <= tables)
        self.assertEqual(version, 2, "control.sqlite3 keeps user_version 2")

    def test_recall_kind_defaults(self):
        spaces = {space.display_name: space for space in self.control.spaces()}
        self.assertEqual(spaces["General"].recall_kind, "always")
        self.assertEqual(spaces["Alpha App"].recall_kind, "project")
        # A space an older version inserted (no recall value) is a project space.
        with closing(sqlite3.connect(self.control.path)) as raw:
            raw.execute("INSERT INTO spaces (space_id, kind, project, display_name, created_at) "
                        "VALUES ('space_old', 'project', 'project:old', 'Old', '2026-01-01T00:00:00Z')")
            raw.commit()
        self.assertEqual(self.control.space("space_old").recall_kind, "project")
        self.control.set_space_recall(self.alpha.space_id, "always")  # the person, in the app
        self.assertEqual(self.control.space(self.alpha.space_id).recall_kind, "always")


class MatchingTests(_Fixture):
    def test_normalization_ignores_only_case_spaces_hyphens_and_underscores(self):
        self.assertEqual(normalize_space_name(" Alpha-App "), normalize_space_name("alpha_app"))
        self.assertEqual(normalize_space_name("ＡｌｐｈａＡｐｐ"), normalize_space_name("alphaapp"))  # NFKC
        self.assertNotEqual(normalize_space_name("C++"), normalize_space_name("C#"))
        self.assertNotEqual(normalize_space_name("C++"), normalize_space_name("C"))

    def test_names_aliases_and_symbols(self):
        spaces = self.control.spaces()
        aliases = self.control.space_aliases()
        for asked in ("alpha app", "ALPHA-APP", "alpha_app", "알파"):
            with self.subTest(asked=asked):
                self.assertEqual(resolve_space(spaces, asked, aliases).space.space_id, self.alpha.space_id)
        self.assertEqual(resolve_space(spaces, "c++", aliases).space.space_id, self.cpp.space_id)
        self.assertEqual(resolve_space(spaces, "c#", aliases).space.space_id, self.csharp.space_id)

    def test_an_unknown_name_is_refused_with_close_spaces_and_nothing_goes_to_general(self):
        before = self.count(GENERAL)
        result = self.call("bio_memory_create", {
            "title": "Alpha deploys", "content": "The user deploys Alpha every Friday.", "category": "work_context",
            "confidence": "high", "evidence": "user_stated", "space": "Alpah App"})
        self.assertTrue(result.is_error)
        text = " ".join(getattr(part, "text", "") for part in result.content)
        self.assertIn("space_unknown", text)
        self.assertIn("Alpha App", text, "the closest space is suggested")
        self.assertIn("bio_space_list", text)
        self.assertEqual(self.count(GENERAL), before, "never written to General instead")
        search = self.call("bio_memory_search", {"query": "Alpha", "space": "Nowhere"})
        self.assertTrue(search.is_error)

    def test_no_space_is_refused_from_stage_v4(self):
        # Rule change, v0.5 V4b (BIO_CE_V05_MODEL.md §6.1, M10): V2 still took a create without space as General;
        # from V4 space is required and nothing is stored without it.
        result = payload(self.call("bio_memory_create", {
            "title": "Tea", "content": "The user drinks green tea in the morning.", "category": "preference",
            "confidence": "high", "evidence": "user_stated"}))
        self.assertEqual((result["status"], result["code"]), ("refused", "space_required"))
        self.assertEqual(self.count(GENERAL), 1)


class ListTests(_Fixture):
    def test_bio_space_list(self):
        listed = {item["name"]: item for item in payload(self.call("bio_space_list", {}))["spaces"]}
        self.assertEqual(listed["Alpha App"]["description"], "The Alpha App project: builds, releases, team.")
        self.assertEqual(listed["Alpha App"]["aliases"], ["알파"])
        self.assertEqual(listed["Alpha App"]["kind"], "project")
        self.assertEqual(listed["Alpha App"]["count"], 2)
        self.assertEqual(listed["General"]["kind"], "always")
        self.assertEqual(listed["General"]["count"], 1)
        self.assertNotIn("Personal", listed, "Personal only when this connection may read it")

    def test_server_instructions_list_at_most_twenty(self):
        for number in range(25):
            self.control.create_space(f"Extra {number:02d}")
        server = self.server()
        text = server.instructions
        self.assertIn("Alpha App", text)
        self.assertIn("always", text)
        self.assertIn("bio_space_list", text)
        listed = [line for line in text.splitlines() if line.startswith("- ")]
        space_lines = [line for line in listed if "memories" in line]
        self.assertLessEqual(len(space_lines), 20)
        self.assertIn("more", text)

    def test_server_instructions_say_when_to_create_a_space(self):
        # Owner 2026-11-30: create a space when none fits and a new project or large topic is clear; else General.
        text = " ".join(self.server().instructions.split())
        self.assertIn("new project or a large, lasting topic, you may create a space with bio_space_create", text)
        self.assertIn("when you are not sure, use General", text)

    def test_session_start_hook_gives_the_list(self):
        request = HookRequest(SESSION_START, "claude", self.database, self.grant.connection_id, self.token)
        out = StringIO()
        run_hook(request, StringIO(json.dumps({"session_id": "s1", "cwd": "C:/work"})), out)
        context = json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Alpha App", context)
        self.assertNotIn("The Alpha App project", context, "space descriptions have no trusted author")

    def test_no_mcp_tool_makes_a_space_always(self):
        tools = [tool.name for tool in asyncio.run(self.server().list_tools())]
        self.assertIn("bio_space_list", tools)
        self.assertFalse([name for name in tools if "recall" in name or "always" in name])


if __name__ == "__main__":
    unittest.main()
