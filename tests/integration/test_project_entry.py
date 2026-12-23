# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Installation boundaries using local synthetic files, injected trust and no machine settings."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


@pytest.fixture
def installed(tmp_path):
    from bio_ce import project_entry as entry
    from bio_ce.storage.project_schema import ensure_schema

    database = tmp_path / "data" / "memories.sqlite3"
    with SQLiteMemoryStore(database) as store, ControlStore(control_database_for(database)) as control:
        grant, token = control.create_grant("codex")
        cid = grant.connection_id
        identity = SimpleNamespace(role="mcp", image="synthetic")
        verify = Mock(return_value=True)
        yield SimpleNamespace(**locals())


def test_source_run_is_inert_and_does_not_read_installed_settings(installed, monkeypatch):
    p = installed
    anchor = Mock(side_effect=AssertionError("no registry in source tests"))
    monkeypatch.setattr(p.entry, "installed_anchor", anchor)
    with p.entry.host_projects(p.database, p.cid, p.token) as adapter:
        assert adapter is None
    anchor.assert_not_called()
    assert not p.store._connection.execute("SELECT 1 FROM sqlite_master WHERE name='state_head'").fetchall()


@pytest.mark.parametrize("reason", ["old", "partial", "untrusted", "legacy", "revoked", "wrong_token", "missing"])
def test_host_cannot_create_or_repair_an_installation(installed, monkeypatch, reason):
    p = installed
    db = p.database
    if reason != "old":
        p.ensure_schema(p.store, initialize=True)
        with p.control.held_write():
            p.control.install_flag_cutover()
    if reason == "partial":
        p.store._connection.execute("DROP TRIGGER replacement_erased")
    if reason == "untrusted":
        p.verify.return_value = False
    if reason == "revoked":
        p.control.revoke(p.cid)
    if reason == "missing":
        db = p.tmp_path / "absent" / "memories.sqlite3"
    before = p.store._connection.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0]
    monkeypatch.setattr(p.entry, "_installed_client", lambda: (p.verify, p.identity))
    with p.entry.host_projects(db, None if reason == "legacy" else p.cid,
                               "bad" if reason == "wrong_token" else p.token) as client:
        assert client is None
    assert not (p.tmp_path / "absent").exists()
    assert p.store._connection.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0] == before


def test_trusted_existing_project_opens_and_closes_the_host_adapter(installed, monkeypatch):
    p = installed
    p.ensure_schema(p.store, initialize=True)
    with p.control.held_write():
        p.control.install_flag_cutover()
    monkeypatch.setattr(p.entry, "_installed_client", lambda: (p.verify, p.identity))
    with p.entry.host_projects(p.database, p.cid, p.token) as client:
        assert client is not None
        p.verify.assert_called_with(p.identity)
        assert client.read(p.cid, "general") is None
    assert client.closed


def test_app_requires_explicit_confirmation_before_backup_or_initialization(installed):
    p = installed
    confirm = Mock(return_value=False)
    backup = p.tmp_path / "protected" / "before.sqlite3"
    assert p.entry.enable_projects(p.database, backup, confirm=confirm) is False
    confirm.assert_called_once()
    assert not backup.exists()
    assert not p.store._connection.execute("SELECT 1 FROM sqlite_master WHERE name='state_head'").fetchall()


def test_app_migrates_only_on_original_selection_after_clear_disclosure(installed):
    p = installed
    backup = p.tmp_path / "protected" / "before.sqlite3"
    shown = []

    def confirm(message):
        shown.append(message)
        assert not backup.exists()
        return True

    assert p.entry.enable_projects(p.database, backup, confirm=confirm) is True
    assert len(shown) == 1 and "backup" in shown[0].lower() and "1.2" in shown[0]
    assert backup.is_file()
    p.ensure_schema(p.store)
    assert p.entry.enable_projects(p.database, backup, confirm=confirm) is False
    assert len(shown) == 1
