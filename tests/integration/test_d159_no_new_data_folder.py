# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""D-159 (owner 2026-12-04): a program an AI app starts never makes the BIO CE data folder, also while it runs.

An AI app packaged with MSIX (the Claude desktop app, the Codex app) moves a new top-level folder its programs make
in LocalAppData into its own private storage; BIO CE and the other AI apps would never see what is written there,
so the memories would split. The MCP server already refused to start without the data folder (v0.4.3 E); it still
made the folder again when the folder went away while it ran (removed with the data at uninstall, or by hand), and so
did the Stop hook. Now: the MCP server and the hooks write nothing and say why (code ``data_folder_missing``, next
step: open the BIO CE app once); hooks still never block the AI app (exit 0). Setup and the BIO CE app make the
folder. Synthetic data in a scratch folder only.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import unittest
from unittest import mock

from mcp.server.mcpserver.exceptions import ToolError

from bio_ce import no_data
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.host_hooks import SESSION_START, STOP, STOP_EXTRACT_ENV, USER_PROMPT, HookRequest, run_hook
from bio_ce.mcp_server import create_mcp_server
from bio_ce.server_registry import ServerRegistration
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

REPOSITORY = Path(__file__).resolve().parents[2]
CODE = "data_folder_missing"
NEXT_STEP = "Open the BIO CE app"


class _Data:
    """A synthetic data folder ``<scratch>/Local/BIO-CE/data`` with one memory and one Auto memory connection."""

    def __init__(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-d159-")
        self.top = Path(self.temp.name) / "Local" / "BIO-CE"
        self.database = self.top / "data" / "memories.sqlite3"
        store = SQLiteMemoryStore(self.database)
        self.memory = store.add(MemoryScope("bio-ce-personal", "default"), title="Seed",
                                content="A synthetic seed note.", source=SourceProvenance("user-entered", "test"))
        store.close()
        control = ControlStore(control_database_for(self.database))
        self.grant, self.token = control.create_grant("codex")
        control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)
        control.close()

    def remove(self) -> None:
        shutil.rmtree(self.top)

    def cleanup(self) -> None:
        self.temp.cleanup()


def _says_why(test: unittest.TestCase, answer: object) -> None:
    """A tool's answer with the data folder gone: a refusal or a tool error, with the code and the next step."""
    text = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
    test.assertIn(CODE, text)
    test.assertIn(NEXT_STEP, text)


class RunningServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = _Data()
        self.release: list = []
        self.server, self.close = create_mcp_server(self.data.database, connection_id=self.data.grant.connection_id,
                                                    token=self.data.token, release_hook=self.release)

    def tearDown(self) -> None:
        self.close()
        self.data.cleanup()

    def call(self, tool: str, /, **arguments) -> object:
        async def go():
            try:
                result = await self.server.call_tool(tool, arguments)
            except ToolError as exc:
                return str(exc)
            content = getattr(result, "content", None) or (result[0] if isinstance(result, tuple) else result)
            texts = [getattr(item, "text", "") for item in content] if isinstance(content, list) else [str(content)]
            try:
                return json.loads(texts[0])
            except (ValueError, IndexError):
                return " ".join(texts)
        return asyncio.run(go())

    def idle_then(self, remove) -> None:
        """The server works, goes idle (its files closed, as after the idle timeout), then ``remove`` runs."""
        answer = self.call("bio_memory_search", query="Seed")
        self.assertIsInstance(answer, dict, answer)
        self.assertIn(self.data.memory.memory_id, json.dumps(answer))
        self.release[0]()
        remove()

    def test_no_tool_makes_the_data_folder_again_after_it_was_removed(self):
        self.idle_then(self.data.remove)
        memory_id, revision_id = self.data.memory.memory_id, self.data.memory.revision_id
        calls = (
            ("bio_memory_search", {"query": "Seed"}),
            ("bio_memory_read", {"memory_id": memory_id}),
            ("bio_memory_history", {"memory_id": memory_id}),
            ("bio_memory_pending", {}),
            ("bio_space_list", {}),
            ("bio_memory_create", {"title": "Tea", "content": "The user said they like green tea.",
                                   "category": "preference", "confidence": "high", "evidence": "user_stated",
                                   "space": "General"}),
            ("bio_memory_update", {"memory_id": memory_id, "expected_revision_id": revision_id, "title": "Seed",
                                   "content": "A changed synthetic note.", "change_type": "update",
                                   "confidence": "high", "evidence": "user_stated"}),
            ("bio_memory_retract", {"memory_id": memory_id, "expected_revision_id": revision_id}),
            ("bio_memory_move", {"memory_ids": [memory_id], "to_space": "General"}),
            ("bio_space_create", {"name": "Garden", "description": "Plants on the balcony."}),
            ("bio_memory_resolve_flag", {"memory_id": memory_id, "outcome": "kept"}),
        )
        for name, arguments in calls:
            with self.subTest(tool=name):
                answer = self.call(name, **arguments)
                self.assertFalse(self.data.top.exists(), f"{name} made {self.data.top}")
                _says_why(self, answer)

    def test_a_removed_memories_file_gets_no_new_one(self):
        def remove_file():
            for suffix in ("", "-wal", "-shm"):
                Path(f"{self.data.database}{suffix}").unlink(missing_ok=True)
        self.idle_then(remove_file)
        for name, arguments in (("bio_memory_search", {"query": "Seed"}),
                                ("bio_memory_create", {"title": "Tea", "content": "The user said they like tea.",
                                                       "category": "preference", "confidence": "high",
                                                       "evidence": "user_stated", "space": "General"})):
            with self.subTest(tool=name):
                _says_why(self, self.call(name, **arguments))
                self.assertFalse(self.data.database.exists())

    def test_with_the_data_folder_there_the_tools_work_after_idle(self):
        # Positive control: the guard does not stop a server whose data is there.
        self.idle_then(lambda: None)
        answer = self.call("bio_memory_create", title="Tea", content="The user said they like green tea.",
                           category="preference", confidence="high", evidence="user_stated", space="General")
        self.assertIsInstance(answer, dict)
        self.assertEqual(answer.get("status"), "created", answer)


