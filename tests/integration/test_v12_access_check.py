# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Owner decisions 2026-12-08 on v1.2 (synthetic data in a scratch folder only).

A. The per-call connection check, for every connection kind (claude, codex, claude_desktop, other):
   (가) it runs outside every write transaction (the control store's and the memories file's);
   (나) in a running MCP session, a disconnect refuses the very next call (read and write tools), and so does a
        reissued token (the old one);
   (다) a briefly locked control file is retried: locked for less than the retry window the call works; locked longer
        the call is refused as busy, never as "no connection", "revoked" or "credentials rejected".
B. The uninstaller's "disconnect all" blocks the "Other AI tool" connections' tokens (also for a running server), keeps
   their rows, names and author history, names them for the person, and a reissue on the card brings them back.
E1. Every connection notes its clients: a built-in tool's connection a client whose name does not fit the tool (the
    card says so), an "Other AI tool" connection its first client and another one.
E2. A reissue clears the client notes (the warning goes; the connection stays a used one).
E3. A connection name can't be a built-in tool's name or another live connection's name.
E4. note_client takes the write lock only when it writes; a read call reads the connection's row once.
"""

from __future__ import annotations

import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock

from mcp import Client
from mcp.types import Implementation

from bio_ce import host_setup, mcp_server, other_tools
from bio_ce.authorship import SELF_CHECK_CLIENT, ai_author, with_author
from bio_ce.connections import MCPConnectionManager
from bio_ce.control_store import (
    MODE_AUTO_MEMORY,
    AccessDenied,
    ControlStore,
    ControlStoreError,
    control_database_for,
)
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.mcp_server import create_mcp_server
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from tests.integration.test_v12_other_tools import CREATE, _Fixture, payload

KINDS = ("claude", "codex", "claude_desktop", "other")
# What a busy refusal must never say (owner 2026-12-08, A (다)).
NOT_BUSY_WORDS = ("revoked", "credentials", "unavailable", "no connection", "replaced", "blocked", "unknown")


def text(result) -> str:
    return result.content[0].text if result.content else ""


class _Kinds(_Fixture):
    def connection(self, kind: str) -> tuple[str, str]:
        """A connection of this kind in Auto memory, and its token."""
        if kind == "other":
            found, _made, token = self.create(f"Tool {time.monotonic_ns()}")
            return found.connection_id, token
        grant, token = self.control.create_grant(kind, mode=MODE_AUTO_MEMORY)
        return grant.connection_id, token

    def session(self, connection_id: str, token: str, steps, *, client: str = "some-client", **server_args):
        server, close = create_mcp_server(self.paths.user_database, connection_id=connection_id, token=token,
                                          **server_args)
        self.addCleanup(close)

        async def run():
            async with Client(server, client_info=Implementation(name=client, version="1"),
                              raise_exceptions=True) as session:
                return await steps(session)
        return asyncio.run(run())


class PerCallCheckTests(_Kinds):
    """A (나): the next call of a running session is refused after a disconnect or a reissue, for every kind."""

    def test_a_disconnect_refuses_the_very_next_read_and_write_call_for_every_kind(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                cid, token = self.connection(kind)

                async def steps(session):
                    before = await session.call_tool("bio_memory_search", {"query": "helix"})
                    if kind == "other":
                        self.manager.disconnect_other(cid)
                    else:
                        self.control.revoke(cid)  # what the card's Disconnect does to the grant
                    after = {name: await session.call_tool(name, arguments) for name, arguments in (
                        ("bio_memory_search", {"query": "helix"}), ("bio_memory_list", {}),
                        ("bio_space_list", {}), ("bio_memory_start", {}), ("bio_memory_create", CREATE))}
                    return before, after
                before, after = self.session(cid, token, steps)
                self.assertFalse(before.is_error, text(before))
                for name, result in after.items():
                    self.assertTrue(result.is_error, name)
                    self.assertEqual(text(result), mcp_server.REVOKED_MESSAGE, name)
        self.assertEqual(self.service._store.search(self.general(), "helix", limit=5), (), "nothing was written")

    def test_a_reissued_token_refuses_the_old_one_on_the_very_next_call_for_every_kind(self):
        # The app reissues only "Other AI tool" tokens; the store's reissue and the server's check are the same path
        # for every kind, so it is checked for all four.
        for kind in KINDS:
            with self.subTest(kind=kind):
                cid, token = self.connection(kind)

                async def steps(session):
                    before = await session.call_tool("bio_memory_search", {"query": "helix"})
                    if kind == "other":
                        self.manager.reissue_other_token(cid)
                    else:
                        self.control.reissue_token(cid)
                    return before, [await session.call_tool("bio_memory_search", {"query": "helix"}),
                                    await session.call_tool("bio_memory_create", CREATE)]
                before, after = self.session(cid, token, steps)
                self.assertFalse(before.is_error, text(before))
                for result in after:
                    self.assertTrue(result.is_error)
                    self.assertEqual(text(result), mcp_server.TOKEN_REPLACED_MESSAGE)
                with self.assertRaises(AccessDenied):
                    create_mcp_server(self.paths.user_database, connection_id=cid, token=token)
        self.assertEqual(self.service._store.search(self.general(), "helix", limit=5), (), "nothing was written")

    def test_a_paused_connection_still_gets_the_paused_text(self):
        cid, token = self.connection("codex")
        self.control.set_mode(cid, "paused")

        async def steps(session):
            return await session.call_tool("bio_memory_search", {"query": "x"})
        self.assertTrue(text(self.session(cid, token, steps)).endswith(mcp_server.PAUSED_MESSAGE))

    def general(self) -> MemoryScope:
        return next(s for s in self.control.spaces() if s.is_general).curated


class OutsideWriteTests(_Kinds):
    """A (가): the check never runs inside a write transaction (shown on every call of a write-heavy session) and
    refuses to (a programming error) if it ever were called inside one."""

    def test_every_check_runs_outside_the_control_and_memories_write_transactions(self):
        seen: list[tuple[int, bool]] = []
        held: list[int] = [0]
        original_check = ControlStore.connection_check
        original_held = ControlStore.held_write

        def check(store, connection_id, token):
            seen.append((getattr(store, "_held", 0) or held[0], store._connection.in_transaction))
            return original_check(store, connection_id, token)

        def held_write(store):
            outer = original_held(store)

            class Counted:
                def __enter__(self):
                    outer.__enter__()
                    held[0] += 1  # a memories write happens only inside this (D-164 lock order)

                def __exit__(self, *exc):
                    held[0] -= 1
                    return outer.__exit__(*exc)
            return Counted()

        for kind in KINDS:
            with self.subTest(kind=kind):
                seen.clear()
                cid, token = self.connection(kind)

                async def steps(session):
                    made = payload(await session.call_tool("bio_memory_create", dict(CREATE, title=f"T {kind}",
                                                                                      content=f"The user {kind}.")))
                    read = payload(await session.call_tool("bio_memory_read", {"memory_id": made["memory_id"]}))
                    updated = await session.call_tool("bio_memory_update", {
                        "memory_id": made["memory_id"], "expected_revision_id": read["revision_id"],
                        "title": f"T {kind}", "content": f"The user {kind} now.", "change_type": "correction",
                        "confidence": "high", "evidence": "user_stated", "reason": "the user said so"})
                    self.assertFalse(updated.is_error, text(updated))
                    await session.call_tool("bio_memory_search", {"query": kind})
                    read = payload(await session.call_tool("bio_memory_read", {"memory_id": made["memory_id"]}))
                    retracted = await session.call_tool("bio_memory_retract", {
                        "memory_id": made["memory_id"], "expected_revision_id": read["revision_id"],
                        "reason": "the user asked"})
                    self.assertFalse(retracted.is_error, text(retracted))
                with mock.patch.object(ControlStore, "connection_check", check), \
                        mock.patch.object(ControlStore, "held_write", held_write):
                    self.session(cid, token, steps)
                self.assertGreaterEqual(len(seen), 5, "one check per call at least")
                self.assertEqual(set(seen), {(0, False)}, "never inside a write")

    def test_the_check_refuses_to_run_inside_a_write_transaction(self):
        cid, token = self.connection("other")
        with self.control.held_write():
            with self.assertRaises(RuntimeError):
                self.control.connection_check(cid, token)
        self.assertEqual(self.control.connection_check(cid, token)[1], True)


class BusyTests(_Kinds):
    """A (다): a locked control file is retried for a short, bounded time, then called busy."""

    def failing(self, times: int | None):
        """connection_check raising "database is locked" ``times`` times (None: always), then working."""
        original = ControlStore.connection_check
        calls: list[float] = []

        def check(store, connection_id, token):
            calls.append(time.monotonic())
            if times is None or len(calls) <= times:
                raise sqlite3.OperationalError("database is locked")
            return original(store, connection_id, token)
        return check, calls

    def test_a_lock_shorter_than_the_retry_window_is_waited_out(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                cid, token = self.connection(kind)
                check, calls = self.failing(3)

                async def steps(session):
                    return [await session.call_tool("bio_memory_search", {"query": "x"}),
                            await session.call_tool("bio_memory_create", dict(CREATE, title=f"B {kind}"))]
                with mock.patch.object(ControlStore, "connection_check", check):
                    results = self.session(cid, token, steps)
                for result in results:
                    self.assertFalse(result.is_error, text(result))
                self.assertGreaterEqual(len(calls), 4)

    def test_a_lock_longer_than_the_retry_window_is_refused_as_busy(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                cid, token = self.connection(kind)
                check, calls = self.failing(None)

                async def steps(session):
                    started = time.monotonic()
                    read = await session.call_tool("bio_memory_search", {"query": "x"})
                    took = time.monotonic() - started
                    write = await session.call_tool("bio_memory_create", CREATE)
                    return read, write, took
                with mock.patch.object(ControlStore, "connection_check", check):
                    read, write, took = self.session(cid, token, steps)
                for result in (read, write):
                    self.assertTrue(result.is_error)
                    self.assertEqual(text(result), mcp_server.BUSY_MESSAGE)
                    for word in NOT_BUSY_WORDS:
                        self.assertNotIn(word, text(result).lower())
                self.assertGreater(len(calls), 3, "tried again")
                self.assertGreaterEqual(took, mcp_server.CHECK_RETRY_SECONDS * 0.6)
                self.assertLess(took, mcp_server.CHECK_RETRY_SECONDS + 2.0, "bounded")
                self.assertTrue(self.control.grant(cid).active, "the connection itself is untouched")

    def test_another_sqlite_error_is_not_called_busy(self):
        cid, token = self.connection("codex")

        def broken(store, connection_id, token):
            raise sqlite3.OperationalError("disk I/O error")

        async def steps(session):
            return await session.call_tool("bio_memory_search", {"query": "x"})
        with mock.patch.object(ControlStore, "connection_check", broken):
            self.assertEqual(text(self.session(cid, token, steps)), mcp_server.UNAVAILABLE_MESSAGE)


class RealLockTests(unittest.TestCase):
    """A (다) with a real SQLite lock: after the idle release the server opens control.sqlite3 again on the next call;
    another program holding an exclusive lock on it then makes that call wait (shorter: it works) or refuses it as
    busy (longer). Only this test's own connections use the files."""

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-v12-lock-")
        self.addCleanup(temp.cleanup)
        self.database = Path(temp.name) / "BIO-CE" / "data" / "memories.sqlite3"
        SQLiteMemoryStore(self.database).close()
        with ControlStore(control_database_for(self.database)) as control:
            grant, self.token = control.create_grant("codex", mode=MODE_AUTO_MEMORY)
        self.cid = grant.connection_id

    def hold(self, ready: threading.Event, release: threading.Event) -> None:
        holder = sqlite3.connect(control_database_for(self.database), isolation_level=None, timeout=0.1)
        try:
            holder.execute("PRAGMA locking_mode = EXCLUSIVE")
            holder.execute("BEGIN EXCLUSIVE")
            holder.execute("SELECT count(*) FROM connections").fetchone()
            ready.set()
            release.wait(30)
            holder.execute("ROLLBACK")
        finally:
            holder.close()

    def run_call(self, hold_seconds: float | None):
        releases: list = []
        server, close = create_mcp_server(self.database, connection_id=self.cid, token=self.token,
                                          release_hook=releases)
        self.addCleanup(close)
        ready, release = threading.Event(), threading.Event()

        async def run():
            async with Client(server, client_info=Implementation(name="codex-mcp-client", version="1"),
                              raise_exceptions=True) as session:
                first = await session.call_tool("bio_memory_search", {"query": "x"})
                for function in releases:
                    function()  # the idle release: no file is held open by the server now
                holder = threading.Thread(target=self.hold, args=(ready, release))
                holder.start()
                self.assertTrue(ready.wait(10), "the holder got its lock")
                if hold_seconds is not None:
                    threading.Timer(hold_seconds, release.set).start()
                started = time.monotonic()
                second = await session.call_tool("bio_memory_search", {"query": "x"})
                took = time.monotonic() - started
                release.set()
                holder.join(30)
                third = await session.call_tool("bio_memory_search", {"query": "x"})
                return first, second, third, took
        return asyncio.run(run())

    def test_idle_stamp_does_not_spend_a_second_store_open_on_a_busy_file(self):
        releases = []
        server, close = create_mcp_server(self.database, connection_id=self.cid, token=self.token,
                                         release_hook=releases)
        self.addCleanup(close)
        for release in releases:
            release()
        # Model a single store open exhausting the normal busy wait. Only the
        # real per-call grant check gets that wait, never the optional stamp.
        error = sqlite3.OperationalError("database is locked")
        with mock.patch.object(mcp_server, "_open_control", side_effect=error) as opened, \
                mock.patch.object(mcp_server, "CHECK_RETRY_SECONDS", 0):
            with self.assertRaises(mcp_server.ToolError) as raised:
                asyncio.run(server.call_tool("bio_memory_search", {"query": "x"}))
        self.assertEqual(str(raised.exception), mcp_server.BUSY_MESSAGE)
        self.assertEqual(opened.call_count, 1)

    def test_held_shorter_than_the_wait_the_call_works(self):
        first, second, third, _took = self.run_call(0.5)
        for result in (first, second, third):
            self.assertFalse(result.is_error, text(result))

    def test_held_longer_the_call_is_refused_as_busy_and_the_next_one_works(self):
        first, second, third, took = self.run_call(None)
        self.assertFalse(first.is_error, text(first))
        self.assertTrue(second.is_error)
        self.assertEqual(text(second), mcp_server.BUSY_MESSAGE)
        for word in NOT_BUSY_WORDS:
            self.assertNotIn(word, text(second).lower())
        self.assertLess(took, 15, "bounded")
        self.assertFalse(third.is_error, text(third))


