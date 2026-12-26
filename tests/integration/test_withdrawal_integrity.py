# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Synthetic integrity checks for a native review. No dialogs, clients or user data."""
import pytest

from bio_ce.project_state import Evidence
from bio_ce.supersession import Action
from tests.integration.test_native_state import SOURCE, app  # noqa: F401
from tests.integration.test_archived_withdrawal import review
from tests.integration.test_retired_source_withdrawal import replace_source
from tests.integration.test_stale_owner_withdrawal import check_redacted
from tests.integration.test_withdrawal_replaced_source import cite_both, apply


def decide(p, archived, valid):
    if archived:
        p.control.archive_space(p.space.space_id)
    initial = p.ledger._chain()
    if archived:
        outcome, ui = review(p, "withdraw", p.head)
    else:
        outcome, ui = p.run("withdraw", p.head), p.ui
    check_redacted(p, ui)
    assert bool(p.control.space(p.space.space_id).archived_at) == archived
    chain = p.ledger._chain()
    if valid:
        assert (outcome, len(ui.confirmations), chain[1:]) == ("WITHDRAWN", 1, initial)
    else:
        assert (outcome, len(ui.confirmations), chain == initial) == ("UNAVAILABLE", 0, True)


@pytest.mark.parametrize("archived", [False, True], ids=["live","archive"])
@pytest.mark.parametrize("loss", [False, True], ids=["kept","erased"])
@pytest.mark.parametrize("case", ["link", "cancel", "no-cancel", "bad-cancel", "no-event"])
def test_relation(app, archived, loss, case):
    p = app
    if loss:
        other = p.store.add(p.space.curated, title="Independent", content="Separate choice.", source=SOURCE)
        p.head = cite_both(p, Evidence(p.space.space_id, other.memory_id, other.revision_id))
        p.store.erase(p.space.curated, [other.memory_id])
    links, target = replace_source(p)
    if "cancel" in case:
        apply(links, Action.CANCEL, p.ref, previous=target)
    fault = {"no-cancel": "DELETE FROM replacement_event WHERE action='cancel'",
             "bad-cancel": "UPDATE replacement_event SET src_rev='other' WHERE action='cancel'",
             "no-event": "UPDATE replacement_current SET event_seq=999999"}.get(case)
    if fault:
        with p.store.together():
            assert p.store._connection.execute(fault).rowcount == 1
    decide(p, archived, not fault)


@pytest.mark.parametrize("archived", [False, True], ids=["live","archive"])
@pytest.mark.parametrize("bad", [False, True], ids=["valid","wrong-origin"])
def test_restore_origin(app, archived, bad):
    p = app
    with p.store.together():
        withdrawn = p.ledger.withdraw(p.head)
        p.head = p.ledger.restore(withdrawn, p.first)
    p.store.erase(p.space.curated, [p.ref.memory_id])
    if bad:
        with p.store.together():
            assert p.store._connection.execute(
                "UPDATE state_revision SET restored_from=? WHERE rev=? AND action='restore'",
                (withdrawn, p.head)).rowcount == 1
    decide(p, archived, not bad)
