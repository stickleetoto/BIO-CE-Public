# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""An archived space keeps one owner action, a content-free withdrawal. It never reopens anything."""

import asyncio
from types import SimpleNamespace

import pytest

from bio_ce import native_state
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.mcp_server import create_mcp_server
from bio_ce.native_state import Selection, run_state_review
from bio_ce.project_state import ProjectState, Task
from bio_ce.state_drafts import Unavailable
from bio_ce.storage.project_session import ProjectReader
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from bio_ce.storage.state_ledger import StateLedger
from tests.integration.test_native_state import SOURCE, Screen, app  # noqa: F401
from tests.integration.test_project_authority import decision, display
from tests.integration.test_project_session import project  # noqa: F401
from tests.integration.test_stale_owner_withdrawal import change_source, check_redacted

# Without the feature the answer is just an unknown object, so these tests fail by behaviour.
ARCHIVED = getattr(native_state, "ARCHIVED", object())
CHANGES = ["revise", "moved", "round-trip", "retract", "mark", "erase"]


class Steps(Screen):
    """Scripted answers, one per space list, with a hook before each answer returns."""

    offer_archived = None
    space_title = "Project"

    def __init__(self, *answers, choice=None, at=None, during=lambda: None):
        super().__init__(None, choice)
        self.answers, self.lists, self.offers, self.titles = list(answers), [], [], []
        self.at, self.act = at, during
        self.during = lambda: self.reach("confirm")

    def reach(self, step):
        if step == self.at:
            self.act()

    def select_space(self, spaces):
        self.lists.append(list(spaces))
        self.offers.append(self.offer_archived)
        self.titles.append(self.space_title)
        self.reach(("first", "second")[len(self.lists) - 1])
        return self.answers.pop(0)

    def choose(self, entries):
        super().choose(entries)
        self.reach("choose")
        return self.choice


def review(p, action=None, revision=None, answers=None, **script):
    """The real owner review of the archived space, from the first list."""
    choice = Selection(action, revision or p.head) if action else None
    ui = Steps(*(answers or (ARCHIVED, p.space.space_id)), choice=choice, **script)
    return p.run(factory=lambda _: ui), ui


def facts(p):
    sid = p.space.space_id
    return p.control.space(sid), native_state._space_epoch(p.control, sid), p.store._connection.execute(
        "SELECT rev,parent,action FROM state_revision ORDER BY rev").fetchall()


def change(p, kind):
    if kind == "erase":
        p.store.erase(p.space.curated, [p.ref.memory_id])
    elif kind is not None:
        change_source(p, kind)


def approve(p, name, *, withdraw=False):
    space = p.control.create_space(name)
    ledger = StateLedger(p.store, space.space_id)
    with p.store.together():
        rev = ledger.append(None, ProjectState(space.space_id, (Task("t", "Synthetic", "active"),), ()),
                            author="codex", editor="user_app", confirmed_by="user_app")
        if withdraw:
            ledger.withdraw(rev)
    return space


def test_archived_spaces_are_listed_only_in_an_explicit_second_step(app):
    p = app
    _, ui = review(p, answers=[None])
    assert ui.offers == [False]
    second, done = approve(p, "Second shelf"), approve(p, "Settled shelf", withdraw=True)
    empty = p.control.create_space("Empty shelf")
    for space in (done, empty):
        p.control.archive_space(space.space_id)
    _, ui = review(p, answers=[None])
    assert ui.offers == [False]
    p.control.archive_space(p.space.space_id)
    p.control.archive_space(second.space_id)
    before = p.store._connection.total_changes, p.control._connection.total_changes
    outcome, ui = review(p, answers=[ARCHIVED, None])
    assert outcome == "CLOSED" and ui.closed and not ui.entries and ui.offers == [True, False]
    assert ui.titles == ["Project", "Archived spaces / 보관한 공간"]
    assert (p.store._connection.total_changes, p.control._connection.total_changes) == before
    first, shelf = map(dict, ui.lists)
    assert p.other.space_id in first
    for space in (p.space, second, done, empty):
        assert space.space_id not in first and space.display_name not in first.values()
    assert shelf == {s.space_id: s.display_name for s in (p.space, second)}
    # A settled space leaves the list. Another approval keeps the offer.
    assert review(p, "withdraw")[0] == "WITHDRAWN"
    _, ui = review(p, answers=[ARCHIVED, None])
    assert dict(ui.lists[1]) == {second.space_id: second.display_name}


