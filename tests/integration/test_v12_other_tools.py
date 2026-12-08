# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v1.2 "Other AI tool" connections (owner decisions 2026-12-07, H1-H5, H7; synthetic data only).

- Creating one makes a ``connections`` row with host "other" in Auto memory, the default space access and Personal
  off; its token has the local prefix and ``token_kind`` "local"; the typed name is a note, not the author.
- The token is shown once (in the snippets); a reissue keeps the connection ID, refuses the old token at once (also
  in a server already running) and accepts the new one.
- The MCP server remembers the connection's first client once, a client with another name once, and nothing for the
  same client again; never for the three built-in tools.
- The app shows the author of host "other" by the connection's current name; renaming never splits it.
- No new table and no new column (the control file's tables and columns are the same before and after).
"""

from __future__ import annotations

import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import tomllib
import unittest

from mcp import Client
from mcp.types import Implementation

from bio_ce import other_tools
from bio_ce.authorship import ai_author, with_author
from bio_ce.connections import MCPConnectionManager
from bio_ce.control_store import (
    MODE_AUTO_MEMORY,
    MODE_PAUSED,
    AccessDenied,
    ControlStore,
    ControlStoreError,
    control_database_for,
)
from bio_ce.core.models import SourceProvenance
from bio_ce.desktop import AppDataPaths, DesktopMemoryService
from bio_ce.mcp_server import create_mcp_server
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.webview.bridge import Bridge, Context
from tests.integration.test_webview_bridge import FakeDialogs

CREATE = {"title": "Editor", "content": "The user edits in helix.", "category": "preference", "confidence": "high",
          "evidence": "user_stated", "reason": "the user said so", "space": "General"}


def payload(result) -> dict:
    if getattr(result, "structured_content", None):
        return dict(result.structured_content)
    return json.loads(result.content[0].text)


def schema(path: Path) -> dict[str, list[str]]:
    with closing(sqlite3.connect(path)) as raw:
        tables = [row[0] for row in raw.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
        return {table: [row[1] for row in raw.execute(f"PRAGMA table_info({table})")] for table in tables} | {
            "user_version": [str(raw.execute("PRAGMA user_version").fetchone()[0])]}


class _Fixture(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-v12-other-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.paths = AppDataPaths.under(self.root / "BIO-CE")
        self.service = DesktopMemoryService(self.paths.user_database)
        self.addCleanup(self.service.close)
        self.control = ControlStore(control_database_for(self.paths.user_database))
        self.addCleanup(self.control.close)
        self.control.set_ui_language("en")
        # The installed program, in a folder with spaces and Korean (not started by these tests).
        self.exe = self.root / "테스트 사용자" / "BIO CE" / "MCP" / "BIO-CE-MCP.exe"
        self.exe.parent.mkdir(parents=True)
        self.exe.write_bytes(b"MZ")
        self.env = {"USERPROFILE": str(self.root / "home"), "HOME": str(self.root / "home"),
                    "LOCALAPPDATA": str(self.root / "local"), "APPDATA": str(self.root / "appdata"),
                    "CODEX_HOME": str(self.root / "codex"), "CLAUDE_CONFIG_DIR": str(self.root / "claude"),
                    "PATH": "", "SYSTEMROOT": "C:\\Windows"}
        self.manager = self.make_manager(self.exe)
        self.bridge = Bridge(Context(paths=self.paths, dialogs=FakeDialogs(), service=self.service,
                                     control=self.control, connections=self.manager, clipboard=self.copied.append))

    copied: list[str]

    def make_manager(self, exe: Path) -> MCPConnectionManager:
        self.copied = getattr(self, "copied", [])
        manager = MCPConnectionManager(self.paths.user_database, self.root / "BIO-CE", env=self.env,
                                       server_executable=exe, sdk_verifier=lambda *_args: None)
        self.addCleanup(manager.close)
        return manager

    def create(self, name: str = "Gemini CLI"):
        found, made = self.manager.create_other_connection(name)
        return found, made, json.loads(made.json)["mcpServers"]["bio-ce"]["env"]["BIO_CE_CONNECTION_TOKEN"]

    def call(self, connection_id: str, token: str, steps, *, client: str = "grok-cli", version: str = "1.0.104"):
        server, close = create_mcp_server(self.paths.user_database, connection_id=connection_id, token=token)
        self.addCleanup(close)

        async def run():
            async with Client(server, client_info=Implementation(name=client, version=version),
                              raise_exceptions=True) as session:
                return await steps(session)
        return asyncio.run(run())


class ControlStoreTests(_Fixture):
    def test_a_new_other_connection(self):
        before = schema(control_database_for(self.paths.user_database))
        found, made, token = self.create("  Gemini   CLI ")
        grant = self.control.grant(found.connection_id)
        self.assertEqual((grant.host, grant.mode, grant.active), ("other", MODE_AUTO_MEMORY, True))
        self.assertEqual(found.name, "Gemini CLI")
        self.assertTrue(token.startswith("bcl_") and not token.startswith("-"))
        notes = self.control.connection_notes(found.connection_id)
        self.assertEqual(notes["name"], "Gemini CLI")
        self.assertEqual(notes["token_kind"], "local")
        self.assertEqual(Path(notes["exe"]), self.exe)
        self.assertNotIn("first_client", notes)
        self.assertFalse(found.used)
        self.assertEqual(self.control.authenticate(found.connection_id, token).connection_id, found.connection_id)
        # Default access like every other connection: General and the project spaces; Personal off.
        self.assertTrue(self.control.connection_settings(found.connection_id)["all_projects"])
        self.assertEqual(self.control.personal_access(found.connection_id), (False, False))
        self.assertEqual(schema(control_database_for(self.paths.user_database)), before, "no new table or column")
        # The snippets name the program and the arguments the manager builds for this connection.
        command, args = self.manager._mcp_server_command(found.connection_id)
        entry = tomllib.loads(made.toml)["mcp_servers"]["bio-ce"]
        self.assertEqual((entry["command"], entry["args"]), (command, list(args)))
        self.assertEqual(command, str(self.exe))
        self.assertIn("--connection", args)
        self.assertEqual(args[args.index("--connection") + 1], found.connection_id)

    def test_reissue_keeps_the_connection_and_refuses_the_old_token(self):
        found, _made, old = self.create()
        again, made = self.manager.reissue_other_token(found.connection_id)
        new = made.env_value
        self.assertEqual(again.connection_id, found.connection_id)
        self.assertNotEqual(new, old)
        self.assertTrue(new.startswith("bcl_"))
        with self.assertRaises(AccessDenied):
            self.control.authenticate(found.connection_id, old)
        self.assertEqual(self.control.authenticate(found.connection_id, new).connection_id, found.connection_id)
        self.assertEqual(json.loads(made.json)["mcpServers"]["bio-ce"]["env"]["BIO_CE_CONNECTION_TOKEN"], new)
        self.assertEqual(len([g for g in self.control.grants() if g.host == "other"]), 1, "no new connection")

    def test_rename_keeps_the_author(self):
        found, _made, _token = self.create("Cursor")
        store = self.service._store
        general = next(s for s in self.control.spaces() if s.is_general)
        source = with_author(SourceProvenance("ai-auto-memory", f"other:{found.connection_id}",
                                              {"host": "other", "connection_id": found.connection_id}),
                             ai_author("other", found.connection_id, client={"name": "cursor", "version": "1"}))
        memory = store.add(general.curated, title="Tabs", content="The user indents with tabs.", source=source)
        rows = {row["title"]: row for row in self.bridge.memories("all", "", "changed", False)["rows"]}
        self.assertEqual(rows["Tabs"]["author"], "Cursor")
        self.manager.rename_other_connection(found.connection_id, "Cursor IDE")
        detail = self.bridge.memory(general.space_id, memory.memory_id)
        self.assertEqual(detail["now"]["name"], "Cursor IDE")
        self.assertEqual(detail["now"]["connection_id"], found.connection_id)
        self.assertEqual(detail["bulk"], {"connection_id": found.connection_id, "name": "Cursor IDE"})
        self.assertNotIn("client_matches", ai_author("other", found.connection_id, client={"name": "x"}))
        # Disconnected, it keeps its name on what it wrote.
        self.manager.disconnect_other(found.connection_id)
        self.assertEqual(self.bridge.memory(general.space_id, memory.memory_id)["now"]["name"], "Cursor IDE")

    def test_delete_only_while_never_used(self):
        unused, _made, _token = self.create("Unused")
        self.manager.delete_other_connection(unused.connection_id)
        self.assertFalse(self.control.grant(unused.connection_id).active)
        self.assertEqual(self.control.connection_notes(unused.connection_id), {})
        self.assertEqual(self.manager.other_connections(), ())
        used, _made, _token = self.create("Used")
        self.control.note_client(used.connection_id, {"name": "grok-cli", "version": "1"})
        with self.assertRaises(ControlStoreError):
            self.manager.delete_other_connection(used.connection_id)
        self.assertTrue(self.control.grant(used.connection_id).active)

    def test_first_client_once_other_client_once_nothing_for_the_same_client(self):
        found, _made, _token = self.create()
        cid = found.connection_id
        self.assertEqual(self.control.note_client(cid, {"name": "grok-cli", "version": "1.0.104"}), "first")
        first = self.control.connection_notes(cid)["first_client"]
        self.assertIsNone(self.control.note_client(cid, {"name": "Grok CLI", "version": "1.0.105"}),
                          "the same name, compared without case and punctuation")
        self.assertNotIn("other_client", self.control.connection_notes(cid))
        self.assertEqual(self.control.note_client(cid, {"name": "gemini-cli", "version": "0.9"}), "other")
        other = self.control.connection_notes(cid)["other_client"]
        self.assertIsNone(self.control.note_client(cid, {"name": "cursor", "version": "2"}))
        notes = self.control.connection_notes(cid)
        self.assertEqual((notes["first_client"], notes["other_client"]), (first, other), "each written once")
        self.assertEqual(json.loads(first)["name"], "grok-cli")
        card = self.manager.other_connections()[0]
        self.assertTrue(card.used)
        self.assertEqual(card.other_client["name"], "gemini-cli")

    def test_actions_refuse_a_disconnected_or_builtin_connection(self):
        found, _made, _token = self.create()
        codex, _token = self.control.create_grant("codex")
        for cid in (codex.connection_id, "conn_missing"):
            with self.subTest(cid=cid), self.assertRaises(ControlStoreError):
                self.manager.rename_other_connection(cid, "x")
        self.manager.disconnect_other(found.connection_id)
        for action in (lambda: self.manager.reissue_other_token(found.connection_id),
                       lambda: self.manager.set_other_mode(found.connection_id, MODE_PAUSED)):
            with self.assertRaises(ControlStoreError):
                action()


class McpServerTests(_Fixture):
    def test_a_call_records_the_first_client_once_and_another_client_once(self):
        found, _made, token = self.create("Grok")
        cid = found.connection_id

        async def steps(session):
            made = payload(await session.call_tool("bio_memory_create", CREATE))
            payload(await session.call_tool("bio_memory_search", {"query": "helix"}))
            return payload(await session.call_tool("bio_memory_read", {"memory_id": made["memory_id"]}))
        read = self.call(cid, token, steps)
        notes = self.control.connection_notes(cid)
        first = json.loads(notes["first_client"])
        self.assertEqual((first["name"], first["version"]), ("grok-cli", "1.0.104"))
        self.assertNotIn("other_client", notes)
        self.assertEqual(read["author"]["host"], "other")
        self.assertEqual(read["author"]["connection_id"], cid)
        created = [entry for entry in self.control.recent_activity(limit=20) if entry.action == "create"]
        self.assertNotIn("client_mismatch", created[0].detail, "no client words for other")

        async def search(session):
            return payload(await session.call_tool("bio_memory_search", {"query": "helix"}))
        self.call(cid, token, search)  # the same client in a new server: nothing new
        self.assertEqual(self.control.connection_notes(cid)["first_client"], notes["first_client"])
        self.assertNotIn("other_client", self.control.connection_notes(cid))
        self.call(cid, token, search, client="gemini-cli", version="0.20")
        other = json.loads(self.control.connection_notes(cid)["other_client"])
        self.assertEqual(other["name"], "gemini-cli")
        cards = self.bridge.connections()["others"]
        self.assertEqual(cards[0]["other_client"]["name"], "gemini-cli")
        self.assertEqual(cards[0]["first_client"]["name"], "grok-cli")

    def test_reads_do_not_write_the_note_again(self):
        found, _made, token = self.create()

        async def steps(session):
            for _ in range(3):
                await session.call_tool("bio_memory_search", {"query": "x"})
        self.call(found.connection_id, token, steps)
        with closing(sqlite3.connect(control_database_for(self.paths.user_database))) as raw:
            stamp = raw.execute("SELECT updated_at FROM app_settings WHERE key = ?",
                                (f"connection.{found.connection_id}.first_client",)).fetchone()
        self.assertIsNotNone(stamp)
        self.call(found.connection_id, token, steps)
        with closing(sqlite3.connect(control_database_for(self.paths.user_database))) as raw:
            again = raw.execute("SELECT updated_at FROM app_settings WHERE key = ?",
                                (f"connection.{found.connection_id}.first_client",)).fetchone()
        self.assertEqual(again, stamp)

    def test_a_builtin_connection_notes_no_client(self):
        grant, token = self.control.create_grant("codex")

        async def steps(session):
            await session.call_tool("bio_memory_search", {"query": "x"})
        self.call(grant.connection_id, token, steps, client="codex-mcp-client")
        self.assertEqual(self.control.connection_notes(grant.connection_id), {})

    def test_a_reissued_token_is_refused_by_a_server_already_running(self):
        found, _made, old = self.create()
        server, close = create_mcp_server(self.paths.user_database, connection_id=found.connection_id, token=old)
        self.addCleanup(close)

        async def run():
            async with Client(server, client_info=Implementation(name="grok-cli", version="1"),
                              raise_exceptions=True) as session:
                before = await session.call_tool("bio_memory_search", {"query": "x"})
                self.manager.reissue_other_token(found.connection_id)
                after_read = await session.call_tool("bio_memory_search", {"query": "x"})
                after_write = await session.call_tool("bio_memory_create", CREATE)
                return before, after_read, after_write
        before, after_read, after_write = asyncio.run(run())
        self.assertFalse(before.is_error)
        for result in (after_read, after_write):
            self.assertTrue(result.is_error)
            self.assertIn("rejected this connection's credentials", result.content[0].text)
        with self.assertRaises(AccessDenied):
            create_mcp_server(self.paths.user_database, connection_id=found.connection_id, token=old)
        self.assertEqual(self.service._store.search(next(s for s in self.control.spaces() if s.is_general).curated,
                                                    "helix", limit=5), (), "nothing was written with the old token")

    def test_disconnect_and_pause_all_refuse_calls(self):
        found, _made, token = self.create()
        self.control.pause_all()

        async def steps(session):
            return await session.call_tool("bio_memory_search", {"query": "x"})
        self.assertTrue(self.call(found.connection_id, token, steps).is_error)
        self.manager.disconnect_other(found.connection_id)
        with self.assertRaises(AccessDenied):
            create_mcp_server(self.paths.user_database, connection_id=found.connection_id, token=token)


class BridgeTests(_Fixture):
    def test_connections_lists_the_other_cards_without_the_token(self):
        result = self.bridge.create_other_connection("Gemini CLI")
        self.assertTrue(result["ok"], result)
        token = result["snippets"]["env_value"]
        self.assertTrue(token.startswith("bcl_"))
        self.assertIn(token, result["snippets"]["json"])
        self.assertIn(token, result["snippets"]["toml"])
        self.assertNotIn(token, result["snippets"]["command_line"])
        cards = self.bridge.connections()
        self.assertTrue(cards["ok"])
        self.assertNotIn(token, json.dumps(cards, ensure_ascii=False), "shown once: never in a later read")
        self.assertNotIn(token, json.dumps(self.bridge.activity(), ensure_ascii=False))
        (card,) = cards["others"]
        self.assertEqual({key: card[key] for key in ("connection_id", "name", "mode", "used", "first_client",
                                                     "other_client", "install_moved", "token_kind", "brakes")},
                         {"connection_id": result["connection_id"], "name": "Gemini CLI", "mode": "auto_memory",
                          "used": False, "first_client": None, "other_client": None, "install_moved": False,
                          "token_kind": "local", "brakes": []})
        self.assertEqual([c["host"] for c in cards["cards"]], ["claude", "codex", "claude_desktop"],
                         "the three tools' cards are unchanged")

    def test_card_actions(self):
        made = self.bridge.create_other_connection("Cursor")
        cid = made["connection_id"]
        self.assertTrue(self.bridge.rename_other_connection(cid, "Cursor IDE")["ok"])
        self.assertTrue(self.bridge.set_other_mode(cid, "read_only")["ok"])
        self.assertFalse(self.bridge.set_other_mode(cid, "everything")["ok"])
        card = self.bridge.connections()["others"][0]
        self.assertEqual((card["name"], card["mode"]), ("Cursor IDE", "read_only"))
        again = self.bridge.reissue_other_token(cid)
        self.assertEqual(again["connection_id"], cid)
        self.assertNotEqual(again["snippets"]["env_value"], made["snippets"]["env_value"])
        self.assertTrue(self.bridge.copy_text(again["snippets"]["toml"])["ok"])
        self.assertEqual(self.copied[-1], again["snippets"]["toml"])
        self.assertFalse(self.bridge.create_other_connection("   ")["ok"])
        self.assertTrue(self.bridge.delete_other_connection(cid)["ok"])
        self.assertEqual(self.bridge.connections()["others"], [])
        used = self.bridge.create_other_connection("Grok")["connection_id"]
        self.control.note_client(used, {"name": "grok-cli"})
        refused = self.bridge.delete_other_connection(used)
        self.assertFalse(refused["ok"])
        self.assertIn("Disconnect it instead", refused["error"])
        self.assertTrue(self.bridge.disconnect_other(used)["ok"])
        self.assertEqual(self.bridge.connections()["others"], [])

    def test_korean_messages(self):
        self.control.set_ui_language("ko")
        refused = self.bridge.create_other_connection("")
        self.assertEqual(refused["error"], "연결 이름을 적어 주세요.")

    def test_the_card_says_when_the_install_folder_changed(self):
        made = self.bridge.create_other_connection("Gemini CLI")
        moved = self.root / "elsewhere" / "BIO-CE-MCP.exe"
        moved.parent.mkdir()
        moved.write_bytes(b"MZ")
        self.bridge = Bridge(Context(paths=self.paths, dialogs=FakeDialogs(), service=self.service,
                                     control=self.control, connections=self.make_manager(moved)))
        (card,) = self.bridge.connections()["others"]
        self.assertTrue(card["install_moved"])
        self.bridge.reissue_other_token(made["connection_id"])  # new snippets name the program in use
        self.assertFalse(self.bridge.connections()["others"][0]["install_moved"])

    def test_authors_and_activity_show_the_connection_name(self):
        made = self.bridge.create_other_connection("Grok")
        cid = made["connection_id"]
        token = made["snippets"]["env_value"]

        async def steps(session):
            return payload(await session.call_tool("bio_memory_create", CREATE))
        created = self.call(cid, token, steps)
        general = next(s for s in self.control.spaces() if s.is_general)
        self.assertEqual(self.bridge.memory(general.space_id, created["memory_id"])["now"]["name"], "Grok")
        self.assertIn("Grok", [row["host"] for row in self.bridge.activity()["rows"]])
        self.bridge.rename_other_connection(cid, "Grok Build")
        self.assertEqual(self.bridge.memory(general.space_id, created["memory_id"])["now"]["name"], "Grok Build")
        self.assertIn("Grok Build", [row["host"] for row in self.bridge.activity()["rows"]])

    def test_h7_another_program_on_a_builtin_connection_is_shown_not_changed(self):
        general = next(s for s in self.control.spaces() if s.is_general)
        source = with_author(SourceProvenance("ai-auto-memory", "claude:conn_c", {"host": "claude"}),
                             ai_author("claude", "conn_c", client={"name": "grok-cli", "version": "1.0.104"}))
        memory = self.service._store.add(general.curated, title="Lint", content="The user runs ruff.", source=source)
        detail = self.bridge.memory(general.space_id, memory.memory_id)
        self.assertEqual(detail["now"]["name"], "Claude Code (another program: grok-cli)")
        self.assertEqual(detail["now"]["host"], "claude", "the stored author is unchanged")
        fitting = with_author(SourceProvenance("ai-auto-memory", "claude:conn_c", {"host": "claude"}),
                              ai_author("claude", "conn_c", client={"name": "claude-code", "version": "2"}))
        same = self.service._store.add(general.curated, title="Fmt", content="The user runs black.", source=fitting)
        self.assertEqual(self.bridge.memory(general.space_id, same.memory_id)["now"]["name"], "Claude Code")

    def test_personal_stays_off_for_a_new_other_connection(self):
        self.control.set_personal_enabled(True)
        made = self.bridge.create_other_connection("Gemini CLI")
        self.assertEqual(self.control.space_access(made["connection_id"], PERSONAL_SPACE), (False, False))


if __name__ == "__main__":
    unittest.main()
