# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Verify the full prepared pair even when another writer has appended records."""

import json

import pytest

from bio_ce import project_entry
from bio_ce.control_store import ControlStore
from bio_ce.core.models import SourceProvenance
from bio_ce.storage import project_schema
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

from .test_activation_concurrent_writes import _activity, _audit, _legacy_create
from .test_migration_commit_boundary import _interrupt, _layout, _reopen, original


@pytest.mark.parametrize("claim", ["unmatched-write", "wrong-host", "unmatched-reason"])
def test_an_audit_row_alone_is_not_proof_of_a_valid_write(original, claim):
    p = original
    _interrupt(p, "exit-after-second")
    if claim == "unmatched-reason":
        assert _legacy_create(p)["status"] == "created"
    with ControlStore(p.authority) as control, SQLiteMemoryStore(p.path) as store:
        if claim == "unmatched-write":
            control.record(host=p.grant.host, connection_id=p.grant.connection_id,
                           action="retract", outcome="retracted", memory_id=p.row.memory_id,
                           revision_id=p.row.revision_id)
        elif claim == "wrong-host":
            control.record(host="different", connection_id=p.grant.connection_id,
                           action="create", outcome="rejected", detail={"code": "invalid_request"})
        else:
            detail = dict(control.recent_activity()[0].detail, reason="Not in the recorded source")
            with control.held_write():
                changed = control._connection.execute(
                    "UPDATE audit_log SET detail_json=? WHERE action='create' AND outcome='created'",
                    (json.dumps(detail, ensure_ascii=False, sort_keys=True),))
                assert changed.rowcount == 1
        pending = _layout(p)
        with pytest.raises(project_schema.ProjectSchemaError):
            project_entry.resume_moves(control, store)
        assert _layout(p) == pending


def test_ordinary_refusal_does_not_block_recovery(original):
    p = original
    _interrupt(p, "exit-after-first")
    with ControlStore(p.authority) as control:
        control.record(host=p.grant.host, connection_id=p.grant.connection_id,
                       action="create", outcome="rejected", detail={"code": "invalid_request"})
    activity = _activity(p)
    _reopen(p, False)
    assert _activity(p) == activity


@pytest.mark.parametrize("fault,active", [("exit-after-first", False), ("exit-after-second", True)])
def test_a_second_crash_rechecks_all_appends_without_replaying_them(original, fault, active):
    p = original
    _interrupt(p, fault)
    prepared = _layout(p)
    with ControlStore(p.authority) as control:
        _audit(control, "before recovery")
    _interrupt(p, "recover-before")
    assert _layout(p) == prepared
    with ControlStore(p.authority) as control:
        _audit(control, "after interruption")
    entries = _activity(p)
    _interrupt(p, "recover-after")
    for _ in range(2):
        _reopen(p, active)
        assert _activity(p) == entries


@pytest.mark.parametrize("damage", ["gap", "duplicate-sequence", "bad-json", "unlogged-memory"])
def test_unverifiable_append_does_not_consume_the_preparation(original, damage):
    p = original
    _interrupt(p, "exit-after-first")
    with ControlStore(p.authority) as control, SQLiteMemoryStore(p.path) as store:
        _audit(control, "ordinary")
        with control.held_write():
            db = control._connection
            if damage == "gap":
                db.execute("DELETE FROM audit_log WHERE entry_id=(SELECT max(entry_id) FROM audit_log)")
                _audit(control, "after gap")
            elif damage == "duplicate-sequence":
                db.execute("INSERT INTO sqlite_sequence SELECT name,seq FROM sqlite_sequence WHERE name='audit_log'")
            elif damage == "bad-json":
                db.execute("UPDATE audit_log SET detail_json='[]' WHERE entry_id=(SELECT max(entry_id) FROM audit_log)")
            else:
                store.add(p.row.scope, title="Unlogged", content="A different memory.",
                          source=SourceProvenance("user-entered", "synthetic"))
        before = _layout(p)
        with pytest.raises(project_schema.ProjectSchemaError):
            project_entry.resume_moves(control, store)
        assert _layout(p) == before
        assert not db.in_transaction and not store._connection.in_transaction


@pytest.mark.parametrize("damage", ["authority", "old-body", "new-body", "index", "wrong-audit"])
def test_legacy_create_does_not_authorize_any_other_change(original, damage):
    p = original
    _interrupt(p, "exit-after-second")
    created = _legacy_create(p)
    assert created["status"] == "created"
    with ControlStore(p.authority) as control, SQLiteMemoryStore(p.path) as store:
        with control.held_write(), store.together():
            if damage == "authority":
                control.set_connection_settings(p.grant.connection_id, all_projects=False)
            elif damage == "wrong-audit":
                control._connection.execute("UPDATE audit_log SET title='Unexpected' WHERE revision_id=?",
                                            (created["revision_id"],))
            elif damage == "index":
                store._connection.execute("UPDATE memory_fts SET title='Unexpected' WHERE memory_id=?",
                                          (p.row.memory_id,))
            else:
                key = p.row.memory_id if damage == "old-body" else created["memory_id"]
                store._connection.execute("UPDATE revisions SET content='Unexpected' WHERE memory_id=?", (key,))
        prepared = _layout(p)
        for _ in range(2):
            with pytest.raises(project_schema.ProjectSchemaError):
                project_entry.resume_moves(control, store)
            assert _layout(p) == prepared
            assert not control._connection.in_transaction and not store._connection.in_transaction