@pytest.mark.parametrize("case", ["nothing-offered", "active-second", "archived-first", "twice", "settled"])
def test_an_answer_that_was_not_offered_is_refused(app, case):
    p = app
    settled = approve(p, "Settled shelf", withdraw=True)
    p.control.archive_space(settled.space_id)
    if case != "nothing-offered":
        p.control.archive_space(p.space.space_id)
    answers = {"nothing-offered": [ARCHIVED, settled.space_id], "active-second": [ARCHIVED, p.other.space_id],
               "archived-first": [p.space.space_id], "twice": [ARCHIVED, ARCHIVED],
               "settled": [ARCHIVED, settled.space_id]}[case]
    before = facts(p)
    outcome, ui = review(p, "withdraw", answers=answers)
    assert outcome == "UNAVAILABLE" and ui.closed and facts(p) == before
    assert not ui.entries and not ui.confirmations
    assert len(ui.lists) == (1 if case in ("nothing-offered", "archived-first") else 2)


@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("kind", [None, *CHANGES])
@pytest.mark.parametrize("restored", [False, True], ids=["approval", "restoration"])
def test_withdrawal_keeps_the_archive_and_discloses_nothing(app, kind, when, restored):
    p = app
    if restored:
        with p.store.together():
            p.head = p.ledger.restore(p.ledger.withdraw(p.head), p.first)
    if when == "before":
        change(p, kind)
    p.control.archive_space(p.space.space_id)
    if when == "after":
        change(p, kind)
    space, epoch, _ = facts(p)
    chain = p.ledger._chain()
    outcome, ui = review(p, "withdraw")
    assert outcome == "WITHDRAWN" and ui.closed and ui.text is None
    assert facts(p)[:2] == (space, epoch) and space.archived_at is not None and epoch
    head, *history = ui.entries
    assert head.current and head.action == "archived" and p.head in head.document and not head.read_only
    assert "보관한 공간" in head.document and [e.revision for e in ui.entries] == chain
    assert all(e.read_only and e.action == "archived" for e in history)
    (action, document), = ui.confirmations
    assert action == "withdraw" and p.head in document and "보관 상태로" in document
    assert "완전히 삭제한 개정은 복구할 수 없습니다" in document
    check_redacted(p, ui)
    new = p.ledger.head()
    assert new.action == "withdraw" and new.parent == p.head and new.state is None
    assert p.ledger._chain() == [new.revision, *chain]


def menu(entries):
    """The actual menu's enablement, without creating a WinForms window."""
    enabled = {}

    class Menu:
        def _dialog(self, title, labels, document, actions, *, allowed):
            for i in range(len(labels)):
                enabled[i] = [actions[n][1](i).action for n in range(len(actions)) if allowed(i, n)]

    native_state._Forms.choose(Menu(), entries)
    return enabled


@pytest.mark.parametrize("kind", [None, "revise", "erase"])
def test_no_other_action_exists_in_an_archived_space(app, kind):
    p = app
    change(p, kind)
    p.control.archive_space(p.space.space_id)
    before = facts(p)
    for action, revision in (("erase", p.head), ("erase", p.first), ("restore", p.head),
                             ("restore", p.first), ("withdraw", p.first)):
        outcome, ui = review(p, action, revision)
        assert outcome == "UNAVAILABLE" and not ui.confirmations and facts(p) == before
        check_redacted(p, ui)
        assert ui.entries and menu(ui.entries) == {0: ["withdraw"], 1: []}

    def withdrawn_elsewhere():
        with p.store.together():
            p.ledger.withdraw(p.head, **({"erased": True} if kind == "erase" else {}))

    # The space was listed before another owner window withdrew it. Its history is still closed.
    outcome, ui = review(p, "restore", p.first, at="second", during=withdrawn_elsewhere)
    assert outcome == "UNAVAILABLE" and not ui.confirmations and len(p.ledger._chain()) == 3
    assert len(ui.entries) == 3 and not any(menu(ui.entries).values())
    check_redacted(p, ui)


