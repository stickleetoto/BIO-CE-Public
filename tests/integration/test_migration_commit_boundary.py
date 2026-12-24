# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Synthetic activation interruptions. No desktop window, saved settings or external database."""

import asyncio
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest

from bio_ce import connections, desktop, host_hooks, project_entry
from bio_ce.control_store import ControlStore, ControlStoreError, MODE_AUTO_MEMORY, control_database_for
from bio_ce.desktop import DesktopMemoryService
from bio_ce.mcp_server import ToolError, create_mcp_server
from bio_ce.storage import backup, project_migration as migration, project_schema
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from bio_ce.webview.app import open_data


@pytest.fixture
def original(tmp_path):
    path = tmp_path / "data" / "memories.sqlite3"
    authority = control_database_for(path)
    target = tmp_path / "backups" / "before-projects-0abccafe9876426789ab001100223344.sqlite3"
    target.parent.mkdir()
    with closing(DesktopMemoryService(path)) as app, ControlStore(authority) as control:
        grant, token = control.create_grant("codex", mode=MODE_AUTO_MEMORY)
        row = app.add(title="Synthetic decision", content="Choose the blue folder.", source_ref="test")
        paths = SimpleNamespace(root=tmp_path, user_database=path, settings_file=tmp_path / "unused.json")
    return SimpleNamespace(**locals())


def _child(path, target, fault):
    # Intercept only the migration writers, never the independent backup readers.
    recovering = fault.startswith("recover-")
    writer = ControlStore if recovering else migration._ExistingControl
    control_write = writer.held_write
    memory_write = migration._ExistingMemories.together
    create = backup.create_backup
    place = backup._place
    committed = []
    denied = []

    def snapshot(*args, **kwargs):
        if fault == "before-backup":
            os._exit(73)
        saved = create(*args, **kwargs)
        if fault == "after-backup":
            os._exit(73)
        return saved

    def publish(temporary, destination):
        place(temporary, destination)
        if fault == "between-backups" and destination == backup.pair_path(target):
            os._exit(73)

    def refuse_commit(action, name, *unused):
        if action == sqlite3.SQLITE_TRANSACTION and name == "COMMIT":
            denied.append(name)
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    def watch(original, side):
        @contextmanager
        def guarded(handle):
            with original(handle):
                yield
                if side == "control" and fault in ("before-control", "recover-before"):
                    os._exit(73)
                if side == "memory" and fault == "before-memory":
                    assert committed == ["control"] and handle._connection.in_transaction
                    os._exit(73)
                if fault == "deny-" + side:
                    handle._connection.set_authorizer(refuse_commit)
            assert not handle._connection.in_transaction
            committed.append(side)
            if (fault == "exit-after-first" and len(committed) == 1
                    or fault == "exit-after-second" and len(committed) == 2
                    or fault == "exit-after-ack" and side == "control" and committed.count(side) == 2
                    or fault == "recover-after" and side == "control"):
                os._exit(73)
        return guarded

    backup.create_backup = snapshot
    backup._place = publish
    writer.held_write = watch(control_write, "control")
    migration._ExistingMemories.together = watch(memory_write, "memory")
    if recovering:
        with ControlStore(control_database_for(path)) as control, SQLiteMemoryStore(path) as store:
            project_entry.resume_moves(control, store)
        raise AssertionError("Desktop recovery did not reach its control commit.")
    assert not project_entry.enable_projects(path, target, confirm=lambda _: True)
    assert fault in ("deny-control", "deny-memory") and denied == ["COMMIT"]


def _interrupt(p, fault):
    program = """
import json, sys, sqlite3
from pathlib import Path
root, src, path, target, fault, version = json.load(sys.stdin)
assert sqlite3.sqlite_version == version
sys.path[:0] = [src, root]
import runpy
child = runpy.run_path(str(Path(root) / 'tests/integration/test_migration_commit_boundary.py'))['_child']
child(Path(path), Path(target), fault)
"""
    args = [str(Path(__file__).resolve().parents[2]), str(Path(desktop.__file__).resolve().parents[1]),
            str(p.path), str(p.target), fault, sqlite3.sqlite_version]
    child = subprocess.run([sys.executable, "-I", "-B", "-c", program], input=json.dumps(args),
                           text=True, capture_output=True, timeout=45)
    assert child.returncode == (0 if fault.startswith("deny-") else 73), child.stderr
    if fault in ("before-backup", "between-backups"):
        assert not p.target.exists() and backup.pair_path(p.target).exists() == (fault == "between-backups")
        return
    assert backup.check_pair(p.target) == (backup.PAIR_MATCHED, backup.pair_path(p.target))


