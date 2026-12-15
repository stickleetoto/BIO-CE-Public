# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""D-170 (owner 2026-12-15, proposal approved): the daily upkeep also runs when only MCP servers are used.

Before this, only the app's daily pass (webview ``Maintenance``) expired the text of conversation-capture candidates
an earlier version left (14 days, M8) and retried a waiting "Forget completely" clean-up. A person who upgraded and
then used BIO CE only through an AI tool kept that text past its 14 days. Now a managed MCP server runs the same
upkeep in the background when it starts (and once a day while it runs), and retries a waiting clean-up when it
releases its files while idle. The day's work is done once a day across every server (a claim in app_settings).
A read-only v0.2 server (no connection) and a paused connection's server change nothing. Synthetic data only.
"""

from __future__ import annotations

import asyncio
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from mcp import Client, StdioServerParameters, stdio_client

from bio_ce.control_store import (
    CURATION_CLEANUP_PENDING,
    MODE_AUTO_MEMORY,
    MODE_PAUSED,
    ControlStore,
    control_database_for,
)
from bio_ce.desktop import DesktopMemoryService
from bio_ce.server_lifetime import RELEASE_ENVIRONMENT_VARIABLE
from tests import legacy_v04

PYTHON = getattr(sys, "_base_executable", sys.executable)
PYTHONPATH = os.pathsep.join(entry for entry in sys.path if entry)
SAID = "kmD170said01"


def _wait_until(predicate, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.25)
    return predicate()


class UpkeepWithoutTheAppTests(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory(prefix="bio-ce-d170-")
        self.addCleanup(scratch.cleanup)
        self.database = Path(scratch.name) / "data" / "memories.sqlite3"
        service = DesktopMemoryService(self.database)
        self.forgotten = service.add(title="Editor", content=f"The user edits in helix. {SAID}", source_ref="test")
        self.stays = service.add(title="Shell", content="The user uses PowerShell.", source_ref="test")
        service.close()
        with ControlStore(control_database_for(self.database)) as control:
            legacy_v04.add_capture_candidate(
                control, flags=[], created_at="2026-01-01T00:00:00Z", expires_at="2026-01-15T00:00:00Z",
                host="claude", rule_id="R1", category="preference", title="Old walk",
                content="The user walks at night. kmD170old01", quote="I walk at night", signature="sig-d170",
                status="pending")
            control.open_discard([self.forgotten.memory_id])  # "Forget completely" waiting for its clean-up
            self.grant, self.token = control.create_grant("codex")
            control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)

    def _candidate_status(self) -> str:
        with closing(sqlite3.connect(f"file:{control_database_for(self.database).as_posix()}?mode=ro",
                                     uri=True)) as raw:
            return str(raw.execute("SELECT status FROM capture_candidates WHERE signature = 'sig-d170'").fetchone()[0])

    def _cleanup_waiting(self) -> bool:
        with ControlStore(control_database_for(self.database), read_only=True) as control:
            return bool(control.curation_items(statuses=(CURATION_CLEANUP_PENDING,)))

    def _settings(self) -> dict[str, str]:
        with closing(sqlite3.connect(f"file:{control_database_for(self.database).as_posix()}?mode=ro",
                                     uri=True)) as raw:
            return dict(raw.execute("SELECT key, value FROM app_settings").fetchall())

    def _serve(self, *, connection: bool = True, wait: float = 0.0, release: str = "2") -> None:
        env = dict(os.environ, PYTHONPATH=PYTHONPATH, **{RELEASE_ENVIRONMENT_VARIABLE: release})
        args = ["-m", "bio_ce", "mcp-stdio", "--db", str(self.database)]
        if connection:
            env["BIO_CE_CONNECTION_TOKEN"] = self.token
            args += ["--connection", self.grant.connection_id]
        else:
            args += ["--project", "bio-ce-personal", "--namespace", "default"]
        parameters = StdioServerParameters(command=PYTHON, args=args, env=env)
        stderr = tempfile.TemporaryFile(mode="w+t", encoding="utf-8")
        self.addCleanup(stderr.close)

        async def exercise() -> None:
            async with Client(stdio_client(parameters, errlog=stderr)) as client:
                found = await client.call_tool("bio_memory_search", {"query": "PowerShell", "limit": 3})
                self.assertFalse(found.is_error)
                await asyncio.sleep(wait)

        asyncio.run(asyncio.wait_for(exercise(), timeout=90))

    def test_an_mcp_server_alone_expires_old_candidate_text(self) -> None:
        self.assertEqual(self._candidate_status(), "pending")
        self._serve(wait=6)
        self.assertEqual(self._candidate_status(), "expired")
        with closing(sqlite3.connect(f"file:{control_database_for(self.database).as_posix()}?mode=ro",
                                     uri=True)) as raw:
            row = raw.execute("SELECT title, content, quote FROM capture_candidates "
                              "WHERE signature = 'sig-d170'").fetchone()
        self.assertEqual(tuple(row), ("", "", ""))

    def test_an_idle_mcp_server_finishes_a_waiting_forget(self) -> None:
        self.assertTrue(self._cleanup_waiting())
        self._serve(wait=8)  # longer than the release time (2 s): the server closes its own files, then retries
        self.assertFalse(self._cleanup_waiting(), "the waiting clean-up was not finished without the app")
        service = DesktopMemoryService(self.database)
        try:
            remaining = [row[0] for row in service._store.inventory()]
        finally:
            service.close()
        self.assertEqual(remaining, [self.stays.memory_id])

    def test_a_read_only_v02_server_and_a_paused_one_change_nothing(self) -> None:
        before = self._settings()
        self._serve(connection=False, wait=6)
        with ControlStore(control_database_for(self.database)) as control:
            control.set_mode(self.grant.connection_id, MODE_PAUSED)
        before = self._settings()
        env = dict(os.environ, PYTHONPATH=PYTHONPATH, BIO_CE_CONNECTION_TOKEN=self.token,
                   **{RELEASE_ENVIRONMENT_VARIABLE: "2"})
        process_args = [PYTHON, "-m", "bio_ce", "mcp-stdio", "--db", str(self.database),
                        "--connection", self.grant.connection_id]
        import subprocess

        process = subprocess.Popen(process_args, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, env=env,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        time.sleep(6)
        process.stdin.close()
        process.wait(timeout=30)
        self.assertEqual(self._candidate_status(), "pending")
        self.assertTrue(self._cleanup_waiting())
        after = self._settings()
        self.assertEqual({k: v for k, v in after.items() if k.startswith("upkeep.")},
                         {k: v for k, v in before.items() if k.startswith("upkeep.")})
        self.assertNotIn("upkeep.last_daily", after)


class UpkeepUnitTests(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory(prefix="bio-ce-d170u-")
        self.addCleanup(scratch.cleanup)
        self.database = Path(scratch.name) / "data" / "memories.sqlite3"
        DesktopMemoryService(self.database).close()

    def test_the_day_is_claimed_once(self) -> None:
        with ControlStore(control_database_for(self.database)) as control:
            self.assertTrue(control.claim_daily_upkeep("2026-12-15"))
            self.assertFalse(control.claim_daily_upkeep("2026-12-15"))
            self.assertTrue(control.claim_daily_upkeep("2026-12-16"))

    def test_two_servers_and_the_app_do_the_days_work_once(self) -> None:
        from bio_ce import upkeep

        with mock.patch("bio_ce.migration.expire_candidates", return_value=0) as expire:
            first = upkeep.run(self.database, daily=True, today="2026-12-15")
            second = upkeep.run(self.database, daily=True, today="2026-12-15")
        self.assertTrue(first["daily"])
        self.assertFalse(second["daily"])
        self.assertEqual(expire.call_count, 1)

    def test_a_failing_step_never_raises(self) -> None:
        from bio_ce import upkeep

        with mock.patch("bio_ce.migration.expire_candidates", side_effect=RuntimeError("boom")):
            result = upkeep.run(self.database, daily=True, today="2026-12-17")
        self.assertIn("expire", result["failed"])

    def test_the_background_start_does_not_wait_for_the_upkeep(self) -> None:
        from bio_ce import upkeep

        entered, release = threading.Event(), threading.Event()

        def slow(*_args, **_kwargs) -> dict:
            entered.set()
            release.wait(10)
            return {}

        with mock.patch.object(upkeep, "run", side_effect=slow):
            thread = upkeep.start_background(self.database)
            self.assertTrue(entered.wait(5))
            self.assertTrue(thread.is_alive())  # start_background returned while the upkeep still runs
            self.assertTrue(thread.daemon)
            release.set()
            thread.join(10)


if __name__ == "__main__":
    unittest.main()
