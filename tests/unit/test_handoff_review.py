# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A synthetic renderer and a separate synthetic user input channel."""

from dataclasses import replace

import pytest

from bio_ce.handoff_review import (
    Gesture, Rendered, confirm_action, project_page, require_complete,
)
from bio_ce.project_state import Item, ProjectState, changes
from bio_ce.state_drafts import Binding, Decision, Review, Ticket, Unavailable


BINDING = Binding("owner", "store", "blue", "client", "chat", "server", "app", 1)
NOTE = Item("note", "failed", "result", "client", "2026-12-01T00:00:00Z", "Line one.\nLine two. ")
KEPT = replace(NOTE, key="kept", body="Unchanged.")
OLD = ProjectState("blue", (), (NOTE, KEPT))
NEW = replace(OLD, items=(KEPT, replace(NOTE, body="한" * 510 + "e\u0301")))
REVIEW = Review(Ticket(), BINDING, "v1", NEW, changes(OLD, NEW), 2, 901.0)


class Surface:
    def render(self, page):
        self.rows = page.plain_text()
        return Rendered(page, page.payload, True)


class Input:
    def take(self, rendered):
        return Gesture(rendered, Decision.APPROVE)

    def discard(self, page):
        pass


def page():
    return project_page(REVIEW, OLD, 900.0)


def test_present_both_full_snapshots_without_executable_markup_or_normalization():
    p = page()
    renderer = Surface()
    shown = require_complete(p, renderer.render(p))
    assert shown.page is p and p.generation == 2 and p.deadline == 900
    assert p.base_revision == "v1" and p.space == "blue" and p.diff == REVIEW.diff
    assert p.before == OLD and p.proposed == NEW
    assert p.payload == NEW.encode() and "e\u0301".encode() in p.payload
    assert OLD.encode().decode() in renderer.rows and NEW.encode().decode() in renderer.rows
    assert "Unchanged." in renderer.rows and "Line two. " in renderer.rows
    assert "\\u0301" in renderer.rows
    assert not hasattr(p, "approve") and not hasattr(p, "ticket")
    assert "Unchanged." not in repr(p) + repr(shown)
    assert confirm_action(shown, Input().take(shown)) is Decision.APPROVE


def test_empty_base_on_first_create_and_deleted_items_on_update_are_explicit():
    fresh = replace(REVIEW, base_revision=None, diff=changes(None, NEW))
    assert project_page(fresh, None, 900).before is None
    removed = replace(NEW, items=(KEPT,))
    updated = project_page(replace(REVIEW, proposed=removed, diff=changes(OLD, removed)), OLD, 900)
    assert any(c.key == "note" and c.after is None for c in updated.diff)
    assert "Line two." in updated.plain_text()


def test_a_copy_or_incomplete_render_cannot_confirm_even_identical_bytes():
    p = page()
    shown = Surface().render(p)
    for value in (True, None, p, replace(shown, page=replace(p)),
                  replace(shown, payload=bytearray(p.payload)), replace(shown, payload=p.payload[:-1]),
                  replace(shown, complete=1), replace(shown, complete=False)):
        with pytest.raises(Unavailable):
            require_complete(p, value)
    for value in (True, None, "approve", Decision.APPROVE, Gesture(replace(shown), Decision.APPROVE),
                  Gesture(shown, True), Gesture(shown, "approve")):
        with pytest.raises(Unavailable):
            confirm_action(shown, value)
    assert confirm_action(shown, Gesture(shown, Decision.REJECT)) is Decision.REJECT


def test_substituted_base_diff_or_deadline_is_rejected():
    for wrong, prior, deadline in (
        (REVIEW, None, 900),
        (replace(REVIEW, diff=()), OLD, 900),
        (replace(REVIEW, binding=replace(BINDING, space="red")), OLD, 900),
        (REVIEW, OLD, 902),
        (REVIEW, OLD, float("nan")),
    ):
        with pytest.raises(Unavailable):
            project_page(wrong, prior, deadline)
