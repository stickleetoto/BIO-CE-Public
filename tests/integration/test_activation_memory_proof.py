# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Legacy memory writes between the two activation commits and acknowledgement."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from threading import Event

import pytest

from bio_ce import project_entry
from bio_ce.auto_memory import AutoMemoryWriter
from bio_ce.control_store import ControlStore, MODE_AUTO_MEMORY
from bio_ce.core.models import MemoryNotFoundError, SourceProvenance
from bio_ce.space_moves import move_memories
from bio_ce.storage import backup, project_migration as migration, project_schema
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

from .test_activation_concurrent_writes import _activity, _legacy_create
from .test_migration_commit_boundary import _interrupt, _layout, _reopen, original


class _LegacyPeer(ControlStore):
    """Only the simulated writer predates the activation marker."""

    def open_flags(self):
        with self._lock:
            return tuple(map(dict, self._connection.execute(
                "SELECT * FROM memory_flags WHERE status='open' ORDER BY created_at,flag_id")))


def _edit(writer, previous, content="The user now prefers jasmine tea."):
    result = writer.update(memory_id=previous["memory_id"], expected_revision_id=previous["revision_id"],
                           title="Peer choice", content=content, change_type="correction",
                           confidence="high", evidence="user_stated", reason="The user corrected the choice.")
    assert result["status"] == "updated"
    return result


def _move(control, store, grant, key, source, target, *, audited=True):
    with control.held_write():
        result = move_memories(store, control, connection_id=grant.connection_id, memory_ids=[key],
                               source=source, target=target)
    assert [row["memory_id"] for row in result["moved"]] == [key]
    if audited:
        control.record(host=grant.host, connection_id=grant.connection_id, action="space-move", outcome="moved",
                       detail={"from": source.space_id, "to": target.space_id, "count": 1})


def test_waiting_edit_commits_once_before_activation_acknowledgement(original, monkeypatch):
    p = original
    created = _legacy_create(p)
    before = _activity(p)
    ready, release, waiting = Event(), Event(), Event()
    preparing = migration._ExistingControl.held_write
    together = migration._ExistingMemories.together
    with _LegacyPeer(p.authority) as peer, ThreadPoolExecutor(max_workers=1) as pool:
        writer = AutoMemoryWriter(p.path, peer, scope=p.row.scope, connection_id=p.grant.connection_id)
        held = peer.held_write

        @contextmanager
        def pause_before_lock():
            ready.set()  # The other connection has opened both files and read the old head.
            assert release.wait(timeout=15)
            with held():
                yield

        def trace(statement):
            if statement == "BEGIN IMMEDIATE":
                waiting.set()

        monkeypatch.setattr(peer, "held_write", pause_before_lock)
        peer._connection.set_trace_callback(trace)
        pending = pool.submit(_edit, writer, created)
        assert ready.wait(timeout=10)

        @contextmanager
        def interleave(control):
            with preparing(control):
                yield
                if not release.is_set():
                    release.set()
                    assert waiting.wait(timeout=10)
                    assert not pending.done()

        @contextmanager
        def wait_for_edit(store):
            with together(store):
                yield
            pending.result(timeout=10)

        monkeypatch.setattr(migration._ExistingControl, "held_write", interleave)
        monkeypatch.setattr(migration._ExistingMemories, "together", wait_for_edit)
        try:
            enabled = project_entry.enable_projects(p.path, p.target, confirm=lambda _: True)
        finally:
            release.set()
        changed = pending.result(timeout=10)
    after = _activity(p)
    assert after[1:] == before and after[0].revision_id == changed["revision_id"]
    assert enabled
    for _ in range(2):
        _reopen(p, True)
        assert _activity(p) == after
        with SQLiteMemoryStore(p.path, read_only=True) as store:
            saved = store.read(p.row.scope, created["memory_id"])
            assert saved.revision_id == changed["revision_id"] and saved.revision_number == 2
            assert saved.content == "The user now prefers jasmine tea."


@pytest.mark.parametrize("fault,active", [("exit-after-first", False), ("exit-after-second", True)])
def test_chained_edits_and_moves_use_the_grant_at_each_scope(original, fault, active):
    p = original
    with ControlStore(p.authority) as control:
        control.set_connection_settings(p.grant.connection_id, all_projects=False)
        other, _ = control.create_grant("other", mode=MODE_AUTO_MEMORY)
        control.set_connection_settings(other.connection_id, all_projects=True)
        general = control.space("general")
        work = control.create_space("Work")
    _interrupt(p, fault)
    hashes = backup.file_sha256(p.target), backup.file_sha256(backup.pair_path(p.target))
    with _LegacyPeer(p.authority) as control, SQLiteMemoryStore(p.path) as store:
        writer = AutoMemoryWriter(p.path, control, scope=general.curated, connection_id=p.grant.connection_id)
        created = writer.create(title="Peer choice", content="The user prefers green tea.", category="preference",
                                confidence="high", evidence="user_stated")
        assert created["status"] == "created"
        key = created["memory_id"]
        first = _edit(writer, created)
        garden = control.create_space("Garden")
        _move(control, store, other, key, general, garden)
        second = _edit(AutoMemoryWriter(p.path, control, scope=garden.curated, connection_id=other.connection_id),
                       first, "Please serve oolong tea in the afternoon.")
        _move(control, store, other, key, garden, work)
        writer = AutoMemoryWriter(p.path, control, scope=work.curated, connection_id=other.connection_id)
        last = writer.request_retract(memory_id=key, expected_revision_id=second["revision_id"],
                                      reason="The user withdrew this preference.")
        assert last["status"] == "retracted"
        moves = control.space_moves_of(key)
        assert len(moves) == 2
    entries = _activity(p)
    for _ in range(2):
        _reopen(p, active)
        with ControlStore(p.authority, read_only=True) as control, SQLiteMemoryStore(p.path, read_only=True) as store:
            assert control.space_moves_of(key) == moves
            history = store.revisions_of([key])[key]
            assert [r.revision_id for r in history] == [r["revision_id"] for r in (created, first, second, last)]
            assert all(r.scope == work.curated for r in history)
            with pytest.raises(MemoryNotFoundError):
                store.read(work.curated, key)
        assert _activity(p) == entries
        assert (backup.file_sha256(p.target), backup.file_sha256(backup.pair_path(p.target))) == hashes


