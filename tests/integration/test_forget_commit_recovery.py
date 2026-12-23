# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Durable intent survives failures after validation, through the last cleanup checkpoint."""

import sqlite3

import pytest

from bio_ce.inbox import finish_pending_cleanups, forget_memory
from bio_ce.storage.sqlite_store import PurgeResult
from tests.integration.test_project_session import project  # noqa: F401
from tests.integration.test_storage_recovery_boundaries import add, pending


@pytest.mark.parametrize("side", ["store", "control"])
def test_forget_waits_for_post_commit_checkpoints(project, monkeypatch, side):
    p = project
    key = add(p).memory_id
    observed = []

    def busy():
        observed.append((p.control._connection.in_transaction, p.store._connection.in_transaction))
        return False

    with monkeypatch.context() as patch:
        patch.setattr(getattr(p, side), "checkpoint", busy)
        result = forget_memory(p.store, p.control, p.space.curated, key)
    assert observed == [(False, False)]
    assert result.deleted == 1 and not result.completed
    assert p.store.location(key) is None and pending(p.control, key)
    assert p.control.recent_activity(limit=1)[0].outcome == "cleanup-pending"
    assert finish_pending_cleanups(p.store, p.control) == 1
    assert not pending(p.control, key)


def test_forget_does_not_clear_a_mark_if_the_erase_returns_zero_and_the_row_remains(project, monkeypatch):
    p = project
    row = add(p)
    scope = p.space.curated
    key = row.memory_id
    p.control.flag_wrong(key, row.revision_id, project=scope.project, namespace=scope.namespace)
    with monkeypatch.context() as patch:
        patch.setattr(p.store, "erase", lambda *args: PurgeResult(0, True))
        with pytest.raises(RuntimeError):
            forget_memory(p.store, p.control, scope, key)
        assert finish_pending_cleanups(p.store, p.control) == 0
    assert p.store.read(scope, key) == row and pending(p.control, key)
    assert p.control.recent_activity(limit=1)[0].outcome == "not-erased"
    assert [flag["memory_id"] for flag in p.control.open_flags()] == [key]
    assert finish_pending_cleanups(p.store, p.control) == 1
    assert p.store.location(key) is None and not p.control.open_flags()


@pytest.mark.parametrize("side", ["store", "control"])
def test_forget_real_commit_denial_after_the_intent_can_resume(project, monkeypatch, side):
    p = project
    key = add(p).memory_id
    db = getattr(p, side)._connection
    denied = []
    original = p.control.open_discard

    def deny(op, command, *_):
        if op == sqlite3.SQLITE_TRANSACTION and command == "COMMIT":
            denied.append(command)
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    def arm(*args, **kwargs):
        item = original(*args, **kwargs)
        db.set_authorizer(deny)
        return item

    monkeypatch.setattr(p.control, "open_discard", arm)
    try:
        with pytest.raises(sqlite3.DatabaseError):
            forget_memory(p.store, p.control, p.space.curated, key)
    finally:
        db.set_authorizer(None)
    assert denied == ["COMMIT"]
    assert not p.store._connection.in_transaction and not p.control._connection.in_transaction
    assert pending(p.control, key) and p.store.location(key) is not None
    assert finish_pending_cleanups(p.store, p.control) == 1
    assert p.store.location(key) is None and not pending(p.control, key)
