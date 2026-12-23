# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Only an independently verified stale head permits a content-free owner withdrawal."""

import sqlite3

import pytest

from bio_ce import native_state
from bio_ce.control_store import ControlStoreError
from bio_ce.native_state import Selection
from bio_ce.state_drafts import Unavailable
from tests.integration.test_native_state import PRIVATE, SOURCE, Screen, app  # noqa: F401


def change_source(p, change):
    scope, ref = p.space.curated, p.ref
    if change == "mark":
        p.control.flag_wrong(ref.memory_id, ref.revision_id, project=scope.project, namespace=scope.namespace)
    elif change == "retract":
        p.store.retract(scope, ref.memory_id, expected_revision_id=ref.revision_id, source=SOURCE)
    elif change in ("moved", "round-trip"):
        assert p.store.move(scope, p.other.curated, [ref.memory_id]) == 1
        if change == "round-trip":
            assert p.store.move(p.other.curated, scope, [ref.memory_id]) == 1
    else:
        p.store.revise(scope, ref.memory_id, expected_revision_id=ref.revision_id,
                       title="Changed evidence", content="Synthetic updated detail.", source=SOURCE)


def check_redacted(p, screen):
    for text in [*(e.document or "" for e in screen.entries), *(doc for _, doc in screen.confirmations)]:
        for private in (PRIVATE, "Use the local format.", "Decision", "Changed evidence",
                        "Synthetic updated detail.", p.ref.memory_id, p.ref.revision_id):
            assert private not in text


@pytest.mark.parametrize("change", ["revise", "moved", "round-trip", "retract", "mark"])
@pytest.mark.parametrize("restored", [False, True], ids=["approval", "restoration"])
def test_only_stale_head_is_withdrawable_and_history_stays_private(app, change, restored):
    head = app.head
    if restored:
        with app.store.together():
            withdrawal = app.ledger.withdraw(head)
            head = app.ledger.restore(withdrawal, app.first)
    change_source(app, change)
    prior = app.ledger._chain()
    assert app.run("withdraw", head) == "WITHDRAWN"
    entry = app.ui.entries[0]
    assert entry.current and entry.revision == head and "근거 변경" in entry.document
    (action, document), = app.ui.confirmations
    assert action == "withdraw" and head in document and app.space.space_id in document
    assert "근거 변경" in document and app.ui.closed and app.ui.text is None
    check_redacted(app, app.ui)
    new = app.ledger.head()
    assert new.action == "withdraw" and new.parent == head
    assert app.ledger._chain() == [new.revision, *prior]
    history = Screen(app.space.space_id, Selection("restore", head))
    assert app.run(factory=lambda _: history) == "UNAVAILABLE"
    assert not history.confirmations and app.ledger.head().revision == new.revision
    check_redacted(app, history)


@pytest.mark.parametrize("problem", ["cancel", "tamper", "trust", "expired", "unmarked", "flag-read", "different"])
def test_exact_stale_selection_must_survive_until_commit(app, monkeypatch, problem):
    change_source(app, "mark")
    before = app.ledger._chain()
    visited = []

    def interrupt():
        visited.append(True)
        if problem == "cancel":
            app.ui.answer = False
        elif problem == "tamper":
            app.ui.text += " "
        elif problem == "trust":
            app.trusted = False
        elif problem == "expired":
            app.now += 901
        elif problem == "flag-read":
            def unavailable():
                raise ControlStoreError("synthetic")

            monkeypatch.setattr(app.control, "open_flags", unavailable)
        elif problem == "different":
            change_source(app, "revise")
        else:
            app.control.close_flag(app.ref.memory_id, "cleared", closed_by="user_app")

    app.ui.during = interrupt
    assert app.run("withdraw") == ("CLOSED" if problem == "cancel" else "UNAVAILABLE")
    assert visited == [True] and app.ui.closed and app.ui.text is None
    assert app.ledger._chain() == before
    check_redacted(app, app.ui)


@pytest.mark.parametrize("failure", ["flag-read", "media", "impaired", "bad-part", "fake-invalid", "generic"])
def test_unverified_failure_is_never_a_withdrawal_reason(app, monkeypatch, failure):
    if failure != "generic":
        change_source(app, "revise")

    def unavailable(*args, **kwargs):
        if failure == "media":
            raise sqlite3.OperationalError("Synthetic media error")
        if failure == "flag-read":
            raise ControlStoreError("Synthetic control error")
        raise Unavailable()

    if failure in ("flag-read", "media"):
        monkeypatch.setattr(app.control, "open_flags", unavailable)
    elif failure == "generic":
        monkeypatch.setattr(native_state, "require_evidence", unavailable)
    else:
        statements = {
            "impaired": "UPDATE state_revision SET impaired=1 WHERE rev=?",
            "bad-part": "UPDATE state_part SET fragment=X'7B7D' WHERE rev=? AND section='tasks'",
            "fake-invalid": "UPDATE state_part SET invalid=1 WHERE rev=? AND section='tasks'",
        }
        with app.store.together():
            app.store._connection.execute(statements[failure], (app.head,))
    assert app.run("withdraw") == "UNAVAILABLE"
    assert not app.ui.confirmations and app.ledger._chain() == [app.head, app.first]
    check_redacted(app, app.ui)
