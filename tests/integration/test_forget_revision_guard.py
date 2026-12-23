# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A native delete decision applies only to the memory the person actually saw."""

import pytest

from bio_ce.core.models import SourceProvenance
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from .test_forget_state_warning import install, owner
from .test_handoff_restore import live  # noqa: F401


SOURCE = SourceProvenance("user-entered", "synthetic-delete-race")


def intents(control):
    return tuple(tuple(row) for row in control._connection.execute(
        "SELECT * FROM curation_items WHERE action='discard' ORDER BY item_id"))


@pytest.mark.parametrize("active", [False, True], ids=["off", "on"])
@pytest.mark.parametrize("change", ["revise", "move", "retract", "restore", "retract-restore"])
def test_delete_consent_is_bound_to_scope_and_revision_even_without_state_refs(live, monkeypatch, active, change):
    p = live
    if active:
        install(p)
    bridge = owner(p, active, monkeypatch)
    scope = p.app.scope
    key, original = p.a.memory_id, p.a.revision_id
    if change == "restore":
        withdrawn = p.app.retract(p.app.read(key), control=p.control)
    if change == "move":
        destination = p.control.create_space("Other synthetic space").curated
    before = intents(p.control)
    committed = []

    def meanwhile(*_):
        with SQLiteMemoryStore(p.path) as peer:
            if change == "revise":
                # Same title and ID. The new content was never part of the confirmation.
                peer.revise(scope, key, expected_revision_id=original, title="Original",
                            content="New synthetic text after the prompt", source=SOURCE)
            elif change == "move":
                assert peer.move(scope, destination, [key]) == 1
            else:
                gone = withdrawn if change == "restore" else peer.retract(
                    scope, key, expected_revision_id=original, source=SOURCE)
                if change != "retract":
                    peer.restore_retracted(scope, key, expected_revision_id=gone.revision_id,
                                           target_revision_id=original, source=SOURCE)
            committed.append(peer.timeline(key))
        return True

    p.ask.side_effect = meanwhile
    answer = bridge.forget("general", key)
    p.ask.assert_called_once()
    changed, = committed
    assert changed[0] == (destination if change == "move" else scope)
    assert (changed[2] == original) == (change == "move")
    assert not answer["ok"] and "New synthetic text" not in str(answer)
    assert intents(p.control) == before
    assert p.app._store.timeline(key) == changed
    assert p.app.read(p.b.memory_id).revision_id == p.b.revision_id


@pytest.mark.parametrize("active", [False, True], ids=["off", "on"])
def test_unchanged_retracted_memory_can_still_be_forgotten(live, monkeypatch, active):
    p = live
    if active:
        install(p)
    bridge = owner(p, active, monkeypatch)
    key = p.a.memory_id
    withdrawn = p.app.retract(p.app.read(key), control=p.control)
    entry, = p.app.retracted()
    assert entry.last.revision_id == p.a.revision_id != withdrawn.revision_id
    assert p.app._store.timeline(key)[2] == withdrawn.revision_id
    p.ask.return_value = True
    answer = bridge.forget("general", key)
    p.ask.assert_called_once()
    assert "Original" in p.ask.call_args.args[1] and answer["ok"]
    assert p.app._store.location(key) is None
    assert not p.app._store._connection.execute("SELECT 1 FROM revisions WHERE memory_id=?", (key,)).fetchone()
    assert p.app.read(p.b.memory_id).revision_id == p.b.revision_id
