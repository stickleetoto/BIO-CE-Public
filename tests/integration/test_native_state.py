# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Synthetic native controls and real state history. Never start a desktop or webview."""

from types import SimpleNamespace

import pytest

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import SourceProvenance
from bio_ce.handoff_items import record_decision
from bio_ce.project_state import Evidence, ProjectState, Task
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from bio_ce.storage.state_ledger import StateLedger
from bio_ce.webview.bridge import Bridge
from bio_ce.webview.rules import JS_API


SOURCE = SourceProvenance("user-entered", "synthetic")
PRIVATE = "Approved synthetic task"


class Screen:
    def __init__(self, space, choice=None):
        self.space, self.choice = space, choice
        self.spaces, self.entries, self.confirmations = [], [], []
        self.closed = self.interrupted = False
        self.text = None
        self.answer = True
        self.during = lambda: None
        self.on_read = lambda: None

    def select_space(self, spaces):
        self.spaces = list(spaces)
        return self.space

    def choose(self, entries):
        self.entries = list(entries)
        return self.choice

    def confirm(self, action, document):
        self.confirmations.append((action, document))
        self.text = document
        self.during()
        return self.answer

    def read(self):
        self.on_read()
        return self.text

    def active(self):
        return not self.closed and not self.interrupted

    def close(self):
        self.closed = True
        self.text = None


@pytest.fixture
def app(tmp_path):
    from bio_ce.native_state import Selection, run_state_review

    path = tmp_path / "memories.sqlite3"
    with SQLiteMemoryStore(path) as store, ControlStore(control_database_for(path)) as control:
        ensure_schema(store, initialize=True)
        space, other = control.create_space("Atlas"), control.create_space("Other")
        row = store.add(space.curated, title="Decision", content="Use the local format.", source=SOURCE)
        ref = Evidence(space.space_id, row.memory_id, row.revision_id)
        owner = SimpleNamespace(InvokeRequired=False, IsDisposed=False, IsHandleCreated=True)
        ledger = StateLedger(store, space.space_id)

        def append(base, title):
            body = ProjectState(space.space_id, (Task("task", title, "active"),), ())
            state = record_decision(body, "decision", ref, author="codex", observed="2026-12-01T00:00:00Z")
            with store.together():
                return ledger.append(base, state, author="codex", editor="user_app", confirmed_by="user_app")

        first = append(None, PRIVATE + " before")
        head = append(first, PRIVATE + " current")
        ui = Screen(space.space_id)
        p = SimpleNamespace(store=store, control=control, owner=owner, ledger=ledger, space=space, other=other,
                            ref=ref, first=first, head=head, ui=ui, trusted=True, append=append, now=10.0)

        def run(action=None, revision=None, **overrides):
            if action:
                ui.choice = Selection(action, revision or head)
            options = dict(enabled=True, trusted=lambda: p.trusted, clock=lambda: p.now, factory=lambda window: ui)
            return run_state_review(owner, store, control, **{**options, **overrides})

        p.run = run
        yield p


def test_no_javascript_entry_or_default_enablement(app):
    from bio_ce.native_state import run_state_review

    names = set(JS_API) | set(vars(Bridge))
    assert not any("state_review" in name or "project_state" in name or "state_history" in name for name in names)
    assert run_state_review(app.owner, app.store, app.control) == "UNAVAILABLE"
    assert app.run(enabled=False) == "UNAVAILABLE"
    assert app.run(trusted=lambda: False) == "UNAVAILABLE"
    app.owner.InvokeRequired = True
    assert app.run() == "UNAVAILABLE"
    assert not app.ui.spaces and not app.ui.entries


def test_view_only_distinguishes_prior_and_current_without_confirmation_or_writes(app):
    count = app.store._connection.total_changes
    assert app.run() == "CLOSED"
    assert [(e.revision, e.current) for e in app.ui.entries] == [(app.head, True), (app.first, False)]
    for entry in app.ui.entries:
        assert entry.action == "approve"
        assert entry.revision in entry.document and "codex" in entry.document
        assert app.ref.revision_id in entry.document and app.ref.memory_id in entry.document
        assert PRIVATE + (" current" if entry.current else " before") in entry.document
    assert app.ui.closed and not app.ui.confirmations and app.store._connection.total_changes == count


def test_withdrawal_appends_a_head_and_restore_needs_a_new_decision(app):
    transactions = []
    app.ui.during = lambda: transactions.append(
        (app.control._connection.in_transaction, app.store._connection.in_transaction))
    assert app.run("withdraw") == "WITHDRAWN"
    assert transactions == [(False, False)] and app.ui.closed
    action, document = app.ui.confirmations[0]
    assert action == "withdraw" and app.head in document and app.space.display_name in document
    withdrawn = app.ledger.head()
    assert withdrawn.parent == app.head and withdrawn.state is None and withdrawn.action == "withdraw"
    ui = Screen(app.space.space_id)
    from bio_ce.native_state import Selection
    ui.choice = Selection("restore", app.first)
    assert app.run(factory=lambda owner: ui) == "RESTORED"
    assert ui.closed and len(ui.confirmations) == 1
    action, document = ui.confirmations[0]
    assert action == "restore" and app.first in document and withdrawn.revision in document
    assert PRIVATE + " before" in document
    restored = app.ledger.head()
    assert restored.action == "restore" and restored.parent == withdrawn.revision
    assert restored.restored_from == app.first and restored.state == app.ledger.revision(app.first).state


