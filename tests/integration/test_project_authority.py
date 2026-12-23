# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Scope review to the facts the person saw. Synthetic SQLite files and native peer fixtures."""

from dataclasses import replace
import json

import pytest

from bio_ce.core.models import SourceProvenance
from bio_ce.project_handoff import HandoffTools, Target
from bio_ce.project_state import Evidence, Item
from bio_ce.state_drafts import DraftQueue, Unavailable
from bio_ce.storage.project_session import ProjectReader, ProjectSession
from tests.integration.test_project_session import STAMP, project  # noqa: F401


def decision(p, origin="user_confirmed"):
    ai = SourceProvenance("ai-auto-memory", "claude:fixture",
                          {"host": "claude", "evidence": origin, "guess": False})
    row = p.store.add(p.space.curated, title="Atlas", content="Prefer isolated SQLite.", source=ai)
    ref = Evidence(p.sid, row.memory_id, row.revision_id)
    return replace(p.state, items=(Item("db", "decision", origin, "codex", STAMP, source=ref),))


def display(p, proposal):
    return ProjectSession.for_display(p.path, p.binding, proposal, None, peer_live=lambda: p.peer.live)


@pytest.mark.parametrize("origin", ["user_stated", "user_confirmed"])
def test_model_metadata_and_state_only_decision_cannot_confirm_a_source(project, origin):
    p = project
    proposal = decision(p, origin)
    with p.session(proposal) as session, pytest.raises(Unavailable):
        session.commit_review(proposal.encode(), generation=0, confirm=lambda: True)
    assert p.read() is None


def test_display_must_read_the_exact_source_then_approve_once(project):
    p = project
    proposal = decision(p)
    with display(p, proposal) as ui, p.session(proposal) as session:
        with pytest.raises(Unavailable):
            ui.review_digest()
        with pytest.raises(Unavailable):
            session.evidence_for_review()
        source, = ui.evidence_for_review()
        assert source.ref == proposal.sources[0] and source.ai_written is True
        assert (source.title, source.body, source.author) == ("Atlas", "Prefer isolated SQLite.", "claude")
        assert "Prefer isolated" not in repr(source)
        digest = ui.review_digest()
        assert len(digest) == 64 and p.read() is None
        rev = session.commit_review(proposal.encode(), generation=0, confirm=lambda: True,
                                    evidence_digest=digest)
    assert p.read()["revision"] == rev
    assert "Prefer isolated" not in json.dumps(p.read())
    # Approving a project revision does not promote the AI memory's own authorship.
    assert p.store.read(p.space.curated, source.ref.memory_id).source.source_type == "ai-auto-memory"


@pytest.mark.parametrize("what", ["hash", "flag", "revised", "access", "peer", "archive_cycle"])
def test_approval_after_an_authority_or_reference_change_is_rejected(project, what):
    p = project
    proposal = decision(p)
    with p.session(proposal) as mcp, display(p, proposal) as ui:
        row, = ui.evidence_for_review()
        digest = ui.review_digest()
        ref = row.ref
        if what == "hash":
            digest = "f" * 64
        elif what == "flag":
            p.control.flag_wrong(ref.memory_id, ref.revision_id, project=p.space.project,
                                 namespace=p.space.curated.namespace)
        elif what == "revised":
            p.store.revise(p.space.curated, ref.memory_id, expected_revision_id=ref.revision_id,
                           title="Atlas", content="New suggestion", source=SourceProvenance("user-entered", "user"))
        elif what == "access":
            p.control.set_connection_settings(p.cid, all_projects=False)
            p.control.set_connection_settings(p.cid, all_projects=True)
        elif what == "archive_cycle":
            p.control.archive_space(p.sid)
            p.control.unarchive_space(p.sid)
        else:
            p.peer.live = False
        if what != "hash":
            with pytest.raises(Unavailable):
                ui.evidence_for_review()
        with pytest.raises(Unavailable):
            mcp.commit_review(proposal.encode(), generation=0, confirm=lambda: True, evidence_digest=digest)
    assert p.read() is None


@pytest.mark.parametrize("change", ["memory", "other_space", "audit", "other_grant", "during_approval"])
def test_unrelated_commit_does_not_invalidate_review(project, change):
    p = project

    def extra_write():
        p.store.add(p.space.curated, title="Other", content="Independent text.",
                    source=SourceProvenance("user-entered", "synthetic"))
        return True

    with display(p, p.state) as ui, p.session() as mcp:
        if change == "memory":
            extra_write()
        if change == "other_space":
            other = p.control.create_space("Separate")
            p.control.archive_space(other.space_id)
        if change == "audit":
            p.control.record(host="claude", connection_id=p.other.connection_id, action="create", outcome="denied")
        if change == "other_grant":
            p.control.set_connection_settings(p.other.connection_id, all_projects=True)
        assert ui.current(p.binding) is not None and mcp.current(p.binding) is not None
        ok = extra_write if change == "during_approval" else lambda: True
        rev = mcp.commit_review(p.state.encode(), generation=0, confirm=ok)
    assert p.read()["revision"] == rev


def test_a_filtered_revision_allows_explicit_replacement_without_showing_old_text(project, monkeypatch):
    from bio_ce import project_state

    p = project
    with p.session() as writer:
        rev = writer.commit_review(p.state.encode(), generation=0, confirm=lambda: True)
    changed = replace(p.state, items=(replace(p.note, body="New safe summary."),))
    old_filter = project_state.detect_injection
    monkeypatch.setattr(project_state, "detect_injection", lambda text: text == p.note.body or old_filter(text))
    reader = ProjectReader(p.path, p.cid, p.token)
    target = Target(p.control.grant(p.cid), p.space)
    service = HandoffTools(reader, lambda: p.control, lambda name, write: target)
    assert service.read("Atlas", target) is None and p.read() is None
    assert service.lookup("Atlas") == {"status": "filtered", "revision": rev}
    with p.session(changed, rev) as writer:
        view = writer.current(p.binding)
        assert view.filtered and view.current is None and view.revision == rev
        queue = DraftQueue(writer.current, lambda *_: None)
        ticket = queue.propose(p.binding, changed)
        from bio_ce.handoff_review import project_page
        review = queue.review(ticket)
        page = project_page(review, None, review.deadline)
        assert p.note.body not in page.plain_text() and "전체 상태를 교체" in page.plain_text()
        queue.cancel(ticket)
        updated = writer.commit_review(changed.encode(), generation=0, confirm=lambda: True)
    assert p.read()["revision"] == updated
    assert p.note.body not in json.dumps(p.read())
