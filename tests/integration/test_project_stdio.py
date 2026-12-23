# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Two real stdio sessions and a separate named-pipe app process on a synthetic pair.

The image verifier and owner input are simulated. No installed account, network client,
host configuration, real desktop, or registry is used.
"""

import asyncio
from contextlib import asynccontextmanager
import json
import multiprocessing
import os
import secrets
import subprocess
import sys
import tempfile

import pytest
from mcp import Client, StdioServerParameters, stdio_client

from bio_ce import host_hooks, project_entry
from bio_ce.control_store import ControlStore, MODE_AUTO_MEMORY, MODE_READ_ONLY, control_database_for
from bio_ce.mcp_server import TOKEN_ENVIRONMENT_VARIABLE
from bio_ce.project_state import ProjectState, Item, Task
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from .test_handoff_runtime import gui


pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows named pipes")


# Only the installation identity and pipe namespace are supplied by the fixture.
# Use normal CLI parsing, stdio, authorization, process pins, approval and ledgers.
_LAUNCH = """
import os, sys
from types import SimpleNamespace
from bio_ce import cli, handoff_pipe, project_entry
from bio_ce.handoff_peer import local_identity
from tests.integration.test_handoff_runtime import trusted
project_entry._installed_client = lambda: (trusted, local_identity("mcp", trusted))
handoff_pipe._pipe_name = lambda sid: os.environ["TEST_CHANNEL"]
if sys.argv[1] == "hook":
    project_entry.sys = SimpleNamespace(frozen=True)
    sys.argv.extend(["--token", os.environ["BIO_CE_CONNECTION_TOKEN"]])
raise SystemExit(cli.main())
"""


def _env(secret, channel):
    allowed = ("TEMP", "TMP", "LOCALAPPDATA", "USERPROFILE", "HOME", "CODEX_HOME", "CLAUDE_CONFIG_DIR",
               "PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT")
    return {**{key: os.environ[key] for key in allowed if key in os.environ},
            TOKEN_ENVIRONMENT_VARIABLE: secret, "TEST_CHANNEL": channel,
            "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}


@asynccontextmanager
async def _client(database, grant, secret, channel):
    params = StdioServerParameters(command=sys.executable, env=_env(secret, channel),
                                   args=["-c", _LAUNCH, "mcp-stdio", "--db", str(database),
                                         "--connection", grant.connection_id])
    with tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as errors:
        async with Client(stdio_client(params, errlog=errors)) as client:
            yield client


async def _call(client, tool, **arguments):
    message = await client.call_tool(tool, arguments)
    assert not message.is_error
    return message.structured_content


def test_two_stdio_hosts_receive_only_the_edited_approval_and_the_hook_rechecks_access(tmp_path):
    folder = tmp_path / "atlas"
    folder.mkdir()
    db = tmp_path / "memories.sqlite3"
    with SQLiteMemoryStore(db), ControlStore(control_database_for(db)) as control:
        space = control.create_space("Atlas")
        control.link_folder(space.space_id, folder)
        first, token = control.create_grant("codex", mode=MODE_AUTO_MEMORY)
        second, other = control.create_grant("claude", mode=MODE_READ_ONLY)
    backup = tmp_path / "before.sqlite3"
    assert project_entry.enable_projects(db, backup, confirm=lambda message: "backup" in message)
    assert backup.is_file()
    channel = "\\\\.\\pipe\\BIO-CE-e2e-" + secrets.token_hex(16)
    ctx = multiprocessing.get_context("spawn")
    ready, presented, proceed, stop, saved = (ctx.Event() for _ in range(5))
    child = ctx.Process(target=gui, args=(str(db), channel, ready, presented, proceed, stop, saved, "approve"))
    item = Item("step", "failed", "observation", "codex", "2026-12-10T08:00:00Z", "Original synthetic marker")
    state = ProjectState(space.space_id, (Task("one", "Audit", "blocked"),), (item,))

    async def exchange():
        async with _client(db, first, token, channel) as writer:
            spaces = await _call(writer, "bio_space_list")
            assert any(row.get("space_id") == space.space_id for row in spaces["spaces"])
            proposal = await _call(writer, "bio_memory_propose_state", space="Atlas",
                                   payload=state.encode().decode("utf-8"))
            assert proposal == {"status": "pending"} and await asyncio.to_thread(presented.wait, 5)
            pending = await _call(writer, "bio_memory_project_state", space="Atlas")
            assert pending == {"status": "unavailable"}
            proceed.set()
            assert await asyncio.to_thread(saved.wait, 12)
        async with _client(db, second, other, channel) as reader:
            result = await _call(reader, "bio_memory_project_state", space="Atlas")
            assert result["status"] == "ready"
            current = result["state"]
            assert current["payload"]["items"][0]["body"] == "User edited this reason."
            assert "Original synthetic marker" not in str(result)
            start = await _call(reader, "bio_memory_start", space="Atlas")
            assert start["project_state"]["revision"] == current["revision"]
            assert (await _call(reader, "bio_memory_list", space="Atlas"))["total"] == 0
            denied = await _call(reader, "bio_memory_propose_state", space="Atlas",
                                 base_revision=current["revision"], payload=state.encode().decode("utf-8"))
            assert denied == {"status": "unavailable"}
            return current["revision"]

    child.start()
    try:
        assert ready.wait(10)
        revision = asyncio.run(asyncio.wait_for(exchange(), timeout=55))
    finally:
        proceed.set()
        stop.set()
        child.join(6)
        if child.is_alive():
            child.terminate()
            child.join(5)
        code = child.exitcode
        child.close()
    assert code == 0

    def hook():
        result = subprocess.run(
            [sys.executable, "-c", _LAUNCH, "hook", host_hooks.SESSION_START, "--host", "claude",
             "--db", str(db), "--connection", second.connection_id],
            capture_output=True, env=_env(other, channel), timeout=20, text=True, encoding="utf-8",
            input=json.dumps({"cwd": str(folder), "session_id": "synthetic", "hook_event_name": "SessionStart"}),
        )
        assert result.returncode == 0
        return result.stdout

    received = json.loads(hook())["hookSpecificOutput"]["additionalContext"]
    assert revision in received and "User edited this reason." in received
    assert "Original synthetic marker" not in received
    with ControlStore(control_database_for(db)) as control:
        control.revoke(second.connection_id)
    revoked = hook()
    assert revision not in revoked and "User edited this reason." not in revoked
    with SQLiteMemoryStore(db, read_only=True) as store:
        assert store._connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert store._connection.execute("SELECT COUNT(*) FROM state_revision").fetchone()[0] == 1
