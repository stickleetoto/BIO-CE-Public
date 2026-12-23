# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Synthetic native gestures, real owner storage. No browser or Windows Forms runtime."""

from contextlib import ExitStack
from dataclasses import replace
from types import SimpleNamespace

import pytest

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import SourceProvenance
from bio_ce.native_replacements import Approval, Selection, run_replacement_review
from bio_ce.project_state import Evidence
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.replacement_store import ReplacementStore
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from bio_ce.supersession import Action, RankStatus, Rights
from bio_ce.webview.bridge import Bridge
from bio_ce.webview.rules import JS_API


USER = SourceProvenance("user-entered", "synthetic")
BODY = 'First line\n"Second" <plain> \u3164\ufe0f'


class Screen:
    def __init__(self, selection):
        self.selection = selection
        self.interrupted = False
        self.closed = False
        self.shown = []
        self.documents = []
        self.during = lambda: None
        self.respond = lambda text: Approval(text)

    def choose(self, entries):
        self.shown.extend(entries)
        return self.selection

    def review(self, document):
        self.documents.append(document)
        self.during()
        return self.respond(document)

    def close(self):
        self.closed = True


@pytest.fixture
def app(tmp_path):
    path = tmp_path / "memories.sqlite3"
    with ExitStack() as stack:
        store = stack.enter_context(SQLiteMemoryStore(path))
        control = stack.enter_context(ControlStore(control_database_for(path)))
        ensure_schema(store, initialize=True)
        space = control.create_space("Juniper")
        other = control.create_space("Oak")

        def add(title, target=space, **options):
            row = store.add(target.curated, title=title, content=BODY, source=USER, **options)
            return Evidence(target.space_id, row.memory_id, row.revision_id)

        a, b, c = add("Old choice"), add("New choice"), add("Another choice")
        owner = SimpleNamespace(IsDisposed=False, IsHandleCreated=True, InvokeRequired=False)
        screen = Screen(Selection(Action.LINK, (a,), b))
        state = SimpleNamespace(store=store, control=control, owner=owner, screen=screen, add=add,
                                space=space, other=other, a=a, b=b, c=c, trusted=True, now=10.0)

        def run(ui=None, **override):
            options = dict(enabled=True, trusted=lambda: state.trusted, clock=lambda: state.now,
                           factory=lambda owner: ui or screen)
            return run_replacement_review(owner, store, control, **{**options, **override})

        state.run = run
        state.events = lambda: [tuple(row) for row in store._connection.execute(
            "SELECT action,actor,confirmed_by FROM replacement_event ORDER BY seq")]
        yield state


def test_no_owner_command_or_approval_can_be_dispatched_by_the_page(app):
    names = set(JS_API) | set(vars(Bridge))
    assert not any("replacement" in name or "relationship" in name for name in names)
    assert not run_replacement_review(app.owner, app.store, app.control)
    assert not app.run(enabled=False)
    assert not app.run(trusted=lambda: False)
    app.owner.InvokeRequired = True
    assert not app.run()
    assert not app.screen.shown and not app.events()


def test_exact_owner_review_shows_id_revision_raw_and_escaped_data_before_one_commit(app):
    transactions = []
    app.screen.during = lambda: transactions.append(
        (app.control._connection.in_transaction, app.store._connection.in_transaction))
    assert app.run() is True
    assert transactions == [(False, False)] and app.screen.closed
    text, = app.screen.documents
    for part in ("Juniper", app.space.space_id, "Old choice", "New choice", app.a.memory_id, app.b.memory_id,
                 app.a.revision_id, app.b.revision_id, BODY, "\\u3164", "\\ufe0f", "link"):
        assert part in text
    assert "Another choice" not in text
    assert app.events() == [("link", "user_app", "user_app")]


@pytest.mark.parametrize("reason", ["cancel", "bool", "dict", "changed_text", "interrupt", "timeout",
                                    "closed", "untrusted", "edit", "retract", "move_back", "archive_back", "flag"])
