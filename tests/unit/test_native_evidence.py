# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Native review only. Synthetic controls and project histories, no Windows input or IPC."""

from dataclasses import replace

import pytest

from bio_ce.handoff_flow import Outcome
from bio_ce.handoff_review import project_page
from bio_ce.project_state import Evidence, changes
from bio_ce.state_drafts import Review, Ticket, Unavailable
from tests.integration.test_native_state import PRIVATE, app  # noqa: F401 - synthetic history fixture
from .test_handoff_flow import BIND, DRAFT, REF
from .test_native_review import Lab


OLD = Evidence("blue", "mem_87654321", "rev_" + "b" * 64)


def sources():
    from bio_ce.storage.project_session import ReviewedSource

    return (ReviewedSource(ref=OLD, title="Old policy", body="Old source text", author="user_app",
                           ai_written=False, revision_number=1),
            ReviewedSource(ref=REF, title="Current policy", body="한글 source text\nSecond line\u3164",
                           author="claude", ai_written=True, revision_number=2))


def comparison():
    lab = Lab()
    lab.flow.cancel(lab.ticket)
    before = replace(DRAFT, items=(replace(DRAFT.items[0], source=OLD),))
    lab.access.view = replace(lab.access.view, revision="base", current=before, sources=frozenset({OLD, REF}))
    lab.ticket = lab.flow.submit(BIND, "base", lab.draft)
    return lab


def test_a_referenced_proposal_cannot_be_approved_from_ids_alone():
    lab = Lab()
    with pytest.raises(Unavailable):
        lab.ui.show(lab.flow, lab.ticket, BIND)
    lab.unavailable()


def test_show_previous_and_proposed_source_text_once_without_changing_the_payload():
    lab = comparison()
    page = lab.ui.show(lab.flow, lab.ticket, BIND, evidence=sources)
    form, = lab.forms
    for text in ("Old policy", "Old source text", "user_app", OLD.revision_id, "Current policy",
                 "한글 source text", "Second line", "U+3164", "claude", REF.revision_id,
                 "AI가 적음(사용자 미확인)", "제안에 사용한 근거의 내용도 함께 확인"):
        assert text in form.document
    assert form.document.count("AI가 적음(사용자 미확인)") == 1
    assert "source text" not in page.plain_text() and b"source text" not in page.payload
    assert "\u3164" not in form.document and not form.approval
    form.events.confirmed()
    assert form.approval
    form.events.approve()
    assert lab.results == [(lab.ticket, Outcome.APPROVED)]
    assert lab.flow.claim(lab.ticket, BIND).payload == lab.draft.encode()
    assert not form.document


@pytest.mark.parametrize("problem", ["missing", "extra", "duplicate", "wrong", "missing_author", "oversized", "failed"])
def test_incomplete_or_unverifiable_sources_retire_the_review(problem):
    lab = comparison()

    def read():
        before, after = sources()
        if problem == "missing":
            return (after,)
        if problem == "duplicate":
            return before, after, after
        if problem == "wrong":
            return before, replace(after, ref=replace(REF, revision_id="rev_" + "c" * 64))
        if problem == "extra":
            return before, after, replace(after, ref=replace(REF, space="other"))
        if problem == "missing_author":
            return before, replace(after, author="")
        if problem == "oversized":
            return before, replace(after, body="x" * 1_048_576)
        raise Unavailable()

    with pytest.raises(Unavailable):
        lab.ui.show(lab.flow, lab.ticket, BIND, evidence=read)
    lab.unavailable()


@pytest.mark.parametrize("problem", ["revoked", "body", "author", "label", "control"])
def test_evidence_changed_between_display_and_action_cancels_approval(problem):
    lab = comparison()
    rows = sources()
    allowed = True

    def read():
        if not allowed:
            raise Unavailable()
        return rows

    lab.ui.show(lab.flow, lab.ticket, BIND, evidence=read)
    form = lab.forms[-1]
    form.events.confirmed()
    assert form.approval
    if problem == "revoked":
        allowed = False
    elif problem == "control":
        form.document = form.document.replace("Old source text", "Different source")
    else:
        change = {"body": {"body": "Changed"}, "author": {"author": "other"}, "label": {"ai_written": False}}
        rows = rows[0], replace(rows[1], **change[problem])
    form.events.approve()
    lab.unavailable()


