# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Synthetic installed process entry tests. Never install, access a user profile or open the desktop."""

from contextlib import contextmanager
import io
import json
import sys
from unittest.mock import Mock

from bio_ce import cli, host_hooks, mcp_server
from bio_ce.control_store import ControlStore, MODE_AUTO_MEMORY, control_database_for
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


def test_installed_stdio_owns_client_until_close_and_keeps_legacy_candidates(tmp_path, monkeypatch):
    from bio_ce import project_entry

    db = tmp_path / "memories.sqlite3"
    with SQLiteMemoryStore(db), ControlStore(control_database_for(db)) as control:
        grant, token = control.create_grant("codex", mode=MODE_AUTO_MEMORY)
    cid = grant.connection_id
    monkeypatch.setenv(mcp_server.TOKEN_ENVIRONMENT_VARIABLE, token)
    monkeypatch.setattr(mcp_server, "_utf8_stderr", lambda: None)
    events = []
    client = Mock()

    @contextmanager
    def installed(path, connection, credential):
        assert (path, connection, credential) == (db, cid, token)
        events.append("open")
        yield client
        events.append("done")

    def create(*args, **kwargs):
        assert kwargs["handoff"] is client and kwargs["replacements"] is True
        assert kwargs["candidate_route"] == "legacy"
        return Mock(run=lambda name: events.append(name)), lambda: events.append("close")

    monkeypatch.setattr(project_entry, "host_projects", installed)
    monkeypatch.setattr(mcp_server, "create_mcp_server", create)
    monkeypatch.setattr(mcp_server, "ServerLifetime", Mock())
    monkeypatch.setattr(mcp_server, "ServerRegistration", Mock())
    monkeypatch.setattr(mcp_server, "running_servers", Mock())
    assert mcp_server.run_mcp_stdio(db, connection_id=cid) == 0
    assert events == ["open", "stdio", "close", "done"]


def test_session_hook_uses_read_only_adapter_and_never_opens_review(tmp_path, monkeypatch):
    from bio_ce import project_entry

    path = tmp_path / "memories.sqlite3"
    with SQLiteMemoryStore(path), ControlStore(control_database_for(path)) as control:
        grant, token = control.create_grant("codex")
    reader = Mock(spec=["read"])
    captured = []

    def hook(request, stdin, stdout, **kwargs):
        captured.append((request, kwargs.get("handoff")))
        return 0

    monkeypatch.setattr(host_hooks, "foreign_tool", lambda env: None)
    monkeypatch.setattr(host_hooks, "run_hook", hook)
    monkeypatch.setattr(project_entry, "hook_reader", lambda request: reader)
    monkeypatch.setattr(project_entry, "host_projects", Mock(side_effect=AssertionError("no review in a hook")))
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps({}).encode())))
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(io.BytesIO()))
    assert cli.hook_main(["hook", host_hooks.SESSION_START, "--host", "codex", "--db", str(path),
                          "--connection", grant.connection_id, "--token", token]) == 0
    assert len(captured) == 1 and captured[0][1] is reader
    assert captured[0][0].connection_id == grant.connection_id