@pytest.mark.parametrize("offered", [False, True])
def test_the_native_list_shows_the_extra_button_only_when_offered(offered):
    seen = {}

    def dialog(title, labels, document, actions):
        seen.update(title=title, labels=labels, results=[operation(0) for _, operation in actions],
                    text="".join(document(i) for i in range(len(labels))))

    screen = SimpleNamespace(offer_archived=offered, space_title="Shown title", _dialog=dialog)
    native_state._Forms.select_space(screen, (("general", "General"),))
    assert seen["title"] == "Shown title"
    assert seen["results"] == ["general", ARCHIVED][:1 + offered]
    assert len(seen["labels"]) == 1 and seen["text"] == ""


PROBLEMS = ["unarchive", "cycle", "rename", "approval", "withdrawal", "trust", "expired"]


@pytest.mark.parametrize("at,problem", [(at, problem) for at in ("first", "second", "choose", "confirm")
                                        for problem in PROBLEMS]
                         + [("confirm", problem) for problem in ("cancel", "truthy", "tamper")])
def test_interference_at_any_step_writes_nothing(app, at, problem):
    p, sid = app, app.space.space_id
    p.control.archive_space(sid)
    after = []

    def act():
        with ControlStore(p.control.path) as peer:
            if problem in ("unarchive", "cycle"):
                peer.unarchive_space(sid)
            if problem == "cycle":
                peer.archive_space(sid)
            if problem == "rename":
                peer.rename_space(sid, "Renamed shelf")
        if problem == "approval":
            p.append(p.head, "Newer owner change")
        elif problem == "withdrawal":
            with p.store.together():
                p.ledger.withdraw(p.head)
        elif problem == "trust":
            p.trusted = False
        elif problem == "expired":
            p.now += 901
        elif problem == "tamper":
            ui.text += " "
        elif problem in ("cancel", "truthy"):
            ui.answer = False if problem == "cancel" else 1
        after.append(facts(p))

    ui = Steps(ARCHIVED, sid, choice=Selection("withdraw", p.head), at=at, during=act)
    outcome = p.run(factory=lambda _: ui)
    assert outcome == ("CLOSED" if problem in ("cancel", "truthy") else "UNAVAILABLE")
    assert ui.closed and ui.text is None
    assert len(after) == 1 and facts(p) == after[0]
    assert len(ui.confirmations) == (at == "confirm")
    # A stale archived name is not even listed. A changed ledger is refused after selection.
    assert len(ui.lists) == (1 if at == "first" and problem not in ("approval", "withdrawal") else 2)
    check_redacted(p, ui)


DAMAGE = [
    "UPDATE state_part SET fragment=x'7b7d' WHERE rev=:head AND section='tasks'",
    "DELETE FROM state_part WHERE rev=:head AND section='tasks'",
    "UPDATE state_revision SET confirmed_by='codex' WHERE rev=:head",
    "UPDATE state_revision SET parent=NULL WHERE rev=:head",
    "UPDATE state_revision SET parent=rev WHERE rev=:head",
    "DELETE FROM state_revision WHERE rev=:first",
    "DELETE FROM state_revision WHERE rev=:head",
    "DELETE FROM state_head",
]
HALF_ERASED = ["UPDATE state_revision SET impaired=1 WHERE rev=:head",
               "DELETE FROM state_part WHERE rev=:head AND section='items'"]


@pytest.mark.parametrize("kind,damage", [(None, sql) for sql in HALF_ERASED + DAMAGE]
                         + [("erase", sql) for sql in DAMAGE + ["UPDATE state_revision SET impaired=0"]])
def test_a_damaged_ledger_is_never_a_reason_to_withdraw(app, kind, damage):
    p = app
    change(p, kind)
    p.control.archive_space(p.space.space_id)
    with p.store.together():
        p.store._connection.execute(damage, {"head": p.head, "first": p.first})
    before = facts(p)
    outcome, ui = review(p, "withdraw")
    assert outcome == "UNAVAILABLE" and not ui.confirmations and facts(p) == before
    assert all(e.read_only and e.document is None for e in ui.entries if e.current)
    if ui.entries:
        assert not any(menu(ui.entries).values())
    check_redacted(p, ui)


