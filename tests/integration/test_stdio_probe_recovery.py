# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""An unresolved installed server may recover later, but never by skipping the selected layout."""

from pathlib import Path
import sqlite3
from types import SimpleNamespace

from bio_ce import project_entry
from bio_ce.control_store import MODE_AUTO_MEMORY
from tests.integration.test_managed_recall import LIST, SEARCH, call, desk  # noqa: F401
from tests.integration.test_stdio_startup_probe import LOCK, POST, _closed, _serve, installed  # noqa: F401


def test_busy_first_request_changes_nothing_then_same_server_recovers(installed, monkeypatch):
    p = installed
    blocked = []

    def locked(_db):
        blocked.append(True)
        raise sqlite3.OperationalError(LOCK)

    def exercise(server):
        with monkeypatch.context() as patch:
            patch.setattr(project_entry, "_installed", locked)
            _closed(p, server, "bio_space_create", name="No bypass", description="A synthetic writing project.")
            _closed(p, server, "bio_memory_create", **POST)
            _closed(p, server, LIST, space="General")
        assert blocked and all(s.display_name != "No bypass" for s in p.control.spaces())
        assert p.store.count_current(p.scope) == 1
        assert call(server, LIST, space="General")["items"][0]["memory_id"] == p.row.memory_id

    _serve(p, monkeypatch, exercise)


def test_recovered_migrated_store_still_filters_without_an_approval_client(desk, monkeypatch):
    from unittest.mock import MagicMock
    from bio_ce import mcp_server

    grant, token = desk.control.create_grant("claude", mode=MODE_AUTO_MEMORY)
    p = SimpleNamespace(path=Path(desk.store.path), grant=grant)
    monkeypatch.setattr(project_entry.sys, "frozen", True, raising=False)
    monkeypatch.setattr(project_entry, "_installed_client", lambda: None)
    monkeypatch.setattr(mcp_server, "_utf8_stderr", lambda: None)
    monkeypatch.setenv(mcp_server.TOKEN_ENVIRONMENT_VARIABLE, token)
    for name in ("ServerLifetime", "ServerRegistration", "running_servers"):
        monkeypatch.setattr(mcp_server, name, MagicMock())

    def exercise(server):
        answer = call(server, SEARCH, space="Woodland", query="quartz")
        assert [hit["memory_id"] for hit in answer["results"]] == [desk.c.memory_id]
        assert all(key not in str(answer) for key in (desk.a.memory_id, desk.b.memory_id))
        assert call(server, LIST, space="Woodland")["total"] == 2

    _serve(p, monkeypatch, exercise)
