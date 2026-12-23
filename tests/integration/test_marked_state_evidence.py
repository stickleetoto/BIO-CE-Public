# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A mark applies to the memory. Clearing it cannot revive a superseded reference."""

from contextlib import contextmanager
from dataclasses import replace
import sqlite3

import pytest

from bio_ce.state_drafts import Unavailable
from tests.integration.test_project_authority import decision, display
from tests.integration.test_project_session import project  # noqa: F401


def marked(p, ref):
    return p.control.flag_wrong(ref.memory_id, ref.revision_id, project=p.space.project,
                                namespace=p.space.curated.namespace)


def no_approval(p):
    for table in ("state_revision", "state_head", "state_part"):
        assert p.store._connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def blocked(p, proposal):
    with pytest.raises(Unavailable), display(p, proposal) as ui:
        ui.evidence_for_review()
    with pytest.raises(Unavailable), p.session(proposal):
        pytest.fail("an ineligible reference reached a new review session")
    no_approval(p)


@pytest.mark.parametrize("mark_before_edit", [True, False], ids=["prior-mark", "current-mark"])
def test_marked_ai_memory_cannot_be_reintroduced_by_revision(project, mark_before_edit):
    p = project
    past = decision(p, "user_stated")
    ref, = past.sources
    old = p.store.read(p.space.curated, ref.memory_id)
    if mark_before_edit:
        flag = marked(p, ref)
        blocked(p, past)
    # Simulate a peer revision that preserves the memory ID and the AI provenance.
    new = p.store.revise(p.space.curated, ref.memory_id, expected_revision_id=ref.revision_id,
                         title=old.title, content="Use the revised synthetic basis.", source=old.source)
    current_ref = replace(ref, revision_id=new.revision_id)
    current = replace(past, items=(replace(past.items[0], source=current_ref),))
    if not mark_before_edit:
        flag = marked(p, current_ref)
    blocked(p, past)
    blocked(p, current)
    assert [entry["flag_id"] for entry in p.control.open_flags()] == [flag]
    assert p.control.close_flag(ref.memory_id, "cleared", closed_by="user_app")
    blocked(p, past)

    # Positive control. Only a new review of the exact current source may succeed.
    with display(p, current) as ui, p.session(current) as writer:
        shown, = ui.evidence_for_review()
        assert shown.ref == current_ref and shown.ai_written and shown.body == new.content
        revision = writer.commit_review(current.encode(), generation=0, confirm=lambda: True,
                                        evidence_digest=ui.review_digest())
    assert p.read()["revision"] == revision
    assert p.store.read(p.space.curated, ref.memory_id) == new


@pytest.mark.parametrize("table", ["memory_flags", "revisions"])
def test_read_failure_inside_final_writer_locks_cannot_approve_ai_evidence(project, monkeypatch, table):
    p = project
    proposal = decision(p, "user_stated")
    denied = []
    with display(p, proposal) as ui, p.session(proposal) as writer:
        ui.evidence_for_review()
        digest = ui.review_digest()
        control = writer._control
        memory = writer._store
        db = control._connection if table == "memory_flags" else memory._connection
        together = memory.together

        def deny_read(op, name, *_):
            if op == sqlite3.SQLITE_READ and name == table:
                denied.append((control._connection.in_transaction, memory._connection.in_transaction))
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        @contextmanager
        def interrupted():
            with together():
                db.set_authorizer(deny_read)
                try:
                    yield
                finally:
                    db.set_authorizer(None)

        monkeypatch.setattr(memory, "together", interrupted)
        with pytest.raises(Unavailable):
            writer.commit_review(proposal.encode(), generation=0, confirm=lambda: True, evidence_digest=digest)
        assert denied and all(pair == (True, True) for pair in denied)
        monkeypatch.setattr(memory, "together", together)
        with pytest.raises(Unavailable):
            writer.commit_review(proposal.encode(), generation=0, confirm=lambda: True, evidence_digest=digest)
    no_approval(p)
    assert p.read() is None