def _layout(p):
    with SQLiteMemoryStore(p.path, read_only=True) as store, ControlStore(p.authority, read_only=True) as control:
        active = project_schema._installed(store._connection)
        marker = control._connection.execute("SELECT value FROM app_settings WHERE key='flags.cutover.v1'").fetchone()
        guard = control._connection.execute("SELECT sql FROM sqlite_master WHERE name='remember_flag_erase'").fetchone()
        return active, marker and marker[0], guard and guard[0]


@pytest.mark.parametrize("fault", ["exit-after-first", "deny-control"])
def test_interrupted_activation_reopens_a_consistent_pair_without_an_implicit_retry(original, monkeypatch, fault):
    p = original
    _interrupt(p, fault)
    pair = backup.pair_path(p.target)
    digests = backup.file_sha256(p.target), backup.file_sha256(pair)
    monkeypatch.setattr(desktop, "privacy_acknowledged", lambda _: True)
    monkeypatch.setattr(project_entry.sys, "frozen", True, raising=False)
    def manager(database, root):
        control = ControlStore(control_database_for(database))
        return SimpleNamespace(control=control, close=control.close)

    monkeypatch.setattr(connections, "MCPConnectionManager", manager)
    attempts = []
    for attempt in range(2):
        ctx = SimpleNamespace(paths=p.paths, state="opening", service=None, connections=None, control=None)
        open_data(ctx)
        try:
            if ctx.state != "ready":
                assert ctx.service is None and ctx.control is None
                assert ctx.state == "failed" and p.row.content not in str(ctx.problem)
                assert _layout(p) == (True, None, None)
                server, close = create_mcp_server(p.path, connection_id=p.grant.connection_id, token=p.token,
                                                  replacements=None)
                try:
                    with pytest.raises(ToolError) as refused:
                        asyncio.run(server.call_tool("bio_memory_read", {"space": "General",
                                                                         "memory_id": p.row.memory_id}))
                    assert p.row.content not in str(refused.value)
                finally:
                    close()
                with ControlStore(p.authority, read_only=True) as check:
                    assert check.authenticate(p.grant.connection_id, p.token) == p.grant
                with SQLiteMemoryStore(p.path, read_only=True) as check:
                    assert check.read(p.row.scope, p.row.memory_id) == p.row
                assert (backup.file_sha256(p.target), backup.file_sha256(pair)) == digests
                attempts.append((ctx.state, "blocked", _layout(p)))
                continue
            attempts.append(("ready", "read", _layout(p)))
            assert ctx.service.read(p.row.memory_id) == p.row
            assert ctx.control.authenticate(p.grant.connection_id, p.token) == p.grant
            assert project_entry.current_mode(ctx) is False
            assert project_entry.confirm_filtering(ctx.service._store, ctx.control) is False
            server, close = create_mcp_server(p.path, connection_id=p.grant.connection_id, token=p.token,
                                              replacements=None)
            try:
                result = asyncio.run(server.call_tool("bio_memory_read", {"space": "General",
                                                                         "memory_id": p.row.memory_id}))
                assert p.row.content in result.content[0].text
            finally:
                close()
        finally:
            if ctx.connections is not None:
                ctx.connections.close()
            if ctx.service is not None:
                ctx.service.close()
        assert _layout(p) == (False, None, None)
        assert (backup.file_sha256(p.target), backup.file_sha256(pair)) == digests
        assert not p.paths.settings_file.exists()
    assert attempts == [("ready", "read", (False, None, None))] * 2