def test_move_history_committed_before_audit_does_not_strand_the_pair(original):
    p = original
    key = _legacy_create(p)["memory_id"]
    with ControlStore(p.authority) as control:
        general, work = control.space("general"), control.create_space("Work")
    _interrupt(p, "exit-after-second")
    before = _activity(p)
    with ControlStore(p.authority) as control, SQLiteMemoryStore(p.path) as store:
        _move(control, store, p.grant, key, general, work, audited=False)
    _reopen(p, True)
    assert _activity(p) == before
    with SQLiteMemoryStore(p.path, read_only=True) as store:
        assert [hit.memory_id for hit in store.search(work.curated, "tea", limit=5)] == [key]
        assert not store.search(general.curated, "tea", limit=5)


@pytest.mark.parametrize("damage", [
    "old-body", "new-body", "unlogged", "no-author", "wrong-reason", "duplicate-audit", "grant",
    "no-move", "wrong-source", "undo", "denied-destination", "fts-content", "fts-index", "delete",
])
def test_signed_off_edit_does_not_explain_other_changes(original, damage):
    p = original
    created = _legacy_create(p)
    key = created["memory_id"]
    with ControlStore(p.authority) as control:
        general, work = control.space("general"), control.create_space("Work")
        if damage == "denied-destination":
            control.set_connection_settings(p.grant.connection_id, all_projects=False)
    _interrupt(p, "exit-after-second")
    with _LegacyPeer(p.authority) as control:
        writer = AutoMemoryWriter(p.path, control, scope=general.curated, connection_id=p.grant.connection_id)
        changed = _edit(writer, created)
    with ControlStore(p.authority) as control, SQLiteMemoryStore(p.path) as store:
        entry = control.recent_activity()[0]
        assert entry.revision_id == changed["revision_id"]
        with control.held_write(), store.together():
            db, memory = control._connection, store._connection
            if damage in ("old-body", "new-body"):
                revision = created if damage == "old-body" else changed
                memory.execute("UPDATE revisions SET content='Changed' WHERE revision_id=?", (revision["revision_id"],))
            elif damage == "unlogged":
                store.revise(p.row.scope, p.row.memory_id, expected_revision_id=p.row.revision_id,
                             title="Unlogged", content="Unexpected revision", source=SourceProvenance("local", "test"))
            elif damage == "no-author":
                db.execute("UPDATE audit_log SET connection_id=NULL WHERE entry_id=?", (entry.entry_id,))
            elif damage == "wrong-reason":
                detail = json.dumps(dict(entry.detail, reason="Another reason"), ensure_ascii=False, sort_keys=True)
                db.execute("UPDATE audit_log SET detail_json=? WHERE entry_id=?", (detail, entry.entry_id))
            elif damage == "duplicate-audit":
                control.record(host=entry.host, connection_id=entry.connection_id, action="update", outcome="updated",
                               memory_id=key, revision_id=entry.revision_id, title=entry.title, detail=entry.detail)
            elif damage == "grant":
                control.set_connection_settings(p.grant.connection_id, all_projects=False)
            elif damage == "no-move":
                assert store.move(general.curated, work.curated, [key]) == 1
            elif damage in ("wrong-source", "undo", "denied-destination"):
                _move(control, store, p.grant, key, general, work, audited=False)
                if damage == "wrong-source":
                    db.execute("UPDATE space_moves SET from_project=to_project WHERE memory_id=?", (key,))
                elif damage == "undo":
                    db.execute("UPDATE space_moves SET undoes='missing' WHERE memory_id=?", (key,))
            elif damage == "fts-content":
                memory.execute("UPDATE memory_fts SET title='Changed' WHERE memory_id=?", (key,))
            elif damage == "fts-index":
                assert memory.execute("UPDATE memory_fts_data SET block=x'00' WHERE id>10").rowcount > 0
            else:
                memory.execute("DELETE FROM memory_fts WHERE memory_id=?", (p.row.memory_id,))
                memory.execute("DELETE FROM revisions WHERE memory_id=?", (p.row.memory_id,))
                memory.execute("DELETE FROM memories WHERE memory_id=?", (p.row.memory_id,))
        pending = _layout(p)
        for _ in range(2):
            with pytest.raises(project_schema.ProjectSchemaError):
                project_entry.resume_moves(control, store)
            assert _layout(p) == pending
            assert not db.in_transaction and not memory.in_transaction
