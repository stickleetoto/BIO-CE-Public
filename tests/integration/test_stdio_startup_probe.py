# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Exercise installed stdio selection and real tools, replacing only external process boundaries."""

import asyncio
import sqlite3
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from bio_ce import mcp_server, project_entry
from bio_ce.control_store import ControlStore, MODE_AUTO_MEMORY, control_database_for
from bio_ce.storage import project_schema
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from tests.integration.test_managed_recall import LIST, READ, SEARCH, USER, call


PRIVATE = "Orchid archived heading"
BODY = "The orchid notebook uses magenta page markers."
POST = dict(space="General", title="Ceramics", content="I use orange notebooks for my pottery classes.",
            category="preference", confidence="high", evidence="user_stated")
LOCK = "synthetic startup lock detail"


@pytest.fixture
def installed(tmp_path, monkeypatch):
    path = tmp_path / "memories.sqlite3"
    with SQLiteMemoryStore(path) as store, ControlStore(control_database_for(path)) as control:
        grant, token = control.create_grant("codex", mode=MODE_AUTO_MEMORY)
        scope = control.space("general").curated
        row = store.add(scope, title=PRIVATE, content=BODY, source=USER)
        monkeypatch.setattr(project_entry.sys, "frozen", True, raising=False)
        monkeypatch.setattr(project_entry, "_installed_client", lambda: None)
        monkeypatch.setattr(mcp_server, "_utf8_stderr", lambda: None)
        monkeypatch.setenv(mcp_server.TOKEN_ENVIRONMENT_VARIABLE, token)
        for name in ("ServerLifetime", "ServerRegistration", "running_servers"):
            monkeypatch.setattr(mcp_server, name, MagicMock())

        def migrate():
            project_schema.ensure_schema(store, initialize=True)
            with control.held_write():
                control.install_flag_cutover()

        yield SimpleNamespace(**locals())


def _serve(p, monkeypatch, exercise, *, handoff=None):
    probe = project_entry.filtering_required
    opens, runs = [], []

    def startup(database):
        # host_projects also opens this file. Fail only the first mode probe, not eligibility.
        if opens:
            return probe(database)

        def locked(path, *, read_only):
            opens.append((path, read_only))
            raise sqlite3.OperationalError(LOCK)

        with monkeypatch.context() as patch:
            patch.setattr(project_entry, "SQLiteMemoryStore", locked)
            return probe(database)

    def run(server, transport):
        runs.append(transport)
        exercise(server)

    monkeypatch.setattr(project_entry, "filtering_required", startup)
    monkeypatch.setattr(mcp_server._StrictArgumentsServer, "run", run)
    assert mcp_server.run_mcp_stdio(p.path, connection_id=p.grant.connection_id, handoff=handoff) == 0
    assert runs == ["stdio"]
    assert opens == ([(p.path, True)] if handoff is None else [])


def _closed(p, server, tool, **options):
    with pytest.raises(ToolError, match="(?i)(unavailable|changed|reconnect|storage)") as rejected:
        asyncio.run(server.call_tool(tool, options))
    assert all(secret not in str(rejected.value) for secret in
               (LOCK, str(p.path), PRIVATE, BODY, p.row.memory_id, p.row.revision_id, POST["content"]))


def test_installed_probe_distinguishes_clean_and_migrated_without_installing_anything(installed):
    p = installed
    assert project_entry.filtering_required(p.path) is False
    assert not project_schema._installed(p.store._connection)
    p.migrate()
    assert project_entry.filtering_required(p.path) is True
    with p.store.together():
        p.store._connection.execute("DROP TRIGGER replacement_changed")
    assert project_entry.filtering_required(p.path) is not False
    with pytest.raises(project_schema.ProjectSchemaError):
        project_schema.ensure_schema(p.store)


def test_one_failed_startup_open_recovers_all_legacy_reads_in_the_same_server(installed, monkeypatch):
    p = installed

    def exercise(server):
        assert call(server, LIST, space="General")["items"][0]["memory_id"] == p.row.memory_id
        assert call(server, SEARCH, query="orchid")["results"][0]["memory_id"] == p.row.memory_id
        assert call(server, READ, memory_id=p.row.memory_id)["content"] == BODY
        assert call(server, "bio_memory_start")["always"][0]["memory_id"] == p.row.memory_id
        assert next(s for s in call(server, "bio_space_list")["spaces"] if s["name"] == "General")["count"] == 1
        assert not project_schema._installed(p.store._connection)
        assert call(server, "bio_memory_create", **POST)["status"] == "created"
        assert p.store.count_current(p.scope) == 2
        assert not project_schema._installed(p.store._connection)

    _serve(p, monkeypatch, exercise)


@pytest.mark.parametrize("name,options", [
    (LIST, {"space": "General"}),
    ("bio_memory_create", POST),
    ("bio_space_create", {"name": "No bypass", "description": "A synthetic writing project."}),
])
def test_recovered_legacy_server_rejects_later_migration_even_for_writes(installed, monkeypatch, name, options):
    p = installed

    def exercise(server):
        assert call(server, LIST, space="General")["total"] == 1
        p.migrate()
        _closed(p, server, name, **options)
        assert p.store.count_current(p.scope) == 1
        assert all(space.display_name != "No bypass" for space in p.control.spaces())

    _serve(p, monkeypatch, exercise)


@pytest.mark.parametrize("name,options", [
    (LIST, {"space": "General"}),
    ("bio_memory_create", POST),
    ("bio_space_create", {"name": "No bypass", "description": "A synthetic writing project."}),
])
def test_startup_lock_cannot_hide_partial_migration_or_enable_writes(installed, monkeypatch, name, options):
    p = installed
    p.migrate()
    with p.store.together():
        p.store._connection.execute("DROP TRIGGER replacement_changed")

    def exercise(server):
        _closed(p, server, name, **options)
        assert p.store.count_current(p.scope) == 1
        assert all(space.display_name != "No bypass" for space in p.control.spaces())
        with pytest.raises(project_schema.ProjectSchemaError):
            project_schema.ensure_schema(p.store)

    _serve(p, monkeypatch, exercise)


def test_explicit_handoff_never_downgrades_to_an_unmigrated_store(installed, monkeypatch):
    p = installed

    def exercise(server):
        _closed(p, server, LIST, space="General")
        _closed(p, server, "bio_memory_create", **POST)
        assert p.store.count_current(p.scope) == 1 and not project_schema._installed(p.store._connection)

    _serve(p, monkeypatch, exercise, handoff=MagicMock())


def test_active_server_rechecks_store_before_space_creation(installed, monkeypatch):
    p = installed
    p.migrate()

    def exercise(server):
        assert call(server, LIST, space="General")["total"] == 1
        with p.store.together():
            p.store._connection.execute("DROP TRIGGER replacement_changed")
        _closed(p, server, "bio_space_create", name="No bypass", description="A synthetic writing project.")
        assert all(space.display_name != "No bypass" for space in p.control.spaces())

    _serve(p, monkeypatch, exercise)
