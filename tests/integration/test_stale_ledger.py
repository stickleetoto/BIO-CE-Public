# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Withdrawing an inaccessible approval confers no authority to reuse its text."""

from dataclasses import asdict, replace

import pytest

from bio_ce import project_state
from bio_ce.project_state import InvalidState, ProjectState, Task
from bio_ce.storage.state_ledger import StateLedger, StateUnavailable
from tests.integration.test_native_state import PRIVATE, SOURCE, app  # noqa: F401


APPROVAL = dict(author="codex", editor="user_app", confirmed_by="user_app")


def fresh(p):
    return ProjectState(p.space.space_id, (Task("fresh", "A new review", "active"),), ())


def stale(p):
    return p.store.revise(p.space.curated, p.ref.memory_id, expected_revision_id=p.ref.revision_id,
                          title="Current", content="Current source.", source=SOURCE)


def test_withdrawal_exposes_no_stale_document_and_only_restart_can_append_to_it(app):
    p = app
    stale(p)
    with pytest.raises(StateUnavailable):
        p.ledger.head()
    target = p.ledger.withdrawable_head()
    assert target.revision == p.head and target.state is None and PRIVATE not in str(asdict(target))
    with pytest.raises(StateUnavailable):
        p.ledger.revision(p.head)
    with pytest.raises(StateUnavailable), p.store.together():
        p.ledger.withdraw(p.first)
    with p.store.together():
        withdrawn = p.ledger.withdraw(p.head)
    with pytest.raises(StateUnavailable):
        p.ledger.withdrawable_head()
    with pytest.raises(StateUnavailable), p.store.together():
        p.ledger.restore(withdrawn, p.head)
    with pytest.raises(StateUnavailable), p.store.together():
        p.ledger.append(withdrawn, fresh(p), **APPROVAL)
    with p.store.together():
        new = p.ledger.restart(withdrawn, fresh(p), **APPROVAL)
    head = p.ledger.head()
    assert head.action == "approve" and head.state == fresh(p) and head.restored_from is None
    assert p.ledger._chain() == [new, withdrawn, p.head, p.first]
    with pytest.raises(StateUnavailable), p.store.together():
        p.ledger.restart(withdrawn, fresh(p), **APPROVAL)


@pytest.mark.parametrize("damage", [
    "UPDATE state_part SET invalid=1 WHERE section='tasks'",
    "UPDATE state_part SET evidence_rev='wrong' WHERE section='items'",
    "UPDATE state_part SET fragment=x'7b7d' WHERE section='items'",
    "DELETE FROM state_part WHERE section='items'",
    "UPDATE state_revision SET impaired=1",
    "UPDATE state_revision SET parent=rev",
    "UPDATE state_revision SET confirmed_by='codex'",
    "DELETE FROM revisions WHERE revision_number=1",
    "UPDATE revisions SET content='Modified without a new revision' WHERE revision_number=1",
    "UPDATE revisions SET previous_revision_id='missing' WHERE revision_number=2",
    "UPDATE memories SET current_revision_id='missing'",
])
def test_a_stale_reference_cannot_mask_damage(app, damage):
    p = app
    stale(p)
    with p.store.together():
        p.store._connection.execute(damage)
    with pytest.raises(StateUnavailable):
        p.ledger.withdrawable_head()
    with pytest.raises(StateUnavailable), p.store.together():
        p.ledger.withdraw(p.head)
    assert p.store._connection.execute("SELECT COUNT(*) FROM state_revision").fetchone()[0] == 2


def test_absent_and_erased_targets_cannot_be_withdrawn(app):
    p = app
    with pytest.raises(StateUnavailable):
        StateLedger(p.store, p.other.space_id).withdrawable_head()
    p.store.erase(p.space.curated, [p.ref.memory_id])
    with pytest.raises(StateUnavailable):
        p.ledger.withdrawable_head()
    with pytest.raises(StateUnavailable), p.store.together():
        p.ledger.withdraw(p.head)


@pytest.mark.parametrize("reject", ["active", "missing", "wrong-id", "wrong-space", "actor", "outside", "policy"])
def test_restart_requires_an_exact_withdrawal_and_a_fresh_admissible_approval(app, monkeypatch, reject):
    p = app
    body, options = fresh(p), APPROVAL.copy()
    with p.store.together():
        expected = p.head if reject == "active" else p.ledger.withdraw(p.head)
    before = p.ledger._chain()
    if reject == "missing":
        expected = None
    elif reject == "wrong-id":
        expected = p.first
    elif reject == "wrong-space":
        body = replace(body, space=p.other.space_id)
    elif reject == "actor":
        options["confirmed_by"] = "codex"
    elif reject == "policy":
        monkeypatch.setattr(project_state, "detect_injection", lambda text: text == "A new review")
    with pytest.raises((StateUnavailable, InvalidState)):
        if reject == "outside":
            p.ledger.restart(expected, body, **options)
        else:
            with p.store.together():
                p.ledger.restart(expected, body, **options)
    assert p.ledger._chain() == before
