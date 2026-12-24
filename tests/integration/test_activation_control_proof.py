# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Only complete, attributable legacy control changes can explain a prepared pair."""

import json

import pytest

from bio_ce import flag_cutover, project_entry
from bio_ce.auto_memory import AutoMemoryWriter
from bio_ce.control_store import ControlStore, MODE_AUTO_MEMORY, _now
from bio_ce.storage import project_schema
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

from tests.integration.test_activation_concurrent_writes import _legacy_create
from tests.integration.test_migration_commit_boundary import _interrupt, _layout, original


def _mark(p, key, rev):
    with ControlStore(p.authority) as c:
        return c.flag_wrong(key, rev, project=p.row.scope.project, namespace=p.row.scope.namespace)


class _ResolvingPeer(AutoMemoryWriter):
    """Model only v1.2's explicit resolve call, which could act on this open mark."""

    def _open_mark(self, memory_id):
        assert self.control._connection.execute(
            "SELECT 1 FROM memory_flags WHERE memory_id=? AND status='open'", (memory_id,)).fetchone()
        return False


def _close(c, key, status, cid, revision=None):
    # Preserve the v1.2 writer's SQL, including the gap before the optional audit.
    with c.held_write():
        assert c._connection.execute(
            "UPDATE memory_flags SET status=?,closed_at=?,closed_by=?,closed_revision_id=? "
            "WHERE memory_id=? AND status='open'", (status, _now(), cid, revision, key)).rowcount == 1


@pytest.mark.parametrize("operation", ["asked", "half-kept", "kept", "half-fixed", "fixed", "retracted"])
def test_old_ai_cannot_consume_the_owners_prepared_mark(original, operation):
    p = original
    row = _legacy_create(p)
    key, rev, cid = row["memory_id"], row["revision_id"], p.grant.connection_id
    mark = _mark(p, key, rev)
    _interrupt(p, "exit-after-second")
    prepared = json.loads(_layout(p)[1])["cutover"]
    with ControlStore(p.authority) as c:
        c.mark_flag_asked(mark, cid)
        if operation in ("kept", "half-kept"):
            _close(c, key, "kept", cid)
            if operation == "kept":
                c.record(host=p.grant.host, connection_id=cid, action="flag", outcome="kept", memory_id=key)
        elif operation != "asked":
            writer = _ResolvingPeer(p.path, c, scope=p.row.scope, connection_id=cid)
            if operation == "retracted":
                result = writer.request_retract(memory_id=key, expected_revision_id=rev,
                                                reason="The user withdrew this.")
            else:
                result = writer.update(memory_id=key, expected_revision_id=rev, title="Tea",
                                       content="The user prefers jasmine tea.", change_type="correction",
                                       confidence="high", evidence="user_stated")
            assert result["status"] == ("retracted" if operation == "retracted" else "updated")
            if operation != "half-fixed":
                _close(c, key, operation, cid, result["revision_id"])
        before = tuple(c._connection.execute("SELECT * FROM memory_flags").fetchone())
    for _ in range(2):
        with ControlStore(p.authority) as c, SQLiteMemoryStore(p.path) as store:
            project_entry.resume_moves(c, store)
            assert flag_cutover.read(c._connection, required=True).encode() == prepared
            assert tuple(c._connection.execute("SELECT * FROM memory_flags").fetchone()) == before
            assert [r["flag_id"] for r in c.open_flags()] == [mark]


@pytest.mark.parametrize("point", ["exit-after-first", "exit-after-second"])
def test_multiple_servers_can_add_only_their_own_settings_and_new_project_spaces(original, point):
    p = original
    with ControlStore(p.authority) as c:
        other, _ = c.create_grant("other", mode=MODE_AUTO_MEMORY)
    _interrupt(p, point)
    cid = p.grant.connection_id
    with ControlStore(p.authority) as c:
        c.trip_brake(cid, "edit")
        c.trip_brake(other.connection_id, "retract")
        assert c.note_client(cid, {"name": "Garden tool"}) == "mismatch"
        assert c.note_client(other.connection_id, {"name": "First", "version": "v" * 63 + " 7"}) == "first"
        assert c.note_client(other.connection_id, {"name": "Second"}) == "other"
        space = c.create_space("Garden")
        c.set_space_description(space.space_id, "Garden plan")
        c.record(host=p.grant.host, connection_id=cid, action="space-create", outcome="created",
                 detail={"space_id": space.space_id})
        partial = c.create_space("Books")
        notes = c.connection_notes(other.connection_id)
        assert len(notes) == 2
    for _ in range(2):
        with ControlStore(p.authority) as c, SQLiteMemoryStore(p.path) as store:
            project_entry.resume_moves(c, store)
            assert c.space(partial.space_id) == partial
            assert c.connection_notes(other.connection_id) == notes
            assert set(c.brakes(cid)) == {"edit"}
            assert set(c.brakes(other.connection_id)) == {"retract"}
            assert (flag_cutover.read(c._connection) is None) == (point == "exit-after-first")


