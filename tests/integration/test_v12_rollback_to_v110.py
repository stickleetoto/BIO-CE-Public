# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Going back from v1.2 to 1.1.0 with "Other AI tool" connections (owner 2026-12-07; synthetic data only).

v1.2 makes two "Other AI tool" connections: one writes a memory through MCP (so its first client is noted), the other
gets its token reissued. Then 1.1.0's own code (``git archive`` of the 1.1.0 final candidate this line starts from)
runs in another process on the same folder:

- the files pass integrity_check at the same user_version;
- the connection keeps working: it reads what it wrote (author host "other") and writes a memory;
- the reissued connection refuses its old token and accepts the new one;
- the Connections screen's read opens without an error and lists only 1.1.0's three tools;
- "Pause all AI access" pauses the other connection too, and its calls are refused.

Last, v1.2 opens the folder again: the name and the first client are still there, the card shows again, and the
memory 1.1.0 wrote through that connection shows under the connection's name.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest

from mcp import Client
from mcp.types import Implementation

from bio_ce.connections import MCPConnectionManager
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.desktop import AppDataPaths, DesktopMemoryService
from bio_ce.mcp_server import create_mcp_server
from bio_ce.webview.bridge import Bridge, Context
from tests.integration.test_webview_bridge import FakeDialogs

ROOT = Path(__file__).resolve().parents[2]
BASE = "86903d5"  # 1.1.0, the final candidate v1.2 starts from
CREATE = {"category": "preference", "confidence": "high", "evidence": "user_stated", "reason": "the user said so",
          "space": "General"}

CHILD = r"""
import asyncio, json, sqlite3, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
args = json.loads(sys.argv[2])
import bio_ce
from bio_ce.control_store import AccessDenied, ControlStore, control_database_for
from bio_ce.mcp_server import create_mcp_server

database = Path(args["database"])
out = {"version": bio_ce.__version__, "module": bio_ce.__file__}
for path in (database, database.with_name("control.sqlite3")):
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    out[path.name] = {"user_version": connection.execute("PRAGMA user_version").fetchone()[0],
                      "integrity": connection.execute("PRAGMA integrity_check").fetchone()[0]}
    connection.close()


def server_for(connection_id, token):
    try:
        return create_mcp_server(database, connection_id=connection_id, token=token)
    except AccessDenied:
        return None


async def call(server, name, arguments):
    result = await server.call_tool(name, arguments)
    content = getattr(result, "content", None) or (result[0] if isinstance(result, tuple) else result)
    text = " ".join(getattr(item, "text", "") for item in content)
    try:
        return json.loads(text)
    except ValueError:
        return {"error": text, "is_error": bool(getattr(result, "is_error", False))}


async def main():
    server, close = server_for(args["used_id"], args["used_token"])
    out["read"] = await call(server, "bio_memory_read", {"memory_id": args["memory_id"]})
    out["search"] = [hit["title"] for hit in (await call(server, "bio_memory_search", {"query": "helix"}))["results"]]
    out["created"] = await call(server, "bio_memory_create", {
        "title": "Written by 1.1.0", "content": "The user plays chess on Sundays.", "category": "preference",
        "confidence": "high", "evidence": "user_stated", "reason": "said", "space": "General"})
    close()
    out["old_token_refused"] = server_for(args["reissued_id"], args["old_token"]) is None
    fresh = server_for(args["reissued_id"], args["new_token"])
    out["new_token_works"] = fresh is not None
    if fresh is not None:
        out["new_token_search"] = "results" in await call(fresh[0], "bio_memory_search", {"query": "helix"})
        fresh[1]()

    from bio_ce.connections import MCPConnectionManager
    from bio_ce.desktop import AppDataPaths, DesktopMemoryService
    from bio_ce.webview.bridge import Bridge, Context

    class Dialogs:
        def confirm_native(self, *a): return False
        def ask_folder(self): return None
        def ask_open_file(self, kinds=None): return None
        def ask_save_file(self, name): return None

    service = DesktopMemoryService(database)
    control = ControlStore(control_database_for(database))
    manager = MCPConnectionManager(database, database.parent.parent, env=args["env"],
                                   server_executable=Path(args["exe"]))
    bridge = Bridge(Context(paths=AppDataPaths.under(database.parent.parent), dialogs=Dialogs(), service=service,
                            control=control, connections=manager))
    cards = bridge.connections()
    out["cards"] = {"ok": cards.get("ok"), "hosts": [card["host"] for card in cards.get("cards", [])]}
    out["activity_ok"] = bridge.activity().get("ok")
    out["paused"] = bridge.pause_all()
    manager.close(); control.close(); service.close()
    server, close = server_for(args["used_id"], args["used_token"])
    try:
        out["after_pause"] = await call(server, "bio_memory_search", {"query": "helix"})
    except Exception as exc:  # the refusal reaches a direct call as ToolError
        out["after_pause"] = {"error": str(exc)}
    close()

asyncio.run(main())
print(json.dumps(out))
"""


class RollbackTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(prefix="bio-ce-v12-rollback-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.paths = AppDataPaths.under(self.root / "BIO-CE")
        DesktopMemoryService(self.paths.user_database).close()
        self.exe = self.root / "BIO CE" / "MCP" / "BIO-CE-MCP.exe"
        self.exe.parent.mkdir(parents=True)
        self.exe.write_bytes(b"MZ")
        self.env = {"USERPROFILE": str(self.root / "home"), "HOME": str(self.root / "home"),
                    "LOCALAPPDATA": str(self.root / "local"), "APPDATA": str(self.root / "appdata"),
                    "CODEX_HOME": str(self.root / "codex"), "CLAUDE_CONFIG_DIR": str(self.root / "claude"),
                    "PATH": "", "SYSTEMROOT": "C:\\Windows"}

    def manager(self) -> MCPConnectionManager:
        manager = MCPConnectionManager(self.paths.user_database, self.root / "BIO-CE", env=self.env,
                                       server_executable=self.exe)
        self.addCleanup(manager.close)
        return manager

    def export_src(self) -> Path:
        known = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--verify", "--quiet", f"{BASE}^{{commit}}"],
                               capture_output=True, text=True, timeout=30)
        if known.returncode:
            self.skipTest(f"{BASE} is not in this clone")
        archive = self.root / "old.tar"
        subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar", "-o", str(archive), BASE, "src"],
                       check=True, timeout=60)
        with tarfile.open(archive) as bundle:
            bundle.extractall(self.root / "old", filter="data")
        return self.root / "old" / "src"

    def write_through(self, connection_id: str, token: str) -> dict:
        server, close = create_mcp_server(self.paths.user_database, connection_id=connection_id, token=token)
        try:
            async def run():
                async with Client(server, client_info=Implementation(name="grok-cli", version="1.0.104"),
                                  raise_exceptions=True) as session:
                    result = await session.call_tool("bio_memory_create", {
                        "title": "Editor", "content": "The user edits in helix.", **CREATE})
                    return json.loads(result.content[0].text)
            return asyncio.run(run())
        finally:
            close()

    def test_110_opens_uses_and_pauses_other_connections(self):
        manager = self.manager()
        used, made = manager.create_other_connection("Grok")
        written = self.write_through(used.connection_id, made.env_value)
        self.assertEqual(written.get("status"), "created", written)
        reissued, first = manager.create_other_connection("Gemini CLI")
        _again, second = manager.reissue_other_token(reissued.connection_id)
        manager.close()

        old_src = self.export_src()
        args = {"database": str(self.paths.user_database), "used_id": used.connection_id,
                "used_token": made.env_value, "memory_id": written["memory_id"],
                "reissued_id": reissued.connection_id, "old_token": first.env_value, "new_token": second.env_value,
                "env": self.env, "exe": str(self.exe)}
        done = subprocess.run([sys.executable, "-c", CHILD, str(old_src), json.dumps(args)], capture_output=True,
                              text=True, encoding="utf-8", timeout=180, cwd=self.root)
        self.assertEqual(done.returncode, 0, done.stderr[-3000:])
        old = json.loads(done.stdout)
        self.assertEqual(old["version"], "1.1.0")
        self.assertTrue(Path(old["module"]).resolve().is_relative_to(old_src.resolve()), old["module"])
        self.assertEqual(old["memories.sqlite3"], {"user_version": 1, "integrity": "ok"})
        self.assertEqual(old["control.sqlite3"], {"user_version": 2, "integrity": "ok"})
        self.assertEqual(old["read"]["title"], "Editor")
        self.assertEqual(old["read"]["author"]["host"], "other")
        self.assertEqual(old["read"]["author"]["connection_id"], used.connection_id)
        self.assertIn("Editor", old["search"])
        self.assertEqual(old["created"].get("status"), "created", old["created"])
        self.assertTrue(old["old_token_refused"])
        self.assertTrue(old["new_token_works"])
        self.assertTrue(old["new_token_search"])
        self.assertEqual(old["cards"], {"ok": True, "hosts": ["claude", "codex", "claude_desktop"]})
        self.assertTrue(old["activity_ok"])
        self.assertGreaterEqual(old["paused"]["paused"], 2)
        self.assertNotIn("results", old["after_pause"], old["after_pause"])
        self.assertIn("paused", old["after_pause"]["error"])

        # Back on v1.2: everything is still there.
        with ControlStore(control_database_for(self.paths.user_database)) as control:
            notes = control.connection_notes(used.connection_id)
            self.assertEqual(notes["name"], "Grok")
            self.assertEqual(json.loads(notes["first_client"])["name"], "grok-cli")
            service = DesktopMemoryService(self.paths.user_database)
            self.addCleanup(service.close)
            bridge = Bridge(Context(paths=self.paths, dialogs=FakeDialogs(), service=service, control=control,
                                    connections=self.manager()))
            control.set_ui_language("en")
            others = {card["name"]: card for card in bridge.connections()["others"]}
            self.assertEqual(set(others), {"Grok", "Gemini CLI"})
            self.assertEqual(others["Grok"]["mode"], "paused")
            self.assertTrue(others["Grok"]["used"])
            general = next(s for s in control.spaces() if s.is_general)
            detail = bridge.memory(general.space_id, old["created"]["memory_id"])
            self.assertEqual(detail["now"]["name"], "Grok")


if __name__ == "__main__":
    unittest.main()
