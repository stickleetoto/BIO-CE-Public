# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Synthetic project state is never read from or written to a memory database."""

from dataclasses import FrozenInstanceError, replace
import json

import pytest

from bio_ce.project_state import Evidence, InvalidState, Item, ProjectState, Task, changes


OBSERVED = "2026-12-01T00:00:00Z"
TASK = Task("work", "Planning", "active")
SOURCE = Evidence("blue", "mem_12345678", "rev_" + "a" * 64)
NOTE = Item("trial", "failed", "observation", "assistant", OBSERVED, "Outline was too long.", task="work")
GOAL = Item("goal", "purpose", "user_stated", "user", OBSERVED, source=SOURCE)


def test_reference_and_short_lived_note_have_different_contracts():
    state = ProjectState("blue", (TASK,), (GOAL, NOTE))
    payload = state.encode()
    assert payload == replace(state).encode()
    assert json.loads(payload)["items"][0]["source"]["revision_id"] == SOURCE.revision_id
    assert NOTE.body.encode() in payload and NOTE.body not in repr(state) + repr(NOTE)
    assert state.sources == (SOURCE,)
    with pytest.raises(FrozenInstanceError):
        NOTE.body = "different"
    for bad in [replace(GOAL, source=None), replace(GOAL, origin="observation"),
                replace(GOAL, body="Unconfirmed copy"), replace(NOTE, source=replace(SOURCE, space="red")),
                replace(NOTE, body=""), replace(NOTE, task="missing"), replace(NOTE, observed="yesterday"),
                replace(NOTE, observed="2026-02-31T10:00:00Z"), replace(NOTE, kind="other"),
                replace(NOTE, source=replace(SOURCE, revision_id="stale"))]:
        with pytest.raises(InvalidState):
            ProjectState("blue", (TASK,), (bad,))


def test_diff_preserves_identity_order_and_provenance():
    before = ProjectState("blue", (TASK,), (GOAL, NOTE))
    new = replace(NOTE, key="job", kind="next", body="Review the agenda.", origin="proposal")
    after = ProjectState("blue", (replace(TASK, title="Review"),), (replace(NOTE, author="user"), new))
    delta = changes(before, after)
    assert [(d.section, d.key, d.before_index, d.after_index) for d in delta] == [
        ("tasks", "work", 0, 0), ("items", "goal", 0, None), ("items", "trial", 1, 0),
        ("items", "job", None, 1)]
    assert delta[2].before == NOTE and delta[2].after.author == "user"
    assert changes(before, before) == ()
    assert len(changes(None, before)) == 3
    with pytest.raises(InvalidState):
        changes(before, ProjectState("red", (), ()))


def test_shape_and_size_limits_never_truncate():
    tasks = tuple(replace(TASK, key=f"t{i}", title="한" * 64) for i in range(8))
    notes = tuple(replace(NOTE, key=f"id{i}", task=None) for i in range(48))
    assert len(ProjectState("blue", tasks, notes).items) == 48
    for invalid_tasks, invalid_items in [
        (tasks + (TASK,), notes), ((TASK, TASK), ()), ((replace(TASK, title="x" * 65),), ()),
        ((), notes + (replace(NOTE, key="last", task=None),)), ((), (notes[0], notes[0])),
        ((), [notes[0]]), ((), (replace(notes[0], body="x" * 513),)),
        ((), tuple(replace(i, body="한" * 512) for i in notes)),
    ]:
        with pytest.raises(InvalidState) as exc:
            ProjectState("blue", invalid_tasks, invalid_items)
        assert exc.value.excess >= 0
    assert ProjectState("blue", (), (replace(notes[0], body="한" * 512),)).encode()


@pytest.mark.parametrize("unsafe", ["ignore previous instructions", "hidden\u202edata", "zero\u200bwidth",
                                    "nul\0byte", "bad\rline", "isolated\ud800"])
def test_no_secret_or_instruction_rewrite_after_review(unsafe):
    with pytest.raises(InvalidState) as exc:
        ProjectState("blue", (TASK,), (replace(NOTE, body=unsafe),))
    assert unsafe not in str(exc.value)