@pytest.mark.parametrize("case", ["no", "truthy", "close", "lost", "tamper", "disposed", "expired",
                                  "archive", "flag", "move", "changed", "exception", "late_lock"])
def test_recheck_the_exact_view_and_session_at_final_action(app, case):
    events = []

    def interrupt():
        events.append(case)
        if case == "no":
            app.ui.answer = False
        elif case == "truthy":
            app.ui.answer = 1
        elif case == "close":
            app.ui.interrupted = True
        elif case == "lost":
            app.trusted = False
        elif case == "tamper":
            app.ui.text += " "
        elif case == "disposed":
            app.owner.IsDisposed = True
        elif case == "expired":
            app.now += 900
        elif case == "archive":
            app.control.archive_space(app.space.space_id)
        elif case == "flag":
            app.control.flag_wrong(app.ref.memory_id, app.ref.revision_id, project=app.space.project,
                                   namespace=app.space.curated.namespace)
        elif case == "move":
            app.store.move(app.space.curated, app.other.curated, [app.ref.memory_id])
        elif case == "changed":
            app.winner = app.append(app.head, "Concurrent owner change")
        elif case == "exception":
            raise ValueError("synthetic private detail")
        else:
            app.ui.on_read = lambda: setattr(app.ui, "interrupted", True)

    app.ui.during = interrupt
    assert app.run("withdraw") in ("CLOSED", "UNAVAILABLE")
    assert events == [case] and app.ui.closed and app.ui.text is None
    assert app.ledger._chain() == ([app.winner, app.head, app.first] if case == "changed" else [app.head, app.first])


@pytest.mark.parametrize("action", ["erase", "withdraw", "restore", "approve"])
def test_old_revision_cannot_be_used_as_the_current_target_or_silently_restored(app, action):
    assert app.run(action, app.first) == "UNAVAILABLE"
    assert app.ledger.head().revision == app.head and not app.ui.confirmations


@pytest.mark.parametrize("change", ["move_back", "erase", "flag", "edit"])
def test_unavailable_evidence_is_not_displayed_or_restored(app, change):
    with app.store.together():
        withdrawn = app.ledger.withdraw(app.head)
    key = app.ref.memory_id
    if change == "move_back":
        app.store.move(app.space.curated, app.other.curated, [key])
        app.store.move(app.other.curated, app.space.curated, [key])
    elif change == "erase":
        app.store.erase(app.space.curated, [key])
    elif change == "flag":
        app.control.flag_wrong(key, app.ref.revision_id, project=app.space.project,
                               namespace=app.space.curated.namespace)
    else:
        app.store.revise(app.space.curated, key, expected_revision_id=app.ref.revision_id,
                         title="Changed", content="An updated decision.", source=SOURCE)
    assert app.run("restore", app.first) == "UNAVAILABLE"
    assert all(PRIVATE not in (entry.document or "") for entry in app.ui.entries)
    assert not app.ui.confirmations and app.ledger.head().revision == withdrawn


@pytest.mark.parametrize("impaired", [False, True])
@pytest.mark.parametrize("checkpoint", [False, True])
def test_erase_clears_all_state_history_and_reports_pending_wal_cleanup(app, monkeypatch, impaired, checkpoint):
    if impaired:
        app.store.erase(app.space.curated, [app.ref.memory_id])
    observed = []

    def fold(*, wait=True):
        observed.append(app.ledger._chain())
        return checkpoint

    monkeypatch.setattr(app.store, "checkpoint", fold)
    assert app.run("erase") == ("ERASED" if checkpoint else "CHECKPOINT_PENDING")
    assert observed == [[]] and app.ui.closed
    action, document = app.ui.confirmations[0]
    assert action == "erase" and app.space.display_name in document and app.head in document
    if impaired:
        assert PRIVATE not in document and all(PRIVATE not in (e.document or "") for e in app.ui.entries)
    for table in ("state_part", "state_revision", "state_head"):
        assert app.store._connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    assert app.store.count_current(app.space.curated) == int(not impaired)


def test_erase_confirmation_cannot_delete_a_later_approval(app):
    app.ui.during = lambda: app.append(app.head, "Newer owner change")
    assert app.run("erase") == "UNAVAILABLE"
    assert app.ledger.head().parent == app.head and len(app.ledger._chain()) == 3


def test_archived_space_is_not_selectable_or_disclosed(app):
    app.control.archive_space(app.space.space_id)
    assert app.run("erase") == "UNAVAILABLE"
    assert app.space.space_id not in {key for key, _ in app.ui.spaces}
    assert not app.ui.entries and not app.ui.confirmations and app.ledger.head().revision == app.head
