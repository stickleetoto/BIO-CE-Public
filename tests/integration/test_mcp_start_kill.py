# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""An MCP server killed right after it starts, again and again (owner approval 2026-11-25).

AI hosts start a BIO CE server for a status check (mcpServerStatus/list) and cancel it at once, many times a day. A
server killed that way can't remove its own record or close its database files. Here the server is killed at once,
during start-up, after ``initialize`` and after ``tools/list``, twelve times; then one normal session runs and ends
(as the host's next conversation would). Afterwards no server record is left, no -wal or -shm is left beside either
database, both databases pass ``integrity_check``, and the memories are exactly what they were. Synthetic data only.
"""

from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import random
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.mcp_server import TOKEN_ENVIRONMENT_VARIABLE
from bio_ce.server_registry import folder as records_folder
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

GENERAL = MemoryScope("bio-ce-personal", "default")
_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# The base interpreter, as in test_mcp_server_lifetime: a venv python.exe is a stub whose kill leaves the server.
PYTHON = getattr(sys, "_base_executable", sys.executable)
PYTHONPATH = os.pathsep.join(entry for entry in sys.path if entry)
INITIALIZE = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                         "clientInfo": {"name": "kill-test", "version": "0"}}}
INITIALIZED = {"jsonrpc": "2.0", "method": "notifications/initialized"}
TOOLS = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
SEARCH = {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
          "params": {"name": "bio_memory_search", "arguments": {"query": "tea"}}}


def rows(database: Path) -> list[tuple]:
    """Every memory and revision row, read without touching the files (no -wal or -shm is made)."""
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro&immutable=1", uri=True)) as raw:
        return (raw.execute("SELECT * FROM memories ORDER BY memory_id").fetchall()
                + raw.execute("SELECT * FROM revisions ORDER BY revision_id").fetchall())


def integrity(database: Path) -> str:
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro&immutable=1", uri=True)) as raw:
        return raw.execute("PRAGMA integrity_check").fetchone()[0]


class StartKillTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-start-kill-")
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name) / "data"
        self.database = self.data / "memories.sqlite3"
        store = SQLiteMemoryStore(self.database)
        try:
            for title, content in (("Tea", "The user drinks green tea in the morning."),
                                   ("Units", "The user prefers metric units."),
                                   ("Editor", "The user edits in helix.")):
                store.add(GENERAL, title=title, content=content, source=SourceProvenance("user-entered", "t"))
        finally:
            store.close()
        control = ControlStore(control_database_for(self.database))
        try:
            self.grant, self.token = control.create_grant("codex")
            control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)
        finally:
            control.close()
        self.before = rows(self.database)

    def start(self) -> subprocess.Popen:
        env = dict(os.environ, PYTHONPATH=PYTHONPATH)
        env[TOKEN_ENVIRONMENT_VARIABLE] = self.token
        process = subprocess.Popen(
            [PYTHON, "-m", "bio_ce", "mcp-stdio", "--db", str(self.database), "--connection",
             self.grant.connection_id], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=env, creationflags=_FLAGS)
        self.addCleanup(self.stop, process)
        return process

    @staticmethod
    def stop(process: subprocess.Popen) -> None:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=15)
        for stream in (process.stdin, process.stdout):
            try:
                stream.close()
            except OSError:
                pass

    @staticmethod
    def send(process: subprocess.Popen, message: dict, *, answer: bool = True) -> dict | None:
        process.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
        process.stdin.flush()
        if not answer:
            return None
        line = process.stdout.readline()
        return json.loads(line) if line else None

    def kill_at(self, point: str, rng: random.Random) -> None:
        process = self.start()
        if point == "during start-up":
            time.sleep(rng.uniform(0.05, 1.2))
        if point in ("after initialize", "after tools/list"):
            self.assertIn("result", self.send(process, INITIALIZE))
        if point == "after tools/list":
            self.send(process, INITIALIZED, answer=False)
            self.assertIn("result", self.send(process, TOOLS))
        process.kill()  # TerminateProcess on Windows: nothing of the server's own clean-up runs
        process.wait(timeout=15)
        self.assertNotEqual(process.returncode, 0, point)

    def test_repeated_kills_right_after_start_leave_nothing_behind(self):
        rng = random.Random(25)
        points = ["at once", "during start-up", "after initialize", "after tools/list"] * 3
        for point in points:
            with self.subTest(point=point):
                self.kill_at(point, rng)
        # The host's next conversation: one normal session that ends when the host closes stdin.
        process = self.start()
        self.assertIn("result", self.send(process, INITIALIZE))
        self.send(process, INITIALIZED, answer=False)
        found = self.send(process, SEARCH)
        self.assertIn("result", found)
        self.assertIn("green tea", json.dumps(found))
        process.stdin.close()
        process.wait(timeout=30)
        self.assertEqual(process.returncode, 0)

        records = sorted(path.name for path in records_folder(self.data).glob("*.json"))
        self.assertEqual(records, [], "server records left behind")
        left = sorted(path.name for path in self.data.iterdir() if path.name.endswith(("-wal", "-shm")))
        self.assertEqual(left, [], "-wal or -shm left behind")
        for database in (self.database, control_database_for(self.database)):
            self.assertEqual(integrity(database), "ok", database.name)
        self.assertEqual(rows(self.database), self.before, "the memories changed")


if __name__ == "__main__":
    unittest.main()