class UninstallBlockTests(_Kinds):
    """B: the uninstaller blocks the "Other AI tool" tokens and keeps everything else."""

    def uninstall(self, app_dir: Path | None = None) -> list[str]:
        report = self.root / "report.txt"
        report.unlink(missing_ok=True)
        env = dict(self.env, LOCALAPPDATA=str(self.root))
        self.assertEqual(self.paths.user_database, self.root / "BIO-CE" / "data" / "memories.sqlite3")
        self.assertEqual(host_setup.uninstall_disconnect(app_dir or self.exe.parent.parent, env, report=report), 0)
        return report.read_bytes().decode("utf-8").splitlines() if report.exists() else []

    def test_uninstall_blocks_the_token_keeps_the_connection_and_a_reissue_brings_it_back(self):
        found, _made, token = self.create("Gemini CLI")
        cid = found.connection_id
        unused, _made, unused_token = self.create("한글 도구")

        async def steps(session):
            made = payload(await session.call_tool("bio_memory_create", CREATE))
            names = self.uninstall()
            after_read = await session.call_tool("bio_memory_search", {"query": "helix"})
            after_write = await session.call_tool("bio_memory_create", dict(CREATE, title="After"))
            return made, names, after_read, after_write
        made, names, after_read, after_write = self.session(cid, token, steps, client="gemini-cli")
        self.assertEqual(names, ["- Gemini CLI", "- 한글 도구"], "the person is told which tools to clean by hand")
        for result in (after_read, after_write):
            self.assertTrue(result.is_error)
            self.assertEqual(text(result), mcp_server.TOKEN_BLOCKED_MESSAGE, "a running server refuses at once")
        for connection_id, old in ((cid, token), (unused.connection_id, unused_token)):
            with self.assertRaises(AccessDenied):
                create_mcp_server(self.paths.user_database, connection_id=connection_id, token=old)
            grant = self.control.grant(connection_id)
            self.assertTrue(grant.active, "not disconnected: the card stays")
            self.assertEqual(grant.mode, MODE_AUTO_MEMORY)
        notes = self.control.connection_notes(cid)
        self.assertEqual(notes["name"], "Gemini CLI")
        self.assertIn("first_client", notes)
        self.assertIn("token_blocked", notes)
        general = next(s for s in self.control.spaces() if s.is_general)
        self.assertEqual(self.bridge.memory(general.space_id, made["memory_id"])["now"]["name"], "Gemini CLI")
        # "After a reinstall": the cards are there and say the token was blocked.
        cards = {card["name"]: card for card in self.bridge.connections()["others"]}
        self.assertEqual(set(cards), {"Gemini CLI", "한글 도구"})
        self.assertTrue(cards["Gemini CLI"]["token_blocked"])
        self.assertTrue(cards["Gemini CLI"]["used"])
        again = self.bridge.reissue_other_token(cid)
        self.assertTrue(again["ok"], again)
        self.assertEqual(again["connection_id"], cid, "the same connection: the author stays")
        new = again["snippets"]["env_value"]
        self.assertNotIn("token_blocked", self.control.connection_notes(cid))
        card = next(card for card in self.bridge.connections()["others"] if card["connection_id"] == cid)
        self.assertIsNone(card["token_blocked"])

        async def works(session):
            return await session.call_tool("bio_memory_create", dict(CREATE, title="Again"))
        result = self.session(cid, new, works, client="gemini-cli")
        self.assertFalse(result.is_error, text(result))
        read = payload(self.session(cid, new, lambda s: s.call_tool("bio_memory_read", {
            "memory_id": payload(result)["memory_id"]})))
        self.assertEqual(read["author"]["connection_id"], cid)

    def test_a_disconnected_connection_is_left_as_it_is(self):
        found, _made, token = self.create("Old")
        self.manager.disconnect_other(found.connection_id)
        before = self.token_hash(found.connection_id)
        self.assertEqual(self.uninstall(), [])
        self.assertEqual(self.token_hash(found.connection_id), before)
        self.assertNotIn("token_blocked", self.control.connection_notes(found.connection_id))

    def test_builtin_connections_are_not_blocked_by_the_other_tools_step(self):
        # Their own disconnect (revoke, settings put back) is test_host_setup's; nothing here touches them.
        grant, token = self.control.create_grant("claude", mode=MODE_AUTO_MEMORY)
        before = self.token_hash(grant.connection_id)
        self.create("Grok")
        self.uninstall()
        self.assertEqual(self.token_hash(grant.connection_id), before)
        self.assertTrue(self.control.grant(grant.connection_id).active, "not referenced by any settings here")
        self.assertEqual(self.control.connection_notes(grant.connection_id), {})

    def test_another_folder_without_the_program_blocks_nothing(self):
        found, _made, token = self.create("Grok")
        self.assertEqual(self.uninstall(self.root / "not-installed"), [])
        self.assertEqual(self.control.authenticate(found.connection_id, token).connection_id, found.connection_id)

    def test_no_control_file_is_made(self):
        control = control_database_for(self.paths.user_database)
        self.control.close()
        self.service.close()
        self.manager.close()
        for suffix in ("", "-wal", "-shm"):
            Path(str(control) + suffix).unlink(missing_ok=True)
        self.assertEqual(self.uninstall(), [])
        self.assertFalse(control.exists())

    def test_the_cli_writes_the_report(self):
        from bio_ce import cli

        self.create("Cursor")
        report = self.root / "cli-report.txt"
        with mock.patch.dict("os.environ", dict(self.env, LOCALAPPDATA=str(self.root)), clear=True):
            self.assertEqual(cli.main(["disconnect-all", "--app-dir", str(self.exe.parent.parent),
                                       "--report", str(report)]), 0)
        self.assertEqual(report.read_bytes(), "- Cursor\r\n".encode("utf-8"))

    def token_hash(self, connection_id: str) -> str:
        with closing(sqlite3.connect(control_database_for(self.paths.user_database))) as raw:
            return raw.execute("SELECT token_sha256 FROM connections WHERE connection_id = ?",
                               (connection_id,)).fetchone()[0]


