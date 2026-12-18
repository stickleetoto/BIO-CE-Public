# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v1.2 (owner 2026-12-18): noting the MCP client never waits for the control file's write lock. Synthetic data only.

Before, a server's first call waited busy_timeout in ``note_client`` when another connection held control.sqlite3
write-locked, and then the call's own write waited again. While the control file is write-locked by another
connection:

(a) ``note_client`` comes back at once (well under a second) and writes nothing;
(b) after the lock is released, the next call notes the client;
(c) a read call (bio_memory_search) is not held up by the note (well under two seconds).

Time limits: in the ``timing`` bundle (tests/bundles.py), run one at a time.
"""

from __future__ import annotations

import asyncio
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest

from mcp import Client
from mcp.types import Implementation

from bio_ce.control_store import (
    BUSY_TIMEOUT_MS,
    MODE_AUTO_MEMORY,
    ControlStore,
    ControlStoreBusy,
    control_database_for,
)
from bio_ce.mcp_server import create_mcp_server
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

NOT_THE_TOOL = "grok-cli"  # a client whose name does not fit a codex connection: note_client wants to write


@contextmanager
def write_locked(path: Path):
    """Another connection holds ``path`` write-locked (BEGIN IMMEDIATE) until the block ends."""
    with closing(sqlite3.connect(str(path), timeout=30, isolation_level=None)) as holder:
        holder.execute("BEGIN IMMEDIATE")
        try:
            yield
        finally:
            holder.execute("ROLLBACK")


class NoteClientDoesNotWaitTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-v12-note-busy-")
        self.addCleanup(temp.cleanup)
        self.database = Path(temp.name) / "data" / "memories.sqlite3"
        store = SQLiteMemoryStore(self.database)  # the data folder and the schema
        store.close()
        self.control_path = control_database_for(self.database)
        self.control = ControlStore(self.control_path)
        self.addCleanup(self.control.close)
        grant, self.token = self.control.create_grant("codex", mode=MODE_AUTO_MEMORY)
        self.cid = grant.connection_id

    def noted(self) -> bool:
        return "mismatch_client" in self.control.connection_notes(self.cid)

    def test_a_note_client_on_a_write_locked_file_comes_back_at_once_and_writes_nothing(self):
        with write_locked(self.control_path):
            start = time.perf_counter()
            with self.assertRaises(ControlStoreBusy):
                self.control.note_client(self.cid, {"name": NOT_THE_TOOL}, host="codex")
            took = time.perf_counter() - start
        self.assertLess(took, 1.0, "note_client waited for the lock")
        self.assertFalse(self.noted())
        busy_timeout = self.control._connection.execute("PRAGMA busy_timeout").fetchone()[0]
        self.assertEqual(busy_timeout, BUSY_TIMEOUT_MS, "busy_timeout is put back after the note")
        self.assertEqual(self.control.note_client(self.cid, {"name": NOT_THE_TOOL}, host="codex"), "mismatch")

    def test_b_c_a_read_call_is_not_held_up_and_the_next_call_notes_the_client(self):
        server, close = create_mcp_server(self.database, connection_id=self.cid, token=self.token)
        self.addCleanup(close)

        async def run():
            async with Client(server, client_info=Implementation(name=NOT_THE_TOOL, version="1"),
                              raise_exceptions=True) as session:
                with write_locked(self.control_path):
                    start = time.perf_counter()
                    first = await session.call_tool("bio_memory_search", {"query": "oolong"})
                    took = time.perf_counter() - start
                    noted_while_locked = self.noted()
                await session.call_tool("bio_memory_search", {"query": "oolong"})
                return first, took, noted_while_locked

        first, took, noted_while_locked = asyncio.run(run())
        self.assertFalse(first.is_error, first.content)
        self.assertEqual(json.loads(first.content[0].text)["results"], [])
        self.assertLess(took, 2.0, "the read call waited for the note")  # (c)
        self.assertFalse(noted_while_locked, "nothing is written while the file is locked")  # (a)
        self.assertTrue(self.noted(), "the call after the lock went notes the client")  # (b)


if __name__ == "__main__":
    unittest.main()
