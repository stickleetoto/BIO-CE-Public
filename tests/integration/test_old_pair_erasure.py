# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Synthetic writes in old-client order. No legacy executable or user database."""

import asyncio
from contextlib import contextmanager
import sqlite3
from types import SimpleNamespace

import pytest

from bio_ce import host_hooks, project_entry
from bio_ce.control_store import (
    CURATION_CLEANUP_PENDING, CURATION_DISCARDED, ControlStore, ControlStoreError, control_database_for,
)
from bio_ce.core.models import SourceProvenance
from bio_ce.flag_cutover import KEY
from bio_ce.inbox import forget_memory
from bio_ce.mcp_server import ToolError, create_mcp_server
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


@contextmanager
def pair(tmp_path, *, before):
    path = tmp_path / "memories.sqlite3"
    with SQLiteMemoryStore(path) as store, ControlStore(control_database_for(path)) as control:
        grant, token = control.create_grant("codex")
        scope = control.space("general").curated

        def add(name):
            return store.add(scope, title=name, content="Synthetic private text for " + name,
                             source=SourceProvenance("user-entered", "synthetic"))

        def mark(row):
            return control.flag_wrong(row.memory_id, row.revision_id, project=scope.project, namespace=scope.namespace)

        target, survivor, safe = add("Removed sentinel"), add("Preserved sentinel"), add("Public sentinel")
        keep = mark(survivor)
        if before:
            removed = mark(target)
        ensure_schema(store, initialize=True)
        with control.held_write():
            control.install_flag_cutover()
        if not before:
            removed = mark(target)
        assert {r["flag_id"] for r in control.open_flags()} == {keep, removed}
        yield SimpleNamespace(**locals())


def setting(c):
    return c._connection.execute("SELECT value FROM app_settings WHERE key=?", (KEY,)).fetchone()[0]


def intents(c):
    return tuple(tuple(row) for row in c._connection.execute("SELECT * FROM curation_items ORDER BY item_id"))


def old_delete(c, key):
    # An old client knows nothing about the cutover setting or the new pruning helper.
    with c.held_write():
        assert c._connection.execute("DELETE FROM memory_flags WHERE memory_id=?", (key,)).rowcount == 1


def old_steps(p, through):
    key = p.target.memory_id
    old_delete(p.control, key)
    if through == "control":
        return
    item = p.control.open_discard([key], status=CURATION_CLEANUP_PENDING)
    if through == "intent":
        return
    assert p.store.erase(p.scope, [key]).deleted == 1
    if through == "discarded":
        p.control.set_curation_status(item, CURATION_DISCARDED)


def blocked(c):
    with pytest.raises(ControlStoreError):
        c.require_flag_cutover()
    with pytest.raises(ControlStoreError):
        c.open_flags()


def restored(p, control, store):
    history = intents(control)
    assert project_entry.resume_moves(control, store) == 0
    control.require_flag_cutover()
    assert [r["flag_id"] for r in control.open_flags()] == [p.keep]
    assert p.target.memory_id not in setting(control)
    assert store.location(p.target.memory_id) is None
    assert store.read(p.scope, p.survivor.memory_id) == p.survivor
    stable = setting(control)
    assert project_entry.resume_moves(control, store) == 0
    assert setting(control) == stable and intents(control) == history


@pytest.mark.parametrize("before", [True, False], ids=["open-at-cutover", "marked-later"])
@pytest.mark.parametrize("phase", ["control", "intent", "erased", "discarded"])
def test_old_delete_at_each_boundary_only_startup_can_reconcile(tmp_path, before, phase):
    with pair(tmp_path, before=before) as p:
        old_steps(p, phase)
        raw = setting(p.control)
        assert p.target.memory_id in raw
        assert not any(secret in raw for secret in (p.target.title, p.target.content, p.token, str(p.path)))
        blocked(p.control)
    with SQLiteMemoryStore(p.path) as store, ControlStore(control_database_for(p.path)) as control:
        blocked(control)
        if phase in ("control", "intent"):
            history = intents(control)
            with pytest.raises(ControlStoreError):
                project_entry.resume_moves(control, store)
            assert store.read(p.scope, p.target.memory_id) == p.target
            assert setting(control) == raw and intents(control) == history
            blocked(control)
        else:
            restored(p, control, store)


