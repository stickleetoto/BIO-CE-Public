# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Only a new review bound to the exact withdrawn head can start another project state."""

import json

import pytest

from bio_ce.state_drafts import Unavailable
from bio_ce.storage.project_session import ProjectReader, ProjectSession
from bio_ce.storage.state_ledger import StateLedger
from tests.integration.test_project_authority import decision
from tests.integration.test_project_session import project  # noqa: F401
from tests.integration.test_stored_policy_split import MARKER, USER, append, original


def _display(p, proposal, base):
    return ProjectSession.for_display(p.path, p.binding, proposal, base, peer_live=lambda: p.peer.live)


def _withdraw(p, approved):
    with p.store.together():
        return StateLedger(p.store, p.sid).withdraw(approved)


def _closed(p):
    approved = append(p, original(p, with_ref=True))
    return approved, _withdraw(p, approved)


def test_only_the_live_writer_gets_a_withdrawal_id_without_state(project):
    p = project
    writer = ProjectReader(p.path, p.cid, p.token)
    reader = ProjectReader(p.path, p.other.connection_id, p.secret)
    assert writer.withdrawn_revision(p.cid, p.sid) is None
    approved = append(p, original(p, with_ref=True))
    assert writer.withdrawn_revision(p.cid, p.sid) is None
    base = _withdraw(p, approved)
    assert writer.read(p.cid, p.sid) is reader.read(p.other.connection_id, p.sid) is None
    assert writer.filtered_revision(p.cid, p.sid) is None
    assert reader.withdrawn_revision(p.other.connection_id, p.sid) is None
    assert writer.withdrawn_revision(p.other.connection_id, p.sid) is None
    assert writer.withdrawn_revision(p.cid, p.sid) == base
    p.control.set_connection_settings(p.cid, all_projects=False)
    assert writer.withdrawn_revision(p.cid, p.sid) is None
    p.control.set_connection_settings(p.cid, all_projects=True)
    assert writer.withdrawn_revision(p.cid, p.sid) == base
    p.control.reissue_token(p.cid)
    assert writer.withdrawn_revision(p.cid, p.sid) is None


@pytest.mark.parametrize("role", ["writer", "display"])
def test_missing_or_stale_base_cannot_mean_first_use_after_withdrawal(project, role):
    p = project
    previous, first = _closed(p)
    ledger = StateLedger(p.store, p.sid)
    with p.store.together():
        restored = ledger.restore(first, previous)
        second = ledger.withdraw(restored)
    for base in (None, previous, first, restored):
        session = p.session(p.state, base) if role == "writer" else _display(p, p.state, base)
        with pytest.raises(Unavailable), session:
            pytest.fail("opened a review for a different withdrawal")
    assert ledger.head().revision == second and p.read() is None


def test_restart_reviews_only_new_sources_and_keeps_withdrawal_as_parent(project):
    p = project
    previous, base = _closed(p)
    proposal = decision(p, "user_stated")
    with p.session(proposal, base) as writer, _display(p, proposal, base) as ui:
        for side in (writer, ui):
            view = side.current(p.binding)
            assert view.current is None and view.revision == base and view.filtered and view.withdrawn
            assert view.sources == frozenset(proposal.sources)
        evidence, = ui.evidence_for_review()
        assert evidence.ref == proposal.sources[0] and evidence.body == "Prefer isolated SQLite."
        assert MARKER not in evidence.body
        digest = ui.review_digest()
        assert digest and p.read() is None
        with pytest.raises(Unavailable):
            ui.commit_review(proposal.encode(), generation=0, evidence_digest=digest, confirm=lambda: True)
        rev = writer.commit_review(proposal.encode(), generation=0, evidence_digest=digest, confirm=lambda: True)
        with pytest.raises(Unavailable):
            writer.commit_review(proposal.encode(), generation=0, evidence_digest=digest, confirm=lambda: True)
    ledger = StateLedger(p.store, p.sid)
    head = ledger.head()
    assert (head.revision, head.parent, head.action, head.restored_from) == (rev, base, "approve", None)
    assert head.confirmed_by == "user_app" and ledger._chain() == [rev, base, previous]
    assert p.read()["payload"] == json.loads(proposal.encode())
    assert MARKER not in str(p.read()) and "Synthetic basis" not in str(p.read())
    assert ProjectReader(p.path, p.cid, p.token).withdrawn_revision(p.cid, p.sid) is None