@pytest.mark.parametrize("damage", [
    "user-close", "foreign-close", "no-fix", "new-mark", "original-mark", "ask-time", "other-setting",
    "note", "brake", "recall", "first-space", "unmatched-audit", "overwritten-setting",
])
def test_an_allowed_note_does_not_excuse_an_unproved_control_change(original, damage):
    p = original
    key, cid = p.row.memory_id, p.grant.connection_id
    mark = _mark(p, key, p.row.revision_id)
    with ControlStore(p.authority) as c:
        c.trip_brake(cid, "edit")
    _interrupt(p, "exit-after-second")
    with ControlStore(p.authority) as c, SQLiteMemoryStore(p.path) as store:
        c.mark_flag_asked(mark, cid)
        assert c.note_client(cid, {"name": "Garden tool"}) == "mismatch"
        if damage in ("user-close", "foreign-close"):
            _close(c, key, "kept", "user_app" if damage == "user-close" else "absent")
        elif damage == "no-fix":
            _close(c, key, "fixed", cid, p.row.revision_id)
        elif damage == "unmatched-audit":
            c.record(host=p.grant.host, connection_id=cid, action="flag", outcome="kept", memory_id=key)
        else:
            c.create_space("Garden")
            changes = {
                "new-mark": "INSERT INTO memory_flags(memory_id,revision_id,project,namespace,created_at) "
                            "SELECT memory_id,revision_id,project,namespace,created_at FROM memory_flags",
                "original-mark": "UPDATE memory_flags SET created_at='changed'",
                "ask-time": "UPDATE memory_flags SET asked_at='now'",
                "other-setting": "INSERT INTO app_settings VALUES ('unknown','on','now')",
                "note": "UPDATE app_settings SET value='{}' WHERE key LIKE '%.mismatch_client'",
                "brake": "INSERT INTO app_settings VALUES ('brake.edit.absent','now','now')",
                "recall": "UPDATE spaces SET recall='always' WHERE display_name='Garden'",
                "first-space": "UPDATE spaces SET display_name='Different' WHERE kind='general'",
                "overwritten-setting": "UPDATE app_settings SET value=updated_at||'x' WHERE key LIKE 'brake.edit.%'",
            }
            with c.held_write():
                assert c._connection.execute(changes[damage]).rowcount == 1
        prepared = _layout(p)
        with pytest.raises(project_schema.ProjectSchemaError):
            project_entry.resume_moves(c, store)
        assert _layout(p) == prepared


@pytest.mark.parametrize("wrong_scope", [False, True])
def test_fixed_connection_is_authoritative_only_at_its_exact_scope(original, wrong_scope):
    from bio_ce.core.models import MemoryScope

    p = original
    with ControlStore(p.authority) as c:
        grant, _ = c.create_grant("codex", mode=MODE_AUTO_MEMORY, project="fixed", namespace="notes")
    scope = MemoryScope(grant.project, grant.namespace)
    _interrupt(p, "exit-after-second")
    with ControlStore(p.authority) as c, SQLiteMemoryStore(p.path) as store:
        writer = AutoMemoryWriter(p.path, c, scope=scope, connection_id=grant.connection_id)
        result = writer.create(title="Bound choice", content="The user prefers tea.", category="preference",
                               confidence="high", evidence="user_stated")
        assert result["status"] == "created"
        key = result["memory_id"]
        if wrong_scope:
            assert store.move(scope, p.row.scope, [key]) == 1
            prepared = _layout(p)
            with pytest.raises(project_schema.ProjectSchemaError):
                project_entry.resume_moves(c, store)
            assert _layout(p) == prepared
        else:
            project_entry.resume_moves(c, store)
            assert store.read(scope, key).revision_id == result["revision_id"]


@pytest.mark.parametrize("unrelated", [False, True])
def test_legacy_fix_and_flag_closure_straddling_preparation(original, unrelated):
    p = original
    row = _legacy_create(p)
    key, rev, cid = row["memory_id"], row["revision_id"], p.grant.connection_id
    mark = _mark(p, key, rev)
    with ControlStore(p.authority) as c:
        writer = _ResolvingPeer(p.path, c, scope=p.row.scope, connection_id=cid)
        changed = writer.update(memory_id=key, expected_revision_id=rev, title="Tea",
                                content="The user now prefers black tea.", change_type="correction",
                                confidence="high", evidence="user_stated")
        assert changed["status"] == "updated"
    _interrupt(p, "exit-after-second")
    with ControlStore(p.authority) as c, SQLiteMemoryStore(p.path) as store:
        _close(c, key, "fixed", cid, rev if unrelated else changed["revision_id"])
        if unrelated:
            with pytest.raises(project_schema.ProjectSchemaError):
                project_entry.resume_moves(c, store)
        else:
            project_entry.resume_moves(c, store)
            assert [r["flag_id"] for r in c.open_flags()] == [mark]
