# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Real state and source revisions with synthetic native controls. No desktop input."""

from dataclasses import replace
import json

import pytest

from bio_ce import native_state
from bio_ce.native_review import _source_text
from bio_ce.project_state import Evidence
from bio_ce.state_drafts import Unavailable
from bio_ce.storage import replacement_store
from bio_ce.storage.project_session import _digest
from tests.integration.test_native_state import SOURCE, app  # noqa: F401
from tests.integration.test_project_authority import decision, display
from tests.integration.test_project_session import project  # noqa: F401
from tests.integration.test_retired_source_withdrawal import replace_source
from tests.integration.test_stale_owner_withdrawal import check_redacted


@pytest.mark.parametrize("action", [None, "erase", "withdraw", "restore"])
def test_unverified_projection_keeps_owner_history_open_without_authorizing_changes(app, monkeypatch, action):
    p = app
    replace_source(p)
    before = p.ledger._chain()
    monkeypatch.setattr(replacement_store, "utc_now", lambda: "2001-01-01T00:00:00.000000Z")
    outcome = p.run(action)
    assert outcome == ("UNAVAILABLE" if action else "CLOSED")
    assert p.ui.closed and not p.ui.confirmations and p.ledger._chain() == before
    assert len(p.ui.entries) == len(before)
    head = p.ui.entries[0]
    assert head.action == "unavailable" and head.document is None
    check_redacted(p, p.ui)

    # Exercise the actual menu's enablement and labels without creating a WinForms window.
    class Menu:
        def _dialog(self, title, labels, document, actions, *, allowed):
            assert labels and "근거" in document(0)
            for i in range(len(labels)):
                assert not any(allowed(i, n) for n in range(len(actions)))

    native_state._Forms.choose(Menu(), p.ui.entries)


@pytest.mark.parametrize("manual", [True, False])
def test_displayed_version_and_full_id_come_from_the_same_actual_revision(project, manual):
    p = project
    proposal = decision(p)
    first = proposal.sources[0]
    original = p.store.read(p.space.curated, first.memory_id)
    revised = p.store.revise(p.space.curated, first.memory_id, expected_revision_id=first.revision_id,
                             title="Next decision", content="Use a separate workspace.",
                             source=SOURCE if manual else original.source)
    assert revised.revision_number == 2
    source = Evidence(p.sid, first.memory_id, revised.revision_id)
    proposal = replace(proposal, items=(replace(proposal.items[0], source=source),))
    with display(p, proposal) as screen, p.session(proposal) as writer:
        rows = screen.evidence_for_review()
        text = _source_text(rows, None, proposal)
        assert "Version 2 / 버전 2" in text and revised.revision_id in text and first.revision_id not in text
        assert revised.content in text and ("사용자 직접 입력" if manual else "사용자 미확인") in text
        assert rows[0].revision_number == 2
        assert screen.review_digest() != _digest((replace(rows[0], revision_number=1),))
        for invalid in (True, 0, -1, "2"):
            with pytest.raises(Unavailable):
                _source_text((replace(rows[0], revision_number=invalid),), None, proposal)
        revision = writer.commit_review(proposal.encode(), generation=0,
                                        evidence_digest=screen.review_digest(), confirm=lambda: True)
    assert p.read()["revision"] == revision
    exported = json.dumps(p.read())
    assert "revision_number" not in exported and revised.content not in exported


def test_history_uses_the_source_number_and_keeps_the_full_revision(app):
    assert app.run() == "CLOSED"
    for entry in app.ui.entries:
        assert "Version 1 / 버전 1" in entry.document and app.ref.revision_id in entry.document
