# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""D-159 (owner 2026-12-05, D1): the data folder is removed while AI apps are connected, then the user opens the
BIO CE app and accepts the first-run notice. The folder comes back, but the connections' grants were in the removed
folder: the AI apps' entries still run BIO CE's server with a connection this data does not know. The app shows
such an entry as disconnected (not as another program's ``bio-ce`` entry) and connecting again replaces it after a
backup; the MCP server and the hooks then work again with the new connection, and the old token stays refused.
A ``bio-ce`` entry that does not run BIO CE's server is still left alone. Synthetic data in a scratch folder only.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from mcp.server.mcpserver.exceptions import ToolError

from bio_ce import claude_desktop, host_hooks, host_setup, no_data
from bio_ce.connections import DESKTOP, MCPConnectionConflict
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from bio_ce.desktop import AppDataPaths, DesktopMemoryService, save_privacy_acknowledgement
from bio_ce.control_store import AccessDenied
from bio_ce.mcp_server import NO_DATA_MESSAGE, TOKEN_ENVIRONMENT_VARIABLE, DataFolderMissing, create_mcp_server
from tests.integration.test_host_setup import CLAUDE_JSON, CLAUDE_SETTINGS, CODEX_CONFIG, FakeHosts

HOSTS = ("claude", "codex", DESKTOP)
DESKTOP_SETTINGS = {"globalShortcut": "Ctrl+Space", "mcpServers": {"other": {"command": "other.exe", "args": []}}}


class _Profile:
    """A Windows profile in a scratch folder with Claude Code, Codex and the Claude desktop app (Store) set up."""

    def __init__(self, case: unittest.TestCase) -> None:
        scratch = tempfile.TemporaryDirectory(prefix="bio-ce-d159-reconnect-")
        case.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        self.local = root / "Local"
        self.paths = AppDataPaths.under(self.local / "BIO-CE")
        for name in ("home", "codex", "claude", "Roaming"):
            (root / name).mkdir()
        self.env = dict(os.environ, LOCALAPPDATA=str(self.local), APPDATA=str(root / "Roaming"),
                        USERPROFILE=str(root / "home"), HOME=str(root / "home"), CODEX_HOME=str(root / "codex"),
                        CLAUDE_CONFIG_DIR=str(root / "claude"))
        (root / "claude" / ".claude.json").write_text(json.dumps(CLAUDE_JSON, indent=2), encoding="utf-8")
        (root / "claude" / "settings.json").write_text(json.dumps(CLAUDE_SETTINGS, indent=4), encoding="utf-8")
        (root / "codex" / "config.toml").write_bytes(CODEX_CONFIG.encode("utf-8"))
        (self.local / "Packages" / "Claude_pzs8sxrjxfjjc").mkdir(parents=True)
        self.desktop_file = self.local / "Claude-Data" / "claude_pzs8sxrjxfjjc" / claude_desktop.CONFIG_NAME
        self.desktop_file.parent.mkdir(parents=True)
        self.desktop_file.write_text(json.dumps(DESKTOP_SETTINGS, indent=2), encoding="utf-8")
        self.case = case
        self.service = self.manager = None

    def open_app(self) -> FakeHosts:
        """What the app does when the first-run notice is accepted (webview.app.open_data)."""
        self.close_app()
        save_privacy_acknowledgement(self.paths.settings_file)
        self.service = DesktopMemoryService(self.paths.user_database)
        self.manager = FakeHosts(self.service.database, self.paths.root, env=self.env,
                                 sdk_verifier=lambda *_args: None)
        return self.manager

    def close_app(self) -> None:
        if self.manager is not None:
            self.manager.close()
            self.service.close()
            self.service = self.manager = None

    def entry(self, host: str) -> dict:
        if host == DESKTOP:
            return claude_desktop.entry(claude_desktop.read_config(self.desktop_file)[0])
        return self.manager._read_entry(host)

    def credentials(self, host: str) -> tuple[str, str]:
        entry = self.entry(host)
        return entry["args"][entry["args"].index("--connection") + 1], entry["env"][TOKEN_ENVIRONMENT_VARIABLE]


def _search(database: Path, connection: str, token: str) -> str:
    """One bio_memory_search through a new MCP server for this connection (as after restarting the AI app). A server
    that refuses to start (no data, or credentials this data does not know) is a refusal too."""
    try:
        server, close = create_mcp_server(database, connection_id=connection, token=token)
    except (DataFolderMissing, AccessDenied) as exc:
        return f"refused at start: {exc}"

    async def go():
        try:
            result = await server.call_tool("bio_memory_search", {"query": "green tea"})
        except ToolError as exc:
            return f"refused: {exc}"
        content = getattr(result, "content", None) or (result[0] if isinstance(result, tuple) else result)
        return " ".join(getattr(item, "text", str(item)) for item in content)
    try:
        return asyncio.run(go())
    finally:
        close()


def _hook(database: Path, host: str, connection: str, token: str) -> str:
    out = io.StringIO()
    code = host_hooks.run_hook(host_hooks.HookRequest("session-start", host, database, connection, token, None, None),
                               io.StringIO(json.dumps({"session_id": "s1", "cwd": "C:\\"})), out)
    assert code == 0
    return out.getvalue()


class ReconnectAfterTheFolderWasRemovedTests(unittest.TestCase):
    def setUp(self) -> None:
        self.profile = _Profile(self)
        self.addCleanup(self.profile.close_app)
        manager = self.profile.open_app()
        for host in HOSTS:
            self.assertTrue(host_setup.connect_all(manager, host, approved=True).ok, host)
        self.old = {host: self.profile.credentials(host) for host in HOSTS}
        self.profile.close_app()
        shutil.rmtree(self.profile.paths.root)  # removed by hand while the AI apps stay connected

    def test_the_card_says_disconnected_and_connecting_again_makes_the_server_and_hooks_work(self):
        database = self.profile.paths.user_database
        manager = self.profile.open_app()  # the user opens the app and accepts the first-run notice
        self.assertTrue(database.is_file())
        store = SQLiteMemoryStore(database)
        store.add(MemoryScope("bio-ce-personal", "default"), title="Tea", content="The user likes green tea.",
                  source=SourceProvenance("user-entered", "test"))
        store.close()
        for host in HOSTS:
            with self.subTest(host=host):
                status = manager.status(host)
                self.assertFalse(status.connected)
                self.assertTrue(status.stale, status)
                self.assertFalse(status.configuration_conflict, "not another program's entry")
                result = host_setup.connect_all(manager, host, approved=True)
                self.assertTrue(result.ok, result)
                self.assertTrue(manager.status(host).connected)
                connection, token = self.profile.credentials(host)
                self.assertNotEqual(connection, self.old[host][0])
                self.assertIn("green tea", _search(database, connection, token))
                old_answer = _search(database, *self.old[host])
                self.assertTrue(old_answer.startswith("refused"), old_answer)  # the old token stays refused
                if host != DESKTOP:
                    self.assertTrue(manager.status(host).hooks_installed)
                    self.assertIn("green tea", _hook(database, host, connection, token))
        claude = json.loads((Path(self.profile.env["CLAUDE_CONFIG_DIR"]) / ".claude.json").read_text("utf-8"))
        self.assertEqual(claude["mcpServers"]["other"], CLAUDE_JSON["mcpServers"]["other"], "others stay")
        desktop = json.loads(self.profile.desktop_file.read_text(encoding="utf-8"))
        self.assertEqual(desktop["mcpServers"]["other"], DESKTOP_SETTINGS["mcpServers"]["other"])
        backups = list((self.profile.paths.root / "connections" / "backups").iterdir())
        self.assertTrue(any(path.name.startswith("claude_desktop-") for path in backups), backups)

    def test_a_disconnected_entry_can_be_removed(self):
        manager = self.profile.open_app()
        for host in HOSTS:
            with self.subTest(host=host):
                host_setup.disconnect_all(manager, host, approved=True)
                self.assertIsNone(self.profile.entry(host))
                self.assertFalse(manager.status(host).stale)

    def test_before_the_app_is_opened_the_server_says_what_to_do(self):
        # The step the AI app is told matches what brings the connection back: open the app, accept the notice,
        # connect this AI app again.
        # A server that was running says data_folder_missing (test_d159_no_new_data_folder); one the AI app starts
        # now refuses to start with the same steps.
        for text in (no_data.NEXT_STEP, NO_DATA_MESSAGE):
            for words in ("Open the BIO CE app", "first-run notice", "connect this AI app again", "첫 안내를 확인"):
                self.assertIn(words, text)
        answer = _search(self.profile.paths.user_database, *self.old["claude"])
        self.assertIn("connect this AI app again", answer)
        self.assertFalse(self.profile.paths.root.exists())


class AnotherProgramsEntryTests(unittest.TestCase):
    def test_a_bio_ce_entry_that_runs_another_program_is_left_alone(self):
        profile = _Profile(self)
        self.addCleanup(profile.close_app)
        manager = profile.open_app()
        foreign = {"command": "other-memory.exe", "args": ["serve", "--connection", "conn_x"], "env": {}}
        data = json.loads(profile.desktop_file.read_text(encoding="utf-8"))
        data["mcpServers"]["bio-ce"] = foreign
        profile.desktop_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
        before = profile.desktop_file.read_bytes()
        status = manager.status(DESKTOP)
        self.assertTrue(status.configuration_conflict)
        self.assertFalse(status.stale)
        with self.assertRaises(MCPConnectionConflict):
            manager.connect(DESKTOP, approved=True)
        with self.assertRaises(MCPConnectionConflict):
            manager.disconnect(DESKTOP, approved=True)
        self.assertEqual(profile.desktop_file.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
