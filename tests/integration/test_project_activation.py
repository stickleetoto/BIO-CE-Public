# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Synthetic boundaries at activation, not a change to a user's installation."""

from types import SimpleNamespace

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from bio_ce import project_entry
from bio_ce.control_store import ControlStore
from bio_ce.storage.project_schema import ProjectSchemaError, ensure_schema
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from .test_current_recall_hooks import setup
from .test_managed_recall import call, desk


def test_current_mode_requires_a_ready_installed_app_and_an_intact_schema(tmp_path, monkeypatch):
    path = tmp_path / "memories.sqlite3"
    with SQLiteMemoryStore(path) as store, ControlStore(tmp_path / "control.sqlite3") as control:
        context = SimpleNamespace(state="ready", service=SimpleNamespace(_store=store), control=control)
        monkeypatch.setattr(project_entry.sys, "frozen", True, raising=False)
        assert project_entry.current_mode(context) is False
        ensure_schema(store, initialize=True)
        with control.held_write():
            control.install_flag_cutover()
        assert project_entry.current_mode(context) is True
        context.state = "privacy"
        assert project_entry.current_mode(context) is False
        context.state = "ready"
        monkeypatch.setattr(project_entry.sys, "frozen", False)
        assert project_entry.current_mode(context) is False
        monkeypatch.setattr(project_entry.sys, "frozen", True)
        with store.together():
            store._connection.execute("DROP TRIGGER replacement_changed")
        with pytest.raises(ProjectSchemaError):
            project_entry.current_mode(context)


def test_marker_cannot_hide_an_interleaved_revoke_even_if_the_grant_returns(desk, monkeypatch):
    d = desk
    d.control.flag_wrong(d.c.memory_id, d.c.revision_id, project=d.scope.project, namespace=d.scope.namespace)
    original = ControlStore.mark_flag_asked

    def record(self, *args, **kwargs):
        original(self, *args, **kwargs)
        d.control.set_connection_settings(d.cid, all_projects=False)
        d.control.set_connection_settings(d.cid, all_projects=True)

    monkeypatch.setattr(ControlStore, "mark_flag_asked", record)
    server = d.open(replacements=True)
    with pytest.raises(ToolError, match="changed"):
        call(server, "bio_memory_pending")


def test_prompt_matching_the_same_space_twice_only_returns_one_terminal(setup):
    from bio_ce import host_hooks

    s = setup
    s.control.set_space_recall(s.project.space_id, "always")
    s.install()
    assert s.recall(host_hooks.USER_PROMPT).count(s.target.memory_id) == 1


def test_no_recall_if_the_flag_snapshot_is_unavailable(setup, monkeypatch):
    s = setup
    s.install()

    def unavailable(self):
        raise RuntimeError("synthetic")

    monkeypatch.setattr(ControlStore, "open_flags", unavailable)
    assert s.recall() == ""


def test_webview_can_request_management_history_but_has_no_approval_api():
    from bio_ce.webview import rules, texts

    for key in ("list.filter.history", "row.superseded", "row.suspended", "drawer.latest"):
        assert texts.EN[key] and texts.KO[key] and texts.EN[key] != texts.KO[key]
    scripts = rules.SCREEN_FOLDER / "js"
    listing = (scripts / "memories.js").read_text(encoding="utf-8")
    drawer = (scripts / "drawer.js").read_text(encoding="utf-8")
    assert "list.filter.history" in listing and "row.status" in listing
    assert "version.latest" in drawer and "drawer.latest" in drawer
    assert all("approv" not in method and "project_state" not in method for method in rules.JS_API)


def test_request_after_disabling_personal_cannot_use_previous_counts(desk, monkeypatch):
    d = desk
    d.control.set_personal_enabled(True)
    server = d.open(replacements=True)
    from bio_ce import mcp_server
    original = mcp_server._compact

    def invalidate(value):
        packed = original(value)
        d.control.set_personal_enabled(False)
        return packed

    monkeypatch.setattr(mcp_server, "_compact", invalidate)
    with pytest.raises(ToolError, match="changed"):
        call(server, "bio_space_list")


def test_stdio_filters_even_without_review_identity_and_blocks_a_late_migration(tmp_path, monkeypatch):
    """An old connection cannot continue returning unfiltered rows after opt-in."""
    from unittest.mock import MagicMock
    from bio_ce import mcp_server
    from bio_ce.control_store import control_database_for
    from bio_ce.core.models import SourceProvenance

    db = tmp_path / "memories.sqlite3"
    with SQLiteMemoryStore(db) as store, ControlStore(control_database_for(db)) as control:
        grant, token = control.create_grant("codex")
        store.add(control.space("general").curated, title="Original", content="Synthetic",
                  source=SourceProvenance("user-entered", "synthetic"))
    monkeypatch.setattr(project_entry.sys, "frozen", True, raising=False)
    monkeypatch.setattr(project_entry, "_installed_client", lambda: None)
    monkeypatch.setattr(mcp_server, "_utf8_stderr", lambda: None)
    monkeypatch.setenv(mcp_server.TOKEN_ENVIRONMENT_VARIABLE, token)
    for name in ("ServerLifetime", "ServerRegistration", "running_servers"):
        monkeypatch.setattr(mcp_server, name, MagicMock())
    original = mcp_server.create_mcp_server
    observed = []

    def capture(*args, **kwargs):
        server, close = original(*args, **kwargs)

        def run(_transport):
            observed.append(kwargs.get("replacements", False))
            assert kwargs.get("handoff") is None
            assert call(server, "bio_memory_list", space="General")["total"] == 1
            if len(observed) == 1:
                with SQLiteMemoryStore(db) as writable:
                    ensure_schema(writable, initialize=True)
                with ControlStore(control_database_for(db)) as migrating, migrating.held_write():
                    migrating.install_flag_cutover()
                with pytest.raises(ToolError):
                    call(server, "bio_memory_list", space="General")

        return SimpleNamespace(run=run), close

    monkeypatch.setattr(mcp_server, "create_mcp_server", capture)
    for _ in range(2):
        assert mcp_server.run_mcp_stdio(db, connection_id=grant.connection_id) == 0
    assert observed == [False, True]
