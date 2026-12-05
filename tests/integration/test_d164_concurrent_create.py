# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""D-164 (owner 2026-12-05): the same new text saved by several AI apps at the same moment is stored once.

Found in the remote-MCP spike: three clients creating the same text at once stored it more than once in 70 of 200
rounds; the check for the same text ran before the write transaction. Here three real stdio MCP servers (three
connections, three processes, as three AI apps would run them) create the same text at once, round after round, on a
synthetic data folder. Every round must end with exactly one memory with that text; the other calls answer
``already_exists`` with its id. The fix (owner: no table, column or index change) does the check and the insert in one
write transaction.

``run_rounds`` is also used by hand to measure 1.0.0 (its source on PYTHONPATH for the servers).
"""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
import os
from pathlib import Path
import sys
import tempfile
import unittest

from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

GENERAL = MemoryScope("bio-ce-personal", "default")
ROUNDS = 25  # under the hourly limit of 30 writes per connection, even if one server wins every round
SERVERS = 3


def make_data(database: Path, servers: int = SERVERS) -> list[tuple[str, str]]:
    """A synthetic data folder and one Auto memory connection per server."""
    SQLiteMemoryStore(database).close()
    grants = []
    with ControlStore(control_database_for(database)) as control:
        for _ in range(servers):
            grant, token = control.create_grant("codex")
            control.set_mode(grant.connection_id, MODE_AUTO_MEMORY)
            grants.append((grant.connection_id, token))
    return grants


async def run_rounds(database: Path, grants: list[tuple[str, str]], rounds: int, *, env: dict[str, str] | None = None,
                     python: str | None = None) -> list[dict]:
    """Each round, every server creates the same new text at once. Returns, per round, the statuses and how many
    current memories have that title."""
    import json

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    base = dict(env if env is not None else os.environ)
    results = []
    async with AsyncExitStack() as stack:
        sessions = []
        for connection_id, token in grants:
            parameters = StdioServerParameters(
                command=python or sys.executable,
                args=["-m", "bio_ce", "mcp-stdio", "--db", str(database), "--connection", connection_id],
                env={**base, "BIO_CE_CONNECTION_TOKEN": token})
            read, write = await stack.enter_async_context(stdio_client(parameters))
            session = await stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
            sessions.append(session)
        for number in range(rounds):
            title = f"Tea ritual {number}"
            arguments = {"title": title, "content": f"The user drinks tea number {number} at four.",
                         "category": "preference", "confidence": "high", "evidence": "user_stated",
                         "reason": "said", "space": "General"}
            answers = await asyncio.gather(*(session.call_tool("bio_memory_create", arguments)
                                             for session in sessions))
            statuses = []
            for answer in answers:
                data = answer.structured_content or json.loads(answer.content[0].text)
                statuses.append(data.get("status") or data.get("code") or "error")
            results.append({"title": title, "statuses": statuses})
    store = SQLiteMemoryStore(database, read_only=True)
    try:
        current = store.list_current(GENERAL, limit=500)
    finally:
        store.close()
    for row in results:
        row["stored"] = sum(1 for revision in current if revision.title == row["title"])
    return results


class ConcurrentCreateTests(unittest.TestCase):
    def test_the_same_text_from_three_servers_at_once_is_stored_once(self):
        with tempfile.TemporaryDirectory(prefix="bio-ce-d164-") as folder:
            database = Path(folder) / "BIO-CE" / "data" / "memories.sqlite3"
            grants = make_data(database)
            rounds = asyncio.run(run_rounds(database, grants, ROUNDS))
        doubled = [row for row in rounds if row["stored"] != 1]
        self.assertEqual(doubled, [], f"{len(doubled)} of {ROUNDS} rounds stored the text more than once")
        for row in rounds:
            self.assertEqual(sorted(row["statuses"]), ["already_exists"] * (SERVERS - 1) + ["created"], row)


if __name__ == "__main__":
    unittest.main()
