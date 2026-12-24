# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Check project approval and evidence changes during review and recall with synthetic data."""

from dataclasses import replace
from io import StringIO
import json

import pytest

from bio_ce import host_hooks as hooks, project_state
from bio_ce.core.models import SourceProvenance
from bio_ce.space_moves import move_memories, undo_move
from bio_ce.state_drafts import Unavailable
from bio_ce.storage.project_session import ProjectReader, ProjectSession
from tests.integration.test_project_authority import decision, display
from tests.integration.test_project_session import project  # noqa: F401


def test_approved_project_does_not_promote_the_original_or_waive_the_next_review(project):
    p = project
    proposal = decision(p)
    key = proposal.sources[0].memory_id
    before = p.store.history(p.space.curated, key)
    with display(p, proposal) as ui, p.session(proposal) as writer:
        shown, = ui.evidence_for_review()
        rev = writer.commit_review(proposal.encode(), generation=0, evidence_digest=ui.review_digest(),
                                   confirm=lambda: True)
    assert p.read()["revision"] == rev
    assert p.store.history(p.space.curated, key) == before
    following = replace(proposal, items=(*proposal.items, p.note))
    with ProjectSession.for_display(p.path, p.binding, following, rev, peer_live=lambda: True) as ui:
        repeated, = ui.evidence_for_review()
        assert repeated == shown and repeated.ai_written is True and repeated.author == "claude"
    with p.session(following, rev) as writer, pytest.raises(Unavailable):
        writer.commit_review(following.encode(), generation=0, confirm=lambda: True)
    assert p.read()["revision"] == rev


def test_tighter_filter_stops_a_real_start_hook_handoff_but_preserves_safe_recall(project, monkeypatch):
    p = project
    for name, _ in hooks.FOREIGN_HOOK_MARKERS:
        monkeypatch.delenv(name, raising=False)
    folder = p.path.parent / "atlas"
    folder.mkdir()
    p.control.link_folder(p.sid, folder)
    p.store.add(p.space.curated, title="Safe orchard sentinel", content="Routine notes.",
                source=SourceProvenance("user-entered", "synthetic"))
    with p.session() as writer:
        rev = writer.commit_review(p.state.encode(), generation=0, confirm=lambda: True)

    def start():
        out = StringIO()
        request = hooks.HookRequest(hooks.SESSION_START, "codex", p.path, p.cid, p.token)
        reader = ProjectReader(p.path, p.cid, p.token)
        assert hooks.run_hook(request, StringIO(json.dumps({"cwd": str(folder)})), out,
                              handoff=reader, replacements=True) == 0
        context = json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"]
        assert "Safe orchard sentinel" in context
        return context

    original = start()
    assert p.note.body in original and rev in original
    check = project_state.detect_injection
    monkeypatch.setattr(project_state, "detect_injection", lambda text: text == p.note.body or check(text))
    after = start()
    assert p.note.body not in after and rev not in after and '"project_state":' not in after


def test_unrelated_checkpoint_preserves_a_reviewed_source(project):
    p = project
    proposal = decision(p)
    with display(p, proposal) as ui, p.session(proposal) as writer:
        ui.evidence_for_review()
        digest = ui.review_digest()
        assert p.store.checkpoint(wait=False)
        assert ui.review_digest() == digest
        rev = writer.commit_review(proposal.encode(), generation=0, evidence_digest=digest, confirm=lambda: True)
    assert p.read()["revision"] == rev


@pytest.mark.parametrize("when", ["while-displayed", "after-confirmation"])
def test_round_trip_of_exact_evidence_invalidates_review_even_with_identical_endpoints(project, when):
    p = project
    other = p.control.create_space("Temporary location")
    proposal = decision(p)
    ref = proposal.sources[0]
    moves = []

    def round_trip():
        moved = move_memories(p.store, p.control, source=p.space, target=other, connection_id=None,
                              memory_ids=[ref.memory_id])
        mid = moved["moved"][0]["move_id"]
        undone = undo_move(p.store, p.control, mid)
        moves.append((undone["status"], p.store.read(p.space.curated, ref.memory_id).revision_id))

    with display(p, proposal) as ui, p.session(proposal) as writer:
        ui.evidence_for_review()
        if when == "while-displayed":
            round_trip()
            with pytest.raises(Unavailable):
                ui.review_digest()
        else:
            digest = ui.review_digest()

            def confirm():
                round_trip()
                return True

            with pytest.raises(Unavailable):
                writer.commit_review(proposal.encode(), generation=0, evidence_digest=digest, confirm=confirm)
            with pytest.raises(Unavailable):
                writer.commit_review(proposal.encode(), generation=0, evidence_digest=digest, confirm=lambda: True)
    assert moves == [("undone", ref.revision_id)]
    assert p.store._connection.execute("SELECT COUNT(*) FROM state_revision").fetchone()[0] == 0

@pytest.mark.parametrize("relevant", [True, False])
def test_opening_then_clearing_only_a_reviewed_mark_invalidates_the_decision(project, relevant):
    p = project
    proposal = decision(p)
    ref = proposal.sources[0]
    other = p.store.add(p.space.curated, title="Other", content="Synthetic unrelated note.",
                        source=SourceProvenance("user-entered", "synthetic"))
    with display(p, proposal) as ui, p.session(proposal) as writer:
        ui.evidence_for_review()
        digest = ui.review_digest()
        chosen = ref if relevant else other
        p.control.flag_wrong(chosen.memory_id, chosen.revision_id, project=p.space.project,
                             namespace=p.space.curated.namespace)
        assert p.control.close_flag(chosen.memory_id, "cleared", closed_by="user_app")

        def commit():
            return writer.commit_review(proposal.encode(), generation=0, evidence_digest=digest, confirm=lambda: True)

        if relevant:
            with pytest.raises(Unavailable):
                commit()
            assert p.read() is None
        else:
            assert commit() == p.read()["revision"]