@pytest.mark.parametrize("retained", ["memory", "control"])
def test_preexisting_mismatch_never_becomes_a_recovery_authorization(original, retained):
    p = original
    # Even a genuine pre-activation pair and a complete surviving half cannot
    # prove an interrupted first transition. Simulate loss after a successful one.
    migration.migrate_projects(p.path, p.target)
    if retained == "memory":
        with ControlStore(p.authority) as control, control.held_write():
            control._connection.execute("DELETE FROM app_settings WHERE key='flags.cutover.v1'")
            control._connection.execute("DROP TRIGGER remember_flag_erase")
    else:
        with SQLiteMemoryStore(p.path) as store, store.together():
            for sql in reversed(project_schema._DDL):
                _, kind, name, *_ = sql.split()
                store._connection.execute(f"DROP {kind} {name}")
    assert backup.check_pair(p.target)[0] == backup.PAIR_MATCHED
    before = _layout(p)
    assert before[0] == (retained == "memory") and bool(before[1]) == (retained == "control")
    with SQLiteMemoryStore(p.path) as store, ControlStore(p.authority) as control:
        with pytest.raises((ControlStoreError, project_schema.ProjectSchemaError)):
            project_entry.resume_moves(control, store)
        with pytest.raises((RuntimeError, ControlStoreError, project_schema.ProjectSchemaError)):
            project_entry.confirm_filtering(store, control)
    target = p.target.with_name("unapproved-retry.sqlite3")
    assert not project_entry.enable_projects(p.path, target, confirm=lambda _: True)
    assert not target.exists() and not backup.pair_path(target).exists()
    assert _layout(p) == before


def _reopen(p, active):
    with ControlStore(p.authority) as control, SQLiteMemoryStore(p.path) as store:
        assert project_entry.resume_moves(control, store) == 0
        assert project_entry.confirm_filtering(store, control) is active
        assert store.read(p.row.scope, p.row.memory_id) == p.row
        assert control.authenticate(p.grant.connection_id, p.token) == p.grant
        for db, version in ((store._connection, 1), (control._connection, 2)):
            assert db.execute("PRAGMA user_version").fetchone()[0] == version
            assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            assert not db.in_transaction
    installed, marker, guard = _layout(p)
    assert (installed, bool(marker), bool(guard)) == (active,) * 3
    if active:
        assert json.loads(marker) == {"version": 1, "upper": 0, "open": []}


@pytest.mark.parametrize("fault", [
    "before-backup", "between-backups", "after-backup", "before-control", "before-memory",
    "deny-memory", "exit-after-ack",
])
def test_original_or_completed_activation_survives_repeated_open(original, fault):
    p = original
    _interrupt(p, fault)
    for _ in range(2):
        _reopen(p, active=fault == "exit-after-ack")


@pytest.mark.parametrize("fault,active", [("exit-after-first", False), ("exit-after-second", True)])
def test_crash_during_recovery_reverifies_evidence_and_never_replays_ddl(original, fault, active):
    p = original
    _interrupt(p, fault)
    before = _layout(p)
    assert before[0] == active and before[1] and before[2]
    assert str(p.path) not in before[1] and p.row.content not in before[1] and p.token not in before[1]
    for _ in range(2):
        _interrupt(p, "recover-before")
        assert _layout(p) == before
    _interrupt(p, "recover-after")
    for _ in range(2):
        _reopen(p, active)
    if not active:
        second = p.target.with_name("before-projects-11aa22bb33cc44998765432101234567.sqlite3")
        assert not project_entry.enable_projects(p.path, second, confirm=lambda _: False)
        assert not second.exists()
        assert project_entry.enable_projects(p.path, second, confirm=lambda _: True)
        _reopen(p, True)


@pytest.mark.parametrize("fault", ["exit-after-first", "exit-after-second"])
@pytest.mark.parametrize("damage", ["backup-loss", "backup-copy", "authority", "text", "memory-copy",
                                    "control-copy", "wrong-operation", "partial-ddl", "new-state"])
