# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Important changes stay visible without adding notices to the approved bytes."""

from dataclasses import replace
import json

import pytest

from bio_ce.handoff_review import project_page
from bio_ce.project_state import Evidence, InvalidState, Item, ProjectState, Task, changes
from bio_ce.state_drafts import Binding, Review, Ticket


ORIGIN = Binding("owner", "store", "blue", "client", "session", "worker", "app", 2)
WHEN = "2026-12-01T00:00:00Z"
REF = Evidence("blue", "mem_12345678", "rev_" + "a" * 64)
GOAL = Item("goal", "purpose", "user_stated", "person", WHEN, source=REF)
NOTE = Item("trial", "failed", "result", "agent", WHEN, "Retry timed out.")
TASK = Task("triage", "Review", "active")


def page(old, new):
    review = Review(Ticket(), ORIGIN, "base", new, changes(old, new), 1, 800)
    return project_page(review, old, 800)


def test_long_lived_constraint_requires_a_same_space_user_reference():
    limit = replace(GOAL, key="limit", kind="constraint")
    proposal = ProjectState("blue", (), (limit,))
    assert proposal.sources == (REF,)
    for invalid in (replace(limit, source=None), replace(limit, source=replace(REF, space="red")),
                    replace(limit, origin="proposal"), replace(limit, body="Unchecked rule.")):
        with pytest.raises(InvalidState):
            ProjectState("blue", (), (invalid,))
    display = page(ProjectState("blue", (), ()), proposal)
    assert display.attention() == (("items", "limit", ("constraint",)),)


def test_deletions_and_changes_of_kind_or_origin_do_not_hide_the_previous_warning():
    previous = replace(NOTE, origin="assessment", kind="open")
    old = ProjectState("blue", (TASK,), (GOAL, previous))
    decision = replace(GOAL, key="choice", kind="decision", origin="user_confirmed")
    proposal = replace(previous, origin="proposal", kind="next")
    current = ProjectState("blue", (), (proposal, decision))
    display = page(old, current)
    assert display.attention() == (
        ("tasks", "triage", ("deletion",)),
        ("items", "goal", ("deletion", "purpose")),
        ("items", "trial", ("assessment", "proposal")),
        ("items", "choice", ("decision",)),
    )
    assert display.payload == current.encode()
    assert "attention" not in json.loads(display.payload)
    assert page(current, current).attention() == ()


def test_markup_looking_text_stays_inspectable_without_active_delimiters():
    old = ProjectState("blue", (), (NOTE,))
    body = "The literal <script>sample()</script> & <b>markup</b> was recorded."
    current = replace(old, items=(replace(NOTE, body=body),))
    display = page(old, current)
    text = display.plain_text()
    assert "<" not in text and ">" not in text and "&" not in text
    lines = text.split("\n")
    assert json.loads(lines[lines.index("After") + 1])["items"][0]["body"] == body
    assert display.payload == current.encode()