@pytest.mark.parametrize("phase", ["control", "discarded"])
def test_live_server_and_hook_neither_disclose_nor_repair_pending_erasure(tmp_path, phase):
    with pair(tmp_path, before=False) as p:
        cid = p.grant.connection_id
        server, close = create_mcp_server(p.path, connection_id=cid, token=p.token, replacements=True)
        request = host_hooks.HookRequest(host_hooks.SESSION_START, "codex", p.path, cid, p.token)
        args = {"space": "General", "memory_id": p.safe.memory_id}
        try:
            assert p.safe.content in asyncio.run(server.call_tool("bio_memory_read", args)).content[0].text
            assert p.safe.title in host_hooks.build_context(request, {}, replacements=True)
            old_steps(p, phase)
            raw, history = setting(p.control), intents(p.control)
            with pytest.raises(ToolError) as error:
                asyncio.run(server.call_tool("bio_memory_read", args))
            assert p.safe.content not in str(error.value) and p.safe.memory_id not in str(error.value)
            assert host_hooks.build_context(request, {}, replacements=True) == ""
            assert setting(p.control) == raw and intents(p.control) == history
            blocked(p.control)
        finally:
            close()


@pytest.mark.parametrize("fault", ["absent-intent", "other-id", "multiple-ids", "second-missing"])
def test_wrong_or_incomplete_delete_evidence_keeps_all_pending_pairs(tmp_path, fault):
    with pair(tmp_path, before=True) as p:
        key = p.target.memory_id
        old_delete(p.control, key)
        if fault == "other-id":
            p.control.open_discard([p.safe.memory_id])
        elif fault == "multiple-ids":
            p.control.open_discard([key, p.safe.memory_id])
        elif fault == "second-missing":
            p.control.open_discard([key])
            old_delete(p.control, p.survivor.memory_id)
        assert p.store.erase(p.scope, [key]).deleted == 1
        raw, history = setting(p.control), intents(p.control)
        with pytest.raises(ControlStoreError):
            project_entry.resume_moves(p.control, p.store)
        blocked(p.control)
        assert setting(p.control) == raw and intents(p.control) == history
        assert p.store.read(p.scope, p.survivor.memory_id) == p.survivor


def test_failure_to_commit_reconciliation_preserves_the_pending_evidence(tmp_path):
    with pair(tmp_path, before=True) as p:
        old_steps(p, "discarded")
        db = p.control._connection
        raw, history = setting(p.control), intents(p.control)
        denied = []

        def reject(op, command, *_):
            if op == sqlite3.SQLITE_TRANSACTION and command == "COMMIT":
                denied.append(command)
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        db.set_authorizer(reject)
        try:
            with pytest.raises((ControlStoreError, sqlite3.DatabaseError)):
                project_entry.resume_moves(p.control, p.store)
        finally:
            db.set_authorizer(None)
        assert denied and not db.in_transaction and not p.store._connection.in_transaction
        assert setting(p.control) == raw and intents(p.control) == history
        blocked(p.control)
        restored(p, p.control, p.store)


@pytest.mark.parametrize("before", [True, False])
def test_current_forget_prunes_the_guard_before_reporting_completion(tmp_path, before):
    with pair(tmp_path, before=before) as p:
        result = forget_memory(p.store, p.control, p.scope, p.target.memory_id)
        assert result.completed and result.deleted == 1
        assert p.control.recent_activity(limit=1)[0].outcome == "forgotten"
        p.control.require_flag_cutover()
        assert [row["flag_id"] for row in p.control.open_flags()] == [p.keep]
        assert p.target.memory_id not in setting(p.control)
        restored(p, p.control, p.store)


def test_remaining_revision_blocks_recovery_even_when_the_memory_row_is_missing(tmp_path):
    with pair(tmp_path, before=False) as p:
        old_steps(p, "intent")
        # Model a damaged legacy file, not a valid erasure. Only this synthetic
        # writer bypasses the FK, and it is closed before the application reads.
        db = sqlite3.connect(p.path)
        try:
            db.execute("PRAGMA foreign_keys=OFF")
            with db:
                assert db.execute("DELETE FROM memories WHERE memory_id=?", (p.target.memory_id,)).rowcount == 1
        finally:
            db.close()
        assert p.store.location(p.target.memory_id) is None
        assert p.store._connection.execute(
            "SELECT 1 FROM revisions WHERE memory_id=?", (p.target.memory_id,)).fetchone()
        raw, history = setting(p.control), intents(p.control)
        with pytest.raises(ControlStoreError):
            project_entry.resume_moves(p.control, p.store)
        assert setting(p.control) == raw and intents(p.control) == history
        blocked(p.control)