def test_changed_pair_never_authorizes_cancel_or_ack(original, fault, damage):
    p = original
    _interrupt(p, fault)
    # Fold the synthetic child's WAL before simulating a physical file replacement.
    with SQLiteMemoryStore(p.path), ControlStore(p.authority):
        pass
    if damage == "backup-loss":
        backup.pair_path(p.target).rename(p.target.with_suffix(".saved"))
    elif damage in ("backup-copy", "memory-copy", "control-copy"):
        source = {"backup-copy": p.target, "memory-copy": p.path, "control-copy": p.authority}[damage]
        saved = source.rename(source.with_suffix(".saved"))
        shutil.copyfile(saved, source)
    elif damage == "authority":
        with ControlStore(p.authority) as control:
            control.set_connection_settings(p.grant.connection_id, all_projects=False)
    elif damage == "wrong-operation":
        with ControlStore(p.authority) as control, control.held_write():
            sql = "UPDATE app_settings SET value=replace(value,?,?) WHERE key='flags.cutover.v1'"
            control._connection.execute(sql, (p.target.stem[-32:], "0" * 32))
    else:
        with SQLiteMemoryStore(p.path) as store, store.together():
            db = store._connection
            if damage == "text":
                db.execute("UPDATE revisions SET content='Synthetic change' WHERE memory_id=?", (p.row.memory_id,))
            elif damage == "partial-ddl":
                db.execute("DROP INDEX state_part_by_memory" if project_schema._installed(db)
                           else "CREATE TABLE state_head(space TEXT)")
            else:
                if fault == "exit-after-first":
                    project_schema.ensure_schema(store, initialize=True)
                db.execute("INSERT INTO state_head VALUES('synthetic-space','synthetic-revision')")
    with SQLiteMemoryStore(p.path) as store, ControlStore(p.authority) as control:
        def snapshot():
            def rows(db, sql):
                return list(map(tuple, db.execute(sql)))
            return (rows(control._connection, "SELECT * FROM app_settings ORDER BY key"),
                    rows(control._connection, "SELECT * FROM sqlite_master"),
                    rows(store._connection, "SELECT * FROM sqlite_master"),
                    rows(store._connection, "SELECT * FROM revisions"))
        before = snapshot()
        for _ in range(2):
            with pytest.raises((ControlStoreError, project_schema.ProjectSchemaError)):
                project_entry.resume_moves(control, store)
            assert snapshot() == before
            assert not control._connection.in_transaction and not store._connection.in_transaction


@pytest.mark.parametrize("fault", ["exit-after-first", "exit-after-second"])
def test_pending_setup_blocks_existing_clients_and_backup_without_activating(original, monkeypatch, fault):
    p = original
    monkeypatch.setattr(project_entry.sys, "frozen", True, raising=False)
    cid = p.grant.connection_id
    server, close = create_mcp_server(p.path, connection_id=cid, token=p.token, replacements=False)
    try:
        args = {"space": "General", "memory_id": p.row.memory_id}
        reply = asyncio.run(server.call_tool("bio_memory_read", args))
        assert p.row.content in reply.content[0].text
        _interrupt(p, fault)
        before = _layout(p)
        assert project_entry.filtering_required(p.path) is None
        for tool, options in (("bio_memory_read", args), ("bio_space_list", {}),
                              ("bio_space_create", {"name": "Not allowed", "description": "Synthetic sample."})):
            with pytest.raises(ToolError):
                asyncio.run(server.call_tool(tool, options))
        req = host_hooks.HookRequest(host_hooks.SESSION_START, "codex", p.path, cid, p.token)
        assert not host_hooks.build_context(req, {"cwd": str(p.paths.root)}, replacements=True)
        with closing(DesktopMemoryService(p.path)) as app, ControlStore(p.authority) as control:
            ctx = SimpleNamespace(state="ready", service=app, control=control)
            with pytest.raises((ControlStoreError, RuntimeError)):
                project_entry.current_mode(ctx)
            with pytest.raises(backup.BackupError):
                app.create_backup(p.target.with_name("refused.sqlite3"))
            with pytest.raises(backup.BackupError):
                app.restore_backup(p.target, control=control)
            assert not p.target.with_name("refused.sqlite3").exists()
            assert all(space.display_name != "Not allowed" for space in control.spaces())
        assert _layout(p) == before
    finally:
        close()
    _reopen(p, active=fault == "exit-after-second")


@pytest.mark.parametrize("fault", ["exit-after-first", "exit-after-second"])
@pytest.mark.parametrize("half", ["memory", "control"])
def test_backup_replacement_during_final_pair_check_blocks_recovery(original, monkeypatch, fault, half):
    p = original
    _interrupt(p, fault)
    before = _layout(p)
    checked = backup.check_pair
    swapped = p.target if half == "memory" else backup.pair_path(p.target)
    previous = swapped.with_suffix(".saved")

    def replace_after_read(path):
        result = checked(path)
        assert result == (backup.PAIR_MATCHED, backup.pair_path(p.target))
        if not previous.exists():
            swapped.rename(previous)
            shutil.copyfile(previous, swapped)
        return result

    monkeypatch.setattr(backup, "check_pair", replace_after_read)
    with ControlStore(p.authority) as control, SQLiteMemoryStore(p.path) as store:
        with pytest.raises(project_schema.ProjectSchemaError):
            project_entry.resume_moves(control, store)
        assert not store._connection.in_transaction and not control._connection.in_transaction
    assert previous.is_file() and _layout(p) == before
    assert backup.file_sha256(swapped) == backup.file_sha256(previous)
