# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Deleting a replacement for good leaves only a stop on the source. The owner can still withdraw."""

from uuid import uuid4

import pytest

from bio_ce.handoff_items import record_decision
from bio_ce.native_state import Selection
from bio_ce.project_state import ProjectState, Task
from bio_ce.supersession import Action, Change
from tests.integration.test_native_state import Screen, app  # noqa: F401
from tests.integration.test_retired_source_withdrawal import replace_source
from tests.integration.test_stale_owner_withdrawal import check_redacted


def apply(links, action, source, target=None, previous=None):
    links.apply(Change(uuid4().hex, links.generation, action, (source,), target, previous),
                actor="user_app", confirmed_by="user_app", confirm=lambda _: True)


def cite_both(p, target):
    body = ProjectState(p.space.space_id, (Task("task", "Both choices", "active"),), ())
    for key, ref in (("one", p.ref), ("two", target)):
        body = record_decision(body, key, ref, author="codex", observed="2026-12-01T00:00:00Z")
    with p.store.together():
        return p.ledger.append(p.head, body, author="codex", editor="user_app", confirmed_by="user_app")


@pytest.mark.parametrize("cited", ["source", "both"])
@pytest.mark.parametrize("history", ["linked", "cancelled", "linked-again"])
def test_a_deleted_replacement_does_not_trap_the_approval(app, cited, history):
    p = app
    links, target = replace_source(p)
    head = cite_both(p, target) if cited == "both" else p.head
    if history != "linked":
        apply(links, Action.CANCEL, p.ref, previous=target)
    if history == "linked-again":
        apply(links, Action.REACTIVATE, p.ref)
        apply(links, Action.LINK, p.ref, target)
    before = p.ledger._chain()
    p.store.erase(p.space.curated, [target.memory_id])
    last = p.store._connection.execute(
        "SELECT action FROM replacement_event WHERE src=? ORDER BY seq DESC", (p.ref.memory_id,)).fetchone()
    assert (last and last[0]) == ("reactivate" if history == "linked-again" else None)
    assert p.run("withdraw", head) == "WITHDRAWN"
    assert p.ui.entries[0].action == ("erased" if cited == "both" else "stale")
    new = p.ledger.head()
    assert new.action == "withdraw" and p.ledger._chain() == [new.revision, *before]
    # The source stays stopped. Only a separate owner decision may use it again.
    assert p.store._connection.execute("SELECT usable,dst FROM replacement_current WHERE src=?",
                                       (p.ref.memory_id,)).fetchone()[:] == (0, None)
    check_redacted(p, p.ui)


@pytest.mark.parametrize("damage", [
    "DELETE FROM replacement_event WHERE action='cancel'",
    "UPDATE replacement_event SET src_rev='other' WHERE action='cancel'",
])
def test_a_stop_with_a_surviving_contrary_event_is_still_damage(app, damage):
    p = app
    links, target = replace_source(p)
    apply(links, Action.CANCEL, p.ref, previous=target)
    with p.store.together():
        p.store._connection.execute(damage)
    assert p.run("withdraw", p.head) == "UNAVAILABLE"
    assert not p.ui.confirmations and p.ledger._chain() == [p.head, p.first]
    check_redacted(p, p.ui)


def test_a_change_to_another_archived_space_does_not_end_an_ordinary_review(app):
    p = app
    extra = ProjectState(p.other.space_id, (Task("other", "Other work", "active"),), ())
    from bio_ce.storage.state_ledger import StateLedger

    with p.store.together():
        StateLedger(p.store, p.other.space_id).append(None, extra, author="codex", editor="user_app",
                                                      confirmed_by="user_app")
    p.control.archive_space(p.other.space_id)

    class Busy(Screen):
        def select_space(self, spaces):
            p.control.unarchive_space(p.other.space_id)
            return super().select_space(spaces)

    screen = Busy(p.space.space_id, Selection("withdraw", p.head))
    assert p.run(factory=lambda _: screen) == "WITHDRAWN"