def test_stale_gesture_or_changed_authority_never_approves_the_old_display(app, reason):
    def during():
        if reason == "interrupt":
            app.screen.interrupted = True
        elif reason == "timeout":
            app.now += 901
        elif reason == "closed":
            app.owner.IsDisposed = True
        elif reason == "untrusted":
            app.trusted = False
        elif reason == "edit":
            app.store.revise(app.space.curated, app.b.memory_id, expected_revision_id=app.b.revision_id,
                             title="Rewritten", content="Fresh", source=USER)
        elif reason == "retract":
            app.store.retract(app.space.curated, app.b.memory_id, expected_revision_id=app.b.revision_id,
                              source=USER)
        elif reason == "move_back":
            app.store.move(app.space.curated, app.other.curated, [app.b.memory_id])
            app.store.move(app.other.curated, app.space.curated, [app.b.memory_id])
        elif reason == "archive_back":
            app.control.archive_space(app.space.space_id)
            app.control.unarchive_space(app.space.space_id)
        elif reason == "flag":
            scope = app.space.curated
            app.control.flag_wrong(app.b.memory_id, app.b.revision_id, project=scope.project, namespace=scope.namespace)

    app.screen.during = during
    app.screen.respond = lambda text: {"cancel": None, "bool": True, "dict": {"approved": True},
                                       "changed_text": Approval(text[:-1])}.get(reason, Approval(text))
    assert app.run() is False
    assert len(app.screen.documents) == 1 and app.screen.closed and app.events() == []


@pytest.mark.parametrize("reason", ["wrong_space", "wrong_revision", "expired", "flag", "archived", "cross"])
def test_no_review_of_hidden_or_forged_targets(app, reason):
    target = app.b
    if reason == "wrong_space":
        target = replace(target, space=app.other.space_id)
    elif reason == "wrong_revision":
        target = replace(target, revision_id=app.c.revision_id)
    elif reason == "expired":
        target = app.add("Expired", valid_until="2000-01-01T00:00:00Z")
    elif reason == "flag":
        scope = app.space.curated
        app.control.flag_wrong(target.memory_id, target.revision_id, project=scope.project, namespace=scope.namespace)
    elif reason == "archived":
        app.control.archive_space(app.space.space_id)
    else:
        target = app.add("Other", app.other)
    app.screen.selection = Selection(Action.LINK, (app.a,), target)
    assert not app.run() and not app.screen.documents and not app.events()
    if reason in ("expired", "flag", "archived"):
        assert target not in [entry.ref for entry in app.screen.shown]


def test_reentrant_owner_dialog_and_prior_display_cannot_approve_a_new_selection(app):
    nested = Screen(Selection(Action.LINK, (app.a,), app.c))
    attempts = []
    app.screen.during = lambda: attempts.append(app.run(nested))
    app.screen.respond = lambda _: None
    assert not app.run()
    assert attempts == [False] and not nested.shown
    nested.respond = lambda _: Approval(app.screen.documents[0])
    assert not app.run(nested)
    assert len(nested.documents) == 1 and not app.events()


def test_owner_actions_reenter_after_edit_then_repair_replace_cancel_and_reactivate(app):
    assert app.run()
    updated = app.store.revise(app.space.curated, app.b.memory_id, expected_revision_id=app.b.revision_id,
                               title="Reviewed second version", content="Revised", source=USER)
    b2 = replace(app.b, revision_id=updated.revision_id)
    with SQLiteMemoryStore(app.store.path, read_only=True) as reopened:
        refs = frozenset((app.a, b2, app.c))
        links = ReplacementStore(reopened, lambda: Rights(0, refs, refs),
                                 scope_of=lambda key: app.control.space(key).curated)
        stale = links.rank_checked([(app.a, 1)])
        assert stale.status is RankStatus.COMPLETE and stale.rows == ()
        assert links.current(b2) == b2
        assert app.run(Screen(Selection(Action.RECONFIRM, (app.a,), b2)))
        assert links.rank_checked([(app.a, 1)]).rows == (b2,)
        assert app.run(Screen(Selection(Action.REPLACE, (app.a,), app.c, b2)))
        assert links.rank_checked([(app.a, 1)]).rows == (app.c,)
        assert app.run(Screen(Selection(Action.CANCEL, (app.a,), previous=app.c)))
        assert links.current(app.a) is None
        assert not app.run(Screen(Selection(Action.RECONFIRM, (app.a,), b2)))
        assert app.run(Screen(Selection(Action.REACTIVATE, (app.a,))))
        assert links.current(app.a) == app.a
    assert [event[0] for event in app.events()] == ["link", "reconfirm", "cancel", "link", "cancel", "reactivate"]