class ServerRecordTests(unittest.TestCase):
    def test_the_servers_record_is_not_written_without_the_data_folder(self):
        data = _Data()
        try:
            ticks = iter(range(0, 10_000, 100))
            registration = ServerRegistration(data.database.parent, connection_id="conn_x", parent_pid=os.getpid(),
                                              clock=lambda: next(ticks))
            data.remove()
            registration.count("bio_memory_search")
            registration.touch()  # a minute later: the record would be written again
            registration.remove()
            self.assertFalse(data.top.exists())
        finally:
            data.cleanup()


class HookTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = _Data()
        self.data.remove()

    def tearDown(self) -> None:
        self.data.cleanup()

    def run_hook(self, event: str) -> tuple[int, str]:
        request = HookRequest(event, "claude", self.data.database, self.data.grant.connection_id, self.data.token,
                              None, None)
        payload = json.dumps({"session_id": "s1", "prompt": "tea?", "cwd": "C:\\", "permission_mode": "default"})
        out = io.StringIO()
        with mock.patch.dict(os.environ, {STOP_EXTRACT_ENV: "1", "CLAUDECODE": "1"}):
            code = run_hook(request, io.StringIO(payload), out)
        return code, out.getvalue()

    def test_the_stop_hook_does_not_make_the_data_folder(self):
        code, _out = self.run_hook(STOP)
        self.assertEqual(code, 0)
        self.assertFalse(self.data.top.exists())

    def test_the_notice_is_one_line_and_other_tools_get_nothing(self):
        # Owner 2026-12-05 D2: an exception to the 11-28 "a data problem prints nothing" rule, with conditions: one
        # line, exit code 0, and under another tool that runs Claude Code's hooks (Grok, Devin) nothing at all.
        self.assertNotIn("\n", no_data.HOOK_CONTEXT)
        self.assertLess(len(no_data.HOOK_CONTEXT), 500)
        for marker in ("GROK_HOOK_EVENT", "DEVIN_PROJECT_DIR"):
            with self.subTest(marker=marker), mock.patch.dict(os.environ, {marker: "1"}):
                code, out = self.run_hook(USER_PROMPT)
                self.assertEqual((code, out), (0, ""))
                self.assertFalse(self.data.top.exists())

    def test_the_context_hooks_say_why_and_make_nothing(self):
        for event in (SESSION_START, USER_PROMPT):
            with self.subTest(event=event):
                code, out = self.run_hook(event)
                self.assertEqual(code, 0)  # never blocks the AI app
                context = json.loads(out)["hookSpecificOutput"]["additionalContext"]
                _says_why(self, context)
                self.assertFalse(self.data.top.exists())


class AppAndSetupTests(unittest.TestCase):
    def test_the_app_makes_the_folder_only_when_the_notice_is_accepted(self):
        # Owner 2026-12-05 D1 option B: the app does not make the folder at start, so closing the first-run notice
        # still creates nothing (README; release_e2e first-run-notice-closed-creates-nothing). Setup makes the empty
        # folder; accepting the notice (open_data) makes it too when it is gone.
        from bio_ce.webview.app import Context, open_data
        from bio_ce.desktop import AppDataPaths

        with tempfile.TemporaryDirectory(prefix="bio-ce-d159-app-") as temp:
            paths = AppDataPaths.under(Path(temp) / "BIO-CE")
            context = Context(paths=paths, dialogs=None, clipboard=lambda _text: None, open_file=lambda _path: None)
            self.assertFalse(paths.root.exists())
            open_data(context)
            try:
                self.assertEqual(context.state, "ready")
                self.assertTrue(paths.user_database.is_file())
                self.assertTrue(paths.settings_file.is_file())
            finally:
                context.service.close()
                context.connections.close()
        source = (REPOSITORY / "src" / "bio_ce" / "webview" / "app.py").read_text(encoding="utf-8")
        start = source[source.index("def run("):source.index("    if acknowledged:", source.index("def run("))]
        self.assertNotIn("mkdir", start)
        self.assertNotIn("ensure_data_root", source)

    def test_setup_makes_the_top_level_folder_and_never_removes_it(self):
        script = (REPOSITORY / "packaging" / "BIO-CE.iss").read_text(encoding="utf-8-sig")
        self.assertIn("[Dirs]", script)
        section = script.split("[Dirs]", 1)[1].split("\n[", 1)[0]
        lines = [line for line in section.splitlines() if line.startswith("Name:")]
        self.assertEqual(len(lines), 1, lines)
        self.assertRegex(lines[0], re.escape(r'Name: "{localappdata}\BIO-CE"'))
        self.assertIn("uninsneveruninstall", lines[0])


if __name__ == "__main__":
    unittest.main()
