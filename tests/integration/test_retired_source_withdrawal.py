# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""An intact retired source can justify withdrawal, never a failed projection read."""

import sqlite3
from uuid import uuid4

import pytest

from bio_ce.project_state import Evidence
from bio_ce.storage import replacement_store
from bio_ce.storage.replacement_store import ReplacementStore
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from bio_ce.supersession import Action, Change, Rights
from tests.integration.test_stale_owner_withdrawal import (
    SOURCE, Screen, Selection, app, check_redacted,  # noqa: F401
)


@pytest.fixture
def dated(request, monkeypatch):
    # Use the normal writer so the immutable revision ID covers the validity period.
    add = SQLiteMemoryStore.add

    def with_deadline(store, scope, **kwargs):
        return add(store, scope, valid_until="2098-01-01T00:00:00Z", **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(SQLiteMemoryStore, "add", with_deadline)
        p = request.getfixturevalue("app")
    return p


def replace_source(p):
    row = p.store.add(p.space.curated, title="New choice", content="Other private text.", source=SOURCE)
    target = Evidence(p.space.space_id, row.memory_id, row.revision_id)
    refs = frozenset((p.ref, target))
    links = ReplacementStore(p.store, lambda: Rights(0, refs, refs), scope_of=lambda key: p.space.curated)
    change = Change(uuid4().hex, links.generation, Action.LINK, (p.ref,), target)
    links.apply(change, actor="user_app", confirmed_by="user_app", confirm=lambda _: True)
    return links, target


@pytest.mark.parametrize("restored", [False, True], ids=["approval", "restoration"])
@pytest.mark.parametrize("reason", ["replacement", "cancelled", "interrupted", "expiry"])
def test_retired_reference_allows_only_redacted_owner_withdrawal(dated, monkeypatch, reason, restored):
    p = dated
    head = p.head
    if restored:
        with p.store.together():
            withdrawn = p.ledger.withdraw(head)
            head = p.ledger.restore(withdrawn, p.first)
    if reason != "expiry":
        links, target = replace_source(p)
        if reason == "cancelled":
            change = Change(uuid4().hex, links.generation, Action.CANCEL, (p.ref,), None, target)
            links.apply(change, actor="user_app", confirmed_by="user_app", confirm=lambda _: True)
        if reason == "interrupted":
            p.store.retract(p.space.curated, target.memory_id, expected_revision_id=target.revision_id, source=SOURCE)
    else:
        monkeypatch.setattr(replacement_store, "utc_now", lambda: "2099-01-01T00:00:00.000000Z")
    assert not p.control.open_flags()
    assert not p.store._connection.execute("SELECT 1 FROM state_part WHERE invalid=1").fetchone()
    before = p.ledger._chain()
    assert p.run("withdraw", head) == "WITHDRAWN"
    assert p.ui.entries[0].action == "stale" and "근거 변경" in p.ui.entries[0].document
    (action, text), = p.ui.confirmations
    assert action == "withdraw" and head in text and p.space.space_id in text and "근거 변경" in text
    assert "Other private text." not in text and p.ui.closed and p.ui.text is None
    check_redacted(p, p.ui)
    latest = p.ledger.head()
    assert latest.action == "withdraw" and latest.parent == head
    assert p.ledger._chain() == [latest.revision, *before]
    history = Screen(p.space.space_id, Selection("restore", head))
    assert p.run(factory=lambda _: history) == "UNAVAILABLE"
    assert not history.confirmations and p.ledger.head().revision == latest.revision
    check_redacted(p, history)


@pytest.mark.parametrize("fault", ["missing-event", "bad-destination", "failed-read", "expired-broken-edge"])
def test_broken_relationship_never_authorizes_a_redacted_withdrawal(dated, monkeypatch, fault):
    p = dated
    replace_source(p)
    if fault == "failed-read":
        def fail(*args):
            raise sqlite3.OperationalError("synthetic projection unavailable")

        monkeypatch.setattr(replacement_store._View, "edge", fail)
    else:
        with p.store.together():
            if fault == "bad-destination":
                p.store._connection.execute("UPDATE replacement_event SET dst_rev='missing'")
            else:
                p.store._connection.execute("UPDATE replacement_current SET event_seq=999999")
        if fault == "expired-broken-edge":
            monkeypatch.setattr(replacement_store, "utc_now", lambda: "2099-01-01T00:00:00.000000Z")
    assert p.run("withdraw", p.head) == "UNAVAILABLE"
    assert not p.ui.confirmations and p.ledger._chain() == [p.head, p.first]
    check_redacted(p, p.ui)
