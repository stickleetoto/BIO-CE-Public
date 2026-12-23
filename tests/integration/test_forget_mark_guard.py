# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A pending forget must never turn a marked AI source into an eligible memory."""

import sqlite3

import pytest

from bio_ce import mcp_server
from bio_ce.core.models import SourceProvenance
from bio_ce.inbox import finish_pending_cleanups, forget_memory
from bio_ce.state_drafts import Unavailable
from tests.integration.test_managed_recall import call
from tests.integration.test_project_authority import decision, display
from tests.integration.test_project_session import project  # noqa: F401
from tests.integration.test_storage_recovery_boundaries import pending


def search(p, managed):
    # Reopen a second host each time. No in-process flag cache can mask the durable state.
    server, close = mcp_server.create_mcp_server(
        p.path, connection_id=p.other.connection_id, token=p.secret, replacements=managed)
    try:
        rows = call(server, "bio_memory_search", space="Atlas", query="isolated")["results"]
        return {row["memory_id"] for row in rows}
    finally:
        close()


def interrupt_forget(p, ref, monkeypatch):
    db = p.store._connection
    erase = p.store.erase
    denied = []

    def deny(op, command, *_):
        if op == sqlite3.SQLITE_TRANSACTION and command == "COMMIT":
            denied.append(command)
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    def after_delete(scope, keys):
        result = erase(scope, keys)
        assert result.deleted == 1 and db.in_transaction
        db.set_authorizer(deny)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(p.store, "erase", after_delete)
        try:
            with pytest.raises(sqlite3.DatabaseError):
                forget_memory(p.store, p.control, p.space.curated, ref.memory_id)
        finally:
            db.set_authorizer(None)
    assert denied == ["COMMIT"]
    assert not db.in_transaction and not p.control._connection.in_transaction
    assert pending(p.control, ref.memory_id)
    assert p.store.read(p.space.curated, ref.memory_id).revision_id == ref.revision_id


@pytest.mark.parametrize("managed", [False, True], ids=["legacy", "managed"])
def test_failed_memory_commit_keeps_the_marked_row_out_of_fresh_mcp_search(project, monkeypatch, managed):
    p = project
    scope = p.space.curated
    ref, = decision(p, "user_stated").sources
    safe = p.store.add(scope, title="Independent", content="An isolated orchard.",
                       source=SourceProvenance("user-entered", "synthetic"))
    assert search(p, managed) == {safe.memory_id, ref.memory_id}
    flag = p.control.flag_wrong(ref.memory_id, ref.revision_id, project=scope.project, namespace=scope.namespace)
    assert search(p, managed) == {safe.memory_id}
    interrupt_forget(p, ref, monkeypatch)
    assert search(p, managed) == {safe.memory_id}
    assert [row["flag_id"] for row in p.control.open_flags()] == [flag]
    assert finish_pending_cleanups(p.store, p.control) == 1
    assert p.store.location(ref.memory_id) is None and not p.control.open_flags()
    assert not pending(p.control, ref.memory_id)
    assert search(p, managed) == {safe.memory_id}


def test_failed_forget_does_not_make_marked_ai_evidence_eligible_for_new_review(project, monkeypatch):
    p = project
    proposal = decision(p, "user_stated")
    ref, = proposal.sources
    scope = p.space.curated
    with display(p, proposal) as ui:
        assert ui.evidence_for_review()[0].ref == ref
    p.control.flag_wrong(ref.memory_id, ref.revision_id, project=scope.project, namespace=scope.namespace)
    interrupt_forget(p, ref, monkeypatch)
    with pytest.raises(Unavailable), display(p, proposal) as ui:
        ui.evidence_for_review()
    with pytest.raises(Unavailable), p.session(proposal):
        pytest.fail("a pending forget revived a marked decision source")
    assert p.read() is None
    assert finish_pending_cleanups(p.store, p.control) == 1
    assert p.store.location(ref.memory_id) is None and not p.control.open_flags()
