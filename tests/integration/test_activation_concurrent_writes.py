# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A committed append must not strand an approved installation or its recovery."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event

import pytest

from bio_ce import project_entry
from bio_ce.auto_memory import AutoMemoryWriter
from bio_ce.control_store import ControlStore
from bio_ce.storage import backup, project_migration as migration, project_schema
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

from .test_migration_commit_boundary import _interrupt, _layout, _reopen, original


def _audit(peer, label):
    peer.record(host="codex", connection_id=None, action="search", outcome="ok", detail={"query": label})


def _activity(p):
    with ControlStore(p.authority, read_only=True) as reader:
        return reader.recent_activity()


def test_waiting_audit_writer_commits_once_during_activation(original, monkeypatch):
    p = original
    before = _activity(p)
    held = migration._ExistingControl.held_write
    started = Event()

    with ControlStore(p.authority) as peer, ThreadPoolExecutor(max_workers=1) as pool:
        def trace(statement):
            if statement == "BEGIN IMMEDIATE":
                started.set()

        peer._connection.set_trace_callback(trace)

        @contextmanager
        def interleave(control):
            with held(control):
                yield
                if started.is_set():
                    return
                # Start a real peer while both writers are held. Wait for its
                # COMMIT immediately after preparation, before acknowledgement.
                pending = pool.submit(_audit, peer, "waiting")
                assert started.wait(timeout=10)
            pending.result(timeout=10)

        monkeypatch.setattr(migration._ExistingControl, "held_write", interleave)
        enabled = project_entry.enable_projects(p.path, p.target, confirm=lambda _: True)
    after = _activity(p)
    assert after[1:] == before and after[0].detail == {"query": "waiting"}
    assert enabled
    for _ in range(2):
        _reopen(p, active=True)
        assert _activity(p) == after


def _legacy_create(p):
    # A pre-opt-in client with no project layout check. Exercise the real
    # policy, memory, FTS and audit writes using a separate connection.
    with ControlStore(p.authority) as peer:
        writer = AutoMemoryWriter(p.path, peer, scope=p.row.scope, connection_id=p.grant.connection_id)
        return writer.create(title="Peer choice", content="Peer prefers green tea", category="preference",
                             confidence="high", evidence="user_stated")


def test_accepted_legacy_create_survives_activation(original, monkeypatch):
    p = original
    together = migration._ExistingMemories.together
    results = []

    @contextmanager
    def interleave(store):
        with together(store):
            yield
        if not results:
            results.append(_legacy_create(p))

    monkeypatch.setattr(migration._ExistingMemories, "together", interleave)
    enabled = project_entry.enable_projects(p.path, p.target, confirm=lambda _: True)
    result, = results
    assert result["status"] == "created"
    assert enabled
    for _ in range(2):
        _reopen(p, active=True)
        with SQLiteMemoryStore(p.path, read_only=True) as store:
            saved = store.read(p.row.scope, result["memory_id"])
            assert saved.revision_id == result["revision_id"] and saved.content == "Peer prefers green tea"
        assert _activity(p)[0].revision_id == saved.revision_id


@pytest.mark.parametrize("fault,active", [("exit-after-first", False), ("exit-after-second", True)])
def test_audit_appends_after_crash_preserve_history_and_backup(original, fault, active):
    p = original
    with ControlStore(p.authority) as peer:
        _audit(peer, "prior")
    before = _activity(p)
    _interrupt(p, fault)
    pair = backup.pair_path(p.target)
    hashes = backup.file_sha256(p.target), backup.file_sha256(pair)
    with ControlStore(p.authority) as peer:
        _audit(peer, "first")
        _audit(peer, "second")
    after = _activity(p)
    assert after[2:] == before and [entry.detail["query"] for entry in after[:2]] == ["second", "first"]
    for _ in range(2):
        _reopen(p, active)
        assert _activity(p) == after
        assert (backup.file_sha256(p.target), backup.file_sha256(pair)) == hashes


@pytest.mark.parametrize("damage", ["edit", "delete", "sequence", "authority", "text"])
def test_an_append_cannot_hide_changes_to_existing_rows(original, damage):
    p = original
    with ControlStore(p.authority) as peer:
        _audit(peer, "prior")
    previous = _activity(p)[0].entry_id
    _interrupt(p, "exit-after-second")
    with ControlStore(p.authority) as control, SQLiteMemoryStore(p.path) as store:
        _audit(control, "later")
        with control.held_write():
            db = control._connection
            if damage == "edit":
                db.execute("UPDATE audit_log SET outcome='changed' WHERE entry_id=?", (previous,))
            elif damage == "delete":
                db.execute("DELETE FROM audit_log WHERE entry_id=?", (previous,))
            elif damage == "sequence":
                db.execute("UPDATE sqlite_sequence SET seq=seq+1 WHERE name='audit_log'")
            elif damage == "authority":
                control.set_connection_settings(p.grant.connection_id, all_projects=False)
            else:
                with store.together():
                    store._connection.execute("UPDATE revisions SET content='changed' WHERE memory_id=?",
                                              (p.row.memory_id,))
        before = _layout(p)
        with pytest.raises(project_schema.ProjectSchemaError):
            project_entry.resume_moves(control, store)
        assert _layout(p) == before
        assert not db.in_transaction and not store._connection.in_transaction
