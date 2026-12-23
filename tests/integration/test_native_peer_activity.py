# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Independent SQLite commits while a synthetic owner confirmation is open."""

import pytest

from bio_ce.control_store import ControlStore
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from tests.integration.test_native_replacements import app as replacement_app  # noqa: F401
from tests.integration.test_native_state import PRIVATE, SOURCE
from tests.integration.test_native_state import app as state_app  # noqa: F401


def _mark(control, space, ref):
    return control.flag_wrong(ref.memory_id, ref.revision_id, project=space.curated.project,
                              namespace=space.curated.namespace)


def _other_save(p, peer):
    return peer.add(p.other.curated, title="Separate choice", content="Unrelated note.", source=SOURCE)


def _audit(control, row):
    control.record(host="codex", connection_id=None, action="create", outcome="created",
                   memory_id=row.memory_id, revision_id=row.revision_id)


@pytest.mark.parametrize("case", ["withdraw", "marked-withdraw", "restore", "erase"])
def test_other_space_save_preserves_one_exact_state_confirmation(state_app, case):
    p = state_app
    action, target = case, p.head
    if case == "marked-withdraw":
        _mark(p.control, p.space, p.ref)
        action = "withdraw"
    elif case == "restore":
        with p.store.together():
            withdrawn = p.ledger.withdraw(p.head)
        target = p.first

    completed = []
    with SQLiteMemoryStore(p.store.path) as peer, ControlStore(p.control.path) as control:
        def save():
            row = _other_save(p, peer)
            _audit(control, row)
            completed.append(row.memory_id)

        p.ui.during = save
        result = p.run(action, target)

    assert len(completed) == 1 and p.ui.closed and p.ui.text is None
    (gesture, document), = p.ui.confirmations
    assert gesture == action and target in document and completed[0] not in document
    if action == "erase":
        assert result in {"ERASED", "CHECKPOINT_PENDING"} and p.ledger._chain() == []
    elif action == "restore":
        assert result == "RESTORED"
        head = p.ledger.head()
        assert head.parent == withdrawn and head.restored_from == target
        assert head.state == p.ledger.revision(target).state
    else:
        assert PRIVATE not in document and p.ref.memory_id not in document
        assert result == "WITHDRAWN"
        head = p.ledger.head()
        assert head.parent == target and head.action == "withdraw" and head.state is None


@pytest.mark.parametrize("activity", ["memory", "audit"])
def test_unrelated_peer_commit_preserves_one_exact_link(replacement_app, activity):
    p = replacement_app
    completed = []
    with SQLiteMemoryStore(p.store.path) as peer, ControlStore(p.control.path) as control:
        previous = _other_save(p, peer) if activity == "audit" else None

        def save():
            if previous is None:
                row = _other_save(p, peer)
            else:
                row = previous
                _audit(control, row)
            completed.append(row.memory_id)

        p.screen.during = save
        result = p.run()

    assert len(completed) == 1 and p.screen.closed
    document, = p.screen.documents
    assert p.a.revision_id in document and p.b.revision_id in document and completed[0] not in document
    assert result is True and p.events() == [("link", "user_app", "user_app")]


@pytest.mark.parametrize("fixture", ["state_app", "replacement_app"])
def test_related_mark_then_clear_still_invalidates_owner_gesture(request, fixture):
    p = request.getfixturevalue(fixture)
    state = fixture == "state_app"
    screen, ref = (p.ui, p.ref) if state else (p.screen, p.b)
    completed = []
    with ControlStore(p.control.path) as control:
        def cycle():
            _mark(control, p.space, ref)
            completed.append(control.close_flag(ref.memory_id, "cleared", closed_by="user_app"))

        screen.during = cycle
        result = p.run("withdraw", p.head) if state else p.run()

    assert completed == [True] and screen.closed
    if state:
        assert result == "UNAVAILABLE" and p.ledger._chain() == [p.head, p.first]
    else:
        assert result is False and not p.events()