@pytest.mark.parametrize("problem", ["unarchive", "rename"])
def test_a_change_to_another_archived_space_does_not_block_an_active_one(app, problem):
    p = app
    shelf = approve(p, "Second shelf")
    p.control.archive_space(shelf.space_id)

    def act():
        with ControlStore(p.control.path) as peer:
            if problem == "rename":
                peer.rename_space(shelf.space_id, "Renamed shelf")
            else:
                peer.unarchive_space(shelf.space_id)

    outcome, ui = review(p, "withdraw", answers=[p.space.space_id], at="first", during=act)
    assert outcome == "WITHDRAWN" and p.ledger.head().parent == p.head


def recall(p):
    """What the other connected tool finds through the ordinary MCP search."""
    server, close = create_mcp_server(p.path, connection_id=p.other.connection_id, token=p.secret, replacements=True)
    try:
        return str(asyncio.run(server.call_tool("bio_memory_search", {"query": "SQLite"})))
    finally:
        close()


@pytest.mark.parametrize("follow_up", ["restore", "restart"])
def test_hosts_gain_nothing_and_a_new_owner_decision_is_still_required(project, follow_up):
    p, sid = project, project.sid
    p.store.add(p.control.space("general").curated, title="Shared note", content="SQLite in general.", source=SOURCE)
    body = decision(p)
    with p.session(body) as writer, display(p, body) as shown:
        shown.evidence_for_review()
        first = writer.commit_review(body.encode(), generation=0, confirm=lambda: True,
                                     evidence_digest=shown.review_digest())
    assert p.read()["revision"] == first
    owner = SimpleNamespace(InvokeRequired=False, IsDisposed=False, IsHandleCreated=True)

    def manage(store, control, action, revision, *answers):
        ui = Steps(*answers, choice=Selection(action, revision))
        return run_state_review(owner, store, control, enabled=True, trusted=lambda: True, factory=lambda _: ui)

    def closed_to_hosts():
        writer = ProjectReader(p.path, p.cid, p.token)
        assert p.read() is None and writer.read(p.cid, sid) is None
        assert writer.filtered_revision(p.cid, sid) is None and writer.withdrawn_revision(p.cid, sid) is None
        for base in (None, first, StateLedger(p.store, sid)._chain()[0]):
            with pytest.raises(Unavailable), p.session(p.state, base):
                pytest.fail("proposed for an archived space")

    p.control.archive_space(sid)
    closed_to_hosts()
    found = recall(p)
    assert "SQLite in general." in found and "Prefer isolated SQLite." not in found
    assert manage(p.store, p.control, "withdraw", first, ARCHIVED, sid) == "WITHDRAWN"
    closed_to_hosts()
    assert recall(p) == found
    withdrawal = StateLedger(p.store, sid).head().revision
    p.store.close()
    p.control.close()

    with SQLiteMemoryStore(p.path) as store, ControlStore(control_database_for(p.path)) as control:
        ledger = StateLedger(store, sid)
        assert control.space(sid).archived_at is not None and ledger._chain() == [withdrawal, first]
        # The review binds to these files, so the reopened pair is the same repository.
        control.unarchive_space(sid)
        assert ledger.head().action == "withdraw" and p.read() is None
        assert ProjectReader(p.path, p.cid, p.token).withdrawn_revision(p.cid, sid) == withdrawal
        assert "Prefer isolated SQLite." in recall(p)
        if follow_up == "restore":
            assert manage(store, control, "restore", first, sid) == "RESTORED"
        else:
            with p.session(p.state, withdrawal) as writer:
                assert writer.current(p.binding).withdrawn and p.read() is None
                writer.commit_review(p.state.encode(), generation=0, confirm=lambda: True)
    with SQLiteMemoryStore(p.path) as store:
        head, *rest = StateLedger(store, sid)._chain()
        assert rest == [withdrawal, first]
    assert p.read()["revision"] == head