def test_hidden_base_is_distinct_from_first_creation_and_warns_about_replacement():
    review = Review(Ticket(), BIND, "hidden-17", DRAFT, changes(None, DRAFT), 0, 900)
    with pytest.raises(Unavailable):
        project_page(review, None, 900)
    page = project_page(replace(review, filtered=True), None, 900)
    assert "승인하면 전체 상태를 교체합니다" in page.plain_text()
    assert "hidden-17" in page.plain_text()
    fresh = project_page(replace(review, base_revision=None), None, 900)
    assert "승인하면 전체 상태를 교체합니다" not in fresh.plain_text()


def test_restore_confirmation_includes_the_actual_evidence_it_will_use(app):
    with app.store.together():
        app.ledger.withdraw(app.head)
    assert app.run("restore", app.first) == "RESTORED"
    document = app.ui.confirmations[0][1]
    assert "Use the local format." in document and "Decision" in document and app.ref.revision_id in document


def test_owner_withdrawal_confirms_only_the_target_without_rescreening_history(app, monkeypatch):
    from bio_ce import memory_policy, project_state

    def unexpected(*_):
        pytest.fail("Local management must not screen approved text again")

    for module in (memory_policy, project_state):
        for name in ("detect_secrets", "detect_injection"):
            if hasattr(module, name):
                monkeypatch.setattr(module, name, unexpected)
    assert app.run("withdraw") == "WITHDRAWN"
    current, prior = app.ui.entries
    assert PRIVATE + " current" in current.document and PRIVATE + " before" in prior.document
    assert app.ref.memory_id in current.document and "Use the local format." in current.document
    (action, document), = app.ui.confirmations
    assert action == "withdraw" and app.head in document and app.first not in document
    assert app.space.space_id in document and app.space.display_name in document
    for value in (PRIVATE, app.ref.memory_id, app.ref.revision_id, "Decision", "Use the local format."):
        assert value not in document
    assert app.ui.closed and app.ui.text is None
    assert app.ledger._chain()[1:] == [app.head, app.first]
    assert app.ledger.head().action == "withdraw"


def test_owner_can_view_history_but_filtered_restore_stops_before_confirmation(app, monkeypatch):
    from bio_ce import memory_policy, project_state

    with app.store.together():
        withdrawn = app.ledger.withdraw(app.head)
    previous = memory_policy.detect_secrets
    screened = []

    def stricter(*values):
        assert app.ui.entries, "Content screening started before the owner chose restore"
        if any(PRIVATE in (value or "") for value in values):
            screened.append(True)
            return ("synthetic",)
        return previous(*values)

    for module in (memory_policy, project_state):
        if hasattr(module, "detect_secrets"):
            monkeypatch.setattr(module, "detect_secrets", stricter)
    assert app.run("restore", app.first) == "UNAVAILABLE"
    prior = next(entry for entry in app.ui.entries if entry.revision == app.first)
    assert prior.action == "approve" and PRIVATE + " before" in prior.document
    assert app.ref.revision_id in prior.document and "Use the local format." in prior.document
    assert screened and not app.ui.confirmations and app.ui.closed and app.ui.text is None
    assert app.ledger._chain() == [withdrawn, app.head, app.first]


def test_excluded_item_drops_its_evidence_but_keeps_the_previous_reference():
    lab = comparison()
    lab.ui.show(lab.flow, lab.ticket, BIND, evidence=sources)
    lab.forms[-1].events.confirmed()
    lab.forms[-1].events.exclude("storage")
    assert not lab.forms[-1].approval
    lab.forms[-1].events.confirmed()
    assert lab.forms[-1].approval
    lab.forms[-1].events.exclude("trial")
    form = lab.forms[-1]
    assert not form.approval and "Old source text" in form.document
    form.events.confirmed()
    assert form.approval
    assert "한글 source text" not in form.document and REF.memory_id not in form.document


def test_losing_evidence_on_refresh_clears_the_native_form_without_a_click():
    lab = comparison()
    readable = True

    def read():
        if not readable:
            raise Unavailable()
        return sources()

    lab.ui.show(lab.flow, lab.ticket, BIND, evidence=read)
    readable = False
    lab.forms[-1].events.refresh()
    lab.unavailable()