class ClientNoteTests(_Kinds):
    """E1, E2, E4."""

    def search(self, cid: str, token: str, client: str):
        async def steps(session):
            return await session.call_tool("bio_memory_search", {"query": "x"})
        return self.session(cid, token, steps, client=client)

    def test_a_builtin_connection_notes_a_client_that_does_not_fit_the_tool(self):
        fitting = {"claude": ("claude-code",), "codex": ("codex-mcp-client", "Codex"),
                   "claude_desktop": ("claude-ai", "local-agent-mode-bio-ce")}
        for host, names in fitting.items():
            with self.subTest(host=host):
                cid, token = self.connection(host)
                for name in names:  # the Claude app's two names both fit: no warning
                    self.search(cid, token, name)
                self.search(cid, token, SELF_CHECK_CLIENT)  # BIO CE's own check when it connects
                self.assertEqual(self.control.connection_notes(cid), {})
                card = self.builtin_card(cid)
                self.assertIsNone(card)
                self.search(cid, token, "grok-cli")
                note = json.loads(self.control.connection_notes(cid)["mismatch_client"])
                self.assertEqual(note["name"], "grok-cli")
                self.search(cid, token, "cursor")
                self.assertEqual(json.loads(self.control.connection_notes(cid)["mismatch_client"])["name"],
                                 "grok-cli", "written once")
                self.assertEqual(self.builtin_card(cid)["name"], "grok-cli")

    def builtin_card(self, connection_id: str):
        from bio_ce.webview.bridge import Bridge

        return Bridge._mismatch_client(self.control, connection_id)

    def test_the_card_shows_another_program_in_both_languages(self):
        from bio_ce.webview import texts

        self.assertIn("{client}", texts.EN["conn.warn.other_program"])
        self.assertIn("{client}", texts.KO["conn.warn.other_program"])
        self.assertIn("another program", texts.EN["conn.warn.other_program"].lower())
        self.assertIn("다른 프로그램", texts.KO["conn.warn.other_program"])
        self.assertIn("conn.warn.other_program", (Path(other_tools.__file__).parent / "webview" / "screens" / "js"
                                                  / "connections.js").read_text(encoding="utf-8"))
        self.assertIn("conn.other.warn.token_blocked", (Path(other_tools.__file__).parent / "webview" / "screens"
                                                        / "js" / "connections.js").read_text(encoding="utf-8"))
        for table in (texts.EN, texts.KO):
            self.assertIn("conn.other.warn.token_blocked", table)

    def test_other_keeps_first_and_other_client(self):
        cid, token = self.connection("other")
        self.search(cid, token, "gemini-cli")
        self.search(cid, token, "cursor")
        notes = self.control.connection_notes(cid)
        self.assertEqual(json.loads(notes["first_client"])["name"], "gemini-cli")
        self.assertEqual(json.loads(notes["other_client"])["name"], "cursor")
        self.assertNotIn("mismatch_client", notes)

    def test_a_reissue_clears_the_client_notes_and_keeps_it_a_used_connection(self):
        cid, token = self.connection("other")
        self.search(cid, token, "gemini-cli")
        self.search(cid, token, "cursor")
        self.assertIsNotNone(self.bridge.connections()["others"][0]["other_client"])
        _found, made = self.manager.reissue_other_token(cid)
        notes = self.control.connection_notes(cid)
        self.assertFalse({"first_client", "other_client", "mismatch_client"} & set(notes))
        card = self.bridge.connections()["others"][0]
        self.assertIsNone(card["other_client"], "the warning is gone")
        self.assertTrue(card["used"], "still a used connection")
        refused = self.bridge.delete_other_connection(cid)
        self.assertFalse(refused["ok"], "a used connection is never deleted (its name stays on what it wrote)")
        self.search(cid, made.env_value, "gemini-cli")
        self.assertEqual(json.loads(self.control.connection_notes(cid)["first_client"])["name"], "gemini-cli")

    def test_clear_client_notes_for_a_builtin_connection(self):
        cid, token = self.connection("codex")
        self.search(cid, token, "grok-cli")
        self.control.clear_client_notes(cid)
        self.assertNotIn("mismatch_client", self.control.connection_notes(cid))
        self.assertIsNone(self.builtin_card(cid))

    def test_note_client_takes_no_write_lock_when_nothing_is_written(self):
        cid, _token = self.connection("other")
        writes: list[int] = []
        original = ControlStore._write

        def counted(store):
            writes.append(1)
            return original(store)
        self.assertEqual(self.control.note_client(cid, {"name": "grok-cli"}), "first")
        with mock.patch.object(ControlStore, "_write", counted):
            self.assertIsNone(self.control.note_client(cid, {"name": "grok-cli"}))
            self.assertEqual(writes, [], "the same client again: read only")
            self.assertEqual(self.control.note_client(cid, {"name": "cursor"}), "other")
            self.assertEqual(len(writes), 1)
            self.assertIsNone(self.control.note_client(cid, {"name": "zed"}))
            self.assertEqual(len(writes), 1)
        codex, _token = self.connection("codex")
        with mock.patch.object(ControlStore, "_write", counted):
            self.assertIsNone(self.control.note_client(codex, {"name": "codex"}, host="codex"))
            self.assertEqual(len(writes), 1)

    def test_a_read_call_reads_the_connection_row_once(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                cid, token = self.connection(kind)
                self.search(cid, token, "warm-up")  # the first call also notes the client
                counts = {"connection_check": 0, "grant": 0, "token_matches": 0}
                originals = {name: getattr(ControlStore, name) for name in counts}

                def counting(name):
                    def wrapper(store, *args, **kwargs):
                        counts[name] += 1
                        return originals[name](store, *args, **kwargs)
                    return wrapper

                async def steps(session):
                    with mock.patch.multiple(ControlStore, **{name: counting(name) for name in counts}):
                        return await session.call_tool("bio_memory_search", {"query": "x"})
                result = self.session(cid, token, steps, client="warm-up")
                self.assertFalse(result.is_error, text(result))
                self.assertEqual(counts["connection_check"], 1)
                self.assertEqual(counts["token_matches"], 0)


class NameTests(_Kinds):
    """E3."""

    def test_builtin_tool_names_are_refused(self):
        for name in ("Claude Code", " claude   code ", "CODEX", "Claude", "claude app", "Claude 앱"):
            with self.subTest(name=name), self.assertRaises(ControlStoreError) as raised:
                self.manager.create_other_connection(name)
            self.assertIn("AI tool BIO CE connects itself", str(raised.exception))
        self.assertEqual(self.manager.other_connections(), ())
        self.manager.create_other_connection("Claude Code Router")  # only the same name

    def test_a_live_connections_name_is_refused_on_create_and_rename(self):
        first, _made, _token = self.create("Gemini CLI")
        second, _made, _token = self.create("Cursor")
        for name in ("gemini cli", "  GEMINI   CLI "):
            with self.subTest(name=name), self.assertRaises(ControlStoreError) as raised:
                self.manager.create_other_connection(name)
            self.assertIn("already has this name", str(raised.exception))
        with self.assertRaises(ControlStoreError):
            self.manager.rename_other_connection(second.connection_id, "Gemini  cli")
        with self.assertRaises(ControlStoreError):
            self.manager.rename_other_connection(second.connection_id, "codex")
        self.assertEqual(self.manager.rename_other_connection(first.connection_id, "GEMINI CLI").name, "GEMINI CLI",
                         "its own name in another case")
        self.manager.disconnect_other(first.connection_id)
        self.assertEqual(self.manager.create_other_connection("Gemini CLI")[0].name, "Gemini CLI",
                         "a disconnected connection's name is free again")

    def test_korean_and_english_messages(self):
        self.create("Gemini CLI")
        refused = self.bridge.create_other_connection("gemini cli")
        self.assertEqual(refused["error"], "Another connection already has this name. Choose another name.")
        self.control.set_ui_language("ko")
        self.assertEqual(self.bridge.create_other_connection("gemini cli")["error"],
                         "같은 이름의 연결이 이미 있습니다. 다른 이름을 쓰세요.")
        self.assertEqual(self.bridge.create_other_connection("Codex")["error"],
                         "BIO CE가 직접 연결하는 AI 도구의 이름입니다. 다른 이름을 쓰세요.")


if __name__ == "__main__":
    unittest.main()