@pytest.mark.parametrize("event", ["decline", "missing_receipt", "later_withdrawal", "new_mark", "rotate"])
def test_restart_cannot_reuse_an_approval_or_follow_a_new_head(project, event):
    p = project
    previous, base = _closed(p)
    ledger = StateLedger(p.store, p.sid)
    proposal = decision(p)
    confirmations = []
    with p.session(proposal, base) as writer, _display(p, proposal, base) as ui:
        row, = ui.evidence_for_review()
        digest = ui.review_digest()

        def confirm():
            confirmations.append(True)
            if event == "later_withdrawal":
                with p.store.together():
                    restored = ledger.restore(base, previous)
                    ledger.withdraw(restored)
            elif event == "new_mark":
                p.control.flag_wrong(row.ref.memory_id, row.ref.revision_id,
                                     project=p.space.project, namespace=p.space.curated.namespace)
            elif event == "rotate":
                p.control.reissue_token(p.cid)
            return event != "decline"

        with pytest.raises(Unavailable):
            writer.commit_review(proposal.encode(), generation=0, confirm=confirm,
                                 evidence_digest=None if event == "missing_receipt" else digest)
        with pytest.raises(Unavailable):
            writer.commit_review(proposal.encode(), generation=0, confirm=lambda: True, evidence_digest=digest)
        if event == "later_withdrawal":
            assert ui.current(p.binding) is None and ledger.head().revision != base
        else:
            assert ledger.head().revision == base
    assert confirmations == ([] if event == "missing_receipt" else [True])
    assert ledger.head().action == "withdraw" and p.read() is None


def test_invalid_withdrawal_never_discloses_a_base_or_opens_a_session(project):
    p = project
    _, base = _closed(p)
    with p.store.together():
        p.store._connection.execute("UPDATE state_revision SET impaired=1 WHERE rev=?", (base,))
    assert ProjectReader(p.path, p.cid, p.token).withdrawn_revision(p.cid, p.sid) is None
    for session in (p.session(p.state, base), _display(p, p.state, base)):
        with pytest.raises(Unavailable), session:
            pytest.fail("accepted an invalid withdrawal")


@pytest.mark.parametrize("event", ["revise", "round_trip", "retract", "mark"])
def test_withdrawn_stale_sources_are_not_displayed_or_required_by_a_fresh_approval(project, event):
    p = project
    old = original(p, with_ref=True)
    ref, = old.sources
    previous = append(p, old)
    scope = p.space.curated
    if event == "revise":
        p.store.revise(scope, ref.memory_id, expected_revision_id=ref.revision_id,
                       title="Changed", content="The user revised the source.", source=USER)
    elif event == "round_trip":
        other = p.control.create_space("Other")
        assert p.store.move(scope, other.curated, [ref.memory_id]) == 1
        assert p.store.move(other.curated, scope, [ref.memory_id]) == 1
    elif event == "retract":
        p.store.retract(scope, ref.memory_id, expected_revision_id=ref.revision_id, source=USER)
    else:
        p.control.flag_wrong(ref.memory_id, ref.revision_id, project=scope.project, namespace=scope.namespace)
    writer = ProjectReader(p.path, p.cid, p.token)
    assert writer.withdrawn_revision(p.cid, p.sid) is None
    base = _withdraw(p, previous)
    assert writer.withdrawn_revision(p.cid, p.sid) == base and writer.read(p.cid, p.sid) is None
    with p.session(p.state, base) as session, _display(p, p.state, base) as ui:
        assert ui.current(p.binding).current is None and ui.evidence_for_review() == ()
        assert not session.current(p.binding).sources
        revision = session.commit_review(p.state.encode(), generation=0, confirm=lambda: True,
                                         evidence_digest=ui.review_digest())
    assert p.read()["revision"] == revision and p.read()["payload"] == json.loads(p.state.encode())
    assert StateLedger(p.store, p.sid).head().parent == base
