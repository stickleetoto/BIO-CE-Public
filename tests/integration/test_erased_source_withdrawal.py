# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Permanent deletion of evidence leaves its owner one content-free action: withdrawal."""

import json
from types import SimpleNamespace

import pytest

from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, ControlStoreError
from bio_ce.handoff_items import record_decision, record_failure
from bio_ce.inbox import forget_memory
from bio_ce.project_state import Evidence, ProjectState, Task
from bio_ce.state_drafts import Binding
from bio_ce.storage import project_restore
from bio_ce.storage.backup import PAIR_MATCHED, check_pair, pair_path
from bio_ce.storage.project_session import ProjectReader, ProjectSession, repository_id
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from bio_ce.storage.state_ledger import StateLedger, StateUnavailable
from tests.integration.test_retired_source_withdrawal import replace_source
from tests.integration.test_stale_ledger import APPROVAL, fresh
from tests.integration.test_stale_owner_withdrawal import (
    PRIVATE, SOURCE, Screen, Selection, app, change_source,  # noqa: F401
)

STAMP = "2026-12-01T00:00:00Z"


def rows(p):
    return [[tuple(row) for row in p.store._connection.execute(f"SELECT * FROM {table} ORDER BY 1,2,3")]
            for table in ("state_revision", "state_part", "(SELECT space,rev,0 FROM state_head)")]


def damage(p, *statements):
    with p.store.together():
        for sql in statements:
            p.store._connection.execute(sql.replace("HEAD", f"rev='{p.head}'"))


def approvals(p):
    return p.store._connection.execute("SELECT COUNT(*) FROM state_revision WHERE action<>'withdraw'").fetchone()[0]


def several(p):
    """Items a, note, b, c and again cite sources 0, none, 1, 2 and 2."""
    p.refs = []
    for n in range(3):
        row = p.store.add(p.space.curated, title=f"Choice {n}", content=f"Basis number {n}.", source=SOURCE)
        p.refs.append(Evidence(p.space.space_id, row.memory_id, row.revision_id))
    state = ProjectState(p.space.space_id, (Task("task", PRIVATE, "active"), Task("spare", "Unused", "paused")), ())
    for key, n in (("a", 0), ("note", None), ("b", 1), ("c", 2), ("again", 2)):
        if n is None:
            state = record_failure(state, key, "A failed attempt.", author="codex", observed=STAMP)
        else:
            state = record_decision(state, key, p.refs[n], author="codex", observed=STAMP, task="task")
    with p.store.together():
        p.head = p.ledger.append(p.head, state, **APPROVAL)


def erase(p, *numbers):
    p.store.erase(p.space.curated, [p.refs[n].memory_id for n in numbers])


def check_private(p, screen, refs):
    head = screen.entries[0]
    assert head.action == "erased" and head.current and "근거 완전 삭제" in head.document and p.head in head.document
    for text in [head.document, *(document for _, document in screen.confirmations)]:
        for private in (PRIVATE, "Use the local format.", "Decision", "Choice ", "Basis number", "A failed attempt.",
                        "Changed evidence", "New choice", "Other private text.",
                        *(value for ref in refs for value in (ref.memory_id, ref.revision_id))):
            assert private not in text


def refused(p):
    before = rows(p)
    screen = Screen(p.space.space_id, Selection("withdraw", p.head))
    assert p.run(factory=lambda _: screen) == "UNAVAILABLE"
    assert not screen.confirmations and rows(p) == before
    for erased in (False, True):
        with pytest.raises(StateUnavailable):
            p.ledger.withdrawable_head(erased=erased)
        with pytest.raises(StateUnavailable), p.store.together():
            p.ledger.withdraw(p.head, erased=erased)
    assert rows(p) == before


@pytest.mark.parametrize("delete", ["forget", "erase"])
@pytest.mark.parametrize("kind", ["approval", "restoration", "nothing-left"])
def test_owner_withdraws_an_erased_head_without_seeing_or_reviving_it(app, delete, kind):
    p, key = app, app.ref.memory_id
    # The native review fixture creates only the memory-side schema. An
    # activated desktop must also have committed the control-side boundary.
    if delete == "forget":
        with p.control.held_write():
            p.control.install_flag_cutover()
    if kind != "approval":
        with p.store.together():
            withdrawn = p.ledger.withdraw(p.head)
            if kind == "restoration":
                p.head = p.ledger.restore(withdrawn, p.first)
            else:
                only = record_decision(ProjectState(p.space.space_id, (), ()), "only", p.ref, author="codex",
                                       observed=STAMP)
                p.head = p.ledger.restart(withdrawn, only, **APPROVAL)
    if delete == "forget":
        assert forget_memory(p.store, p.control, p.space.curated, key).deleted == 1
    else:
        assert p.store.erase(p.space.curated, [key]).deleted == 1
    prior, count = p.ledger._chain(), approvals(p)
    assert p.run("withdraw", p.head) == "WITHDRAWN"
    check_private(p, p.ui, [p.ref])
    for entry in p.ui.entries[1:]:
        assert entry.document is None or PRIVATE not in entry.document and key not in entry.document
    (action, document), = p.ui.confirmations
    assert action == "withdraw" and p.head in document and "근거 완전 삭제" in document
    assert p.space.space_id in document and p.ui.closed and p.ui.text is None
    new = p.ledger.head()
    assert (new.action, new.parent, new.state, new.author) == ("withdraw", p.head, None, "user_app")
    assert p.ledger._chain() == [new.revision, *prior] and approvals(p) == count
    for table in ("memories", "revisions", "memory_fts"):
        assert not p.store._connection.execute(f"SELECT 1 FROM {table} WHERE memory_id=?", (key,)).fetchone()
    assert not p.control.open_flags()


def test_forget_cannot_erase_evidence_when_only_the_memory_side_was_activated(app):
    key = app.ref.memory_id
    before = rows(app)
    original = app.store.read(app.space.curated, key)
    with pytest.raises(ControlStoreError, match="wrong-mark activation record"):
        forget_memory(app.store, app.control, app.space.curated, key)
    assert rows(app) == before
    assert app.store.read(app.space.curated, key) == original
    with pytest.raises(ControlStoreError):
        app.control.require_flag_cutover()


@pytest.mark.parametrize("lost, other", [
    ((0,), None), ((1,), None), ((2,), None), ((0, 2), None), ((0, 1, 2), None),
    ((0,), "revise"), ((1,), "moved"), ((2,), "mark"), ((1,), "retract"), ((0, 1), "round-trip"),
    ((0,), "replaced"), ((1,), "replacement-deleted")])
def test_partial_loss_is_withdrawable_and_the_rest_is_left_alone(app, lost, other):
    p = app
    several(p)
    kept = [ref for n, ref in enumerate(p.refs) if n not in lost]
    if other:
        rest = SimpleNamespace(**{**vars(p), "ref": kept[-1]})
        if other.startswith("replace"):
            _, target = replace_source(rest)
            if other == "replacement-deleted":
                p.store.erase(p.space.curated, [target.memory_id])
        else:
            change_source(rest, other)
    erase(p, *lost)
    before = rows(p)
    assert len([row for row in before[1] if row[0] == p.head]) == 7 - len(lost) - (2 in lost)
    assert p.run("withdraw", p.head) == "WITHDRAWN"
    check_private(p, p.ui, p.refs)
    after, new = rows(p), p.ledger.head()
    assert after[1] == before[1] and [row for row in after[0] if row[0] != new.revision] == before[0]
    assert new.action == "withdraw" and new.parent == p.head
    history = Screen(p.space.space_id, Selection("restore", p.head))
    assert p.run(factory=lambda _: history) == "UNAVAILABLE" and not history.confirmations
    assert history.entries[1].document is None and rows(p) == after


ITEM = "UPDATE state_part SET {} WHERE HEAD AND section='items' AND pos=0"


@pytest.mark.parametrize("statement", [
    "UPDATE state_revision SET impaired=0 WHERE HEAD",
    "DELETE FROM state_part WHERE HEAD AND section='tasks'",
    # No item belongs to the second task, so only the count in the ID reveals its loss.
    "DELETE FROM state_part WHERE HEAD AND section='tasks' AND pos=1",
    "UPDATE state_part SET fragment=X'7B7D' WHERE HEAD AND section='tasks' AND pos=1",
    "UPDATE state_part SET invalid=1 WHERE HEAD AND section='tasks' AND pos=1",
    "UPDATE state_part SET pos=2 WHERE HEAD AND section='tasks' AND pos=1",
    ITEM.format("fragment=X'7B7D'"), ITEM.format("fragment=fragment||X'20'"), ITEM.format("fragment='text'"),
    ITEM.format("evidence_rev='missing'"), ITEM.format("memory=NULL,evidence_rev=NULL"), ITEM.format("pos=5"),
    # Refill one of two gaps with a copy of a surviving item.
    "INSERT INTO state_part SELECT rev,section,3,fragment,memory,evidence_rev,invalid FROM state_part "
    "WHERE HEAD AND section='items' AND pos=0",
    "UPDATE revisions SET content='Altered in place' WHERE content='Basis number 0.'",
    "DELETE FROM revisions WHERE content='Basis number 0.'",
    "UPDATE state_revision SET confirmed_by='codex' WHERE HEAD",
    "UPDATE state_revision SET author='someone' WHERE HEAD",
    "UPDATE state_revision SET recorded_at='yesterday' WHERE HEAD",
    "UPDATE state_revision SET action='restore' WHERE HEAD",
    "UPDATE state_revision SET parent=rev WHERE HEAD",
    "UPDATE state_revision SET parent=NULL WHERE HEAD",
    "UPDATE state_head SET rev='missing'",
])
def test_real_deletion_cannot_mask_other_damage(app, statement):
    several(app)
    erase(app, 2)
    assert app.ledger.withdrawable_head(erased=True).revision == app.head
    damage(app, statement)
    refused(app)


@pytest.mark.parametrize("change", [None, "revise", "mark"])
@pytest.mark.parametrize("fake", ["none", "marker", "missing-item", "missing-last"])
def test_neither_a_marker_nor_a_loss_alone_is_a_permanent_deletion(app, change, fake):
    p = app
    several(p)
    if change:
        change_source(SimpleNamespace(**{**vars(p), "ref": p.refs[0]}), change)
    if fake == "none":
        # Healthy and merely stale heads never pass as erased.
        before = rows(p)
        with pytest.raises(StateUnavailable):
            p.ledger.withdrawable_head(erased=True)
        with pytest.raises(StateUnavailable), p.store.together():
            p.ledger.withdraw(p.head, erased=True)
        assert rows(p) == before
        return
    damage(p, {"marker": "UPDATE state_revision SET impaired=1 WHERE HEAD",
               "missing-item": "DELETE FROM state_part WHERE HEAD AND section='items' AND pos=2",
               "missing-last": "DELETE FROM state_part WHERE HEAD AND section='items' AND pos=4"}[fake])
    refused(p)


def test_only_the_exact_erased_withdrawal_passes_and_the_revision_stays_unreadable(app):
    p = app
    p.store.erase(p.space.curated, [p.ref.memory_id])
    ledger, before = p.ledger, rows(p)

    def rejected(*calls):
        for call in calls:
            with pytest.raises(StateUnavailable), p.store.together():
                call()

    unreadable = (lambda: ledger.revision(p.head), lambda: ledger.revision(p.first))
    rejected(*unreadable, ledger.head, ledger.withdrawable_head, lambda: ledger.withdraw(p.head),
             lambda: ledger.withdraw(p.first, erased=True), lambda: ledger.withdraw(None, erased=True),
             lambda: ledger.restore(p.head, p.first), lambda: ledger.append(p.head, fresh(p), **APPROVAL),
             lambda: ledger.restart(p.head, fresh(p), **APPROVAL),
             lambda: StateLedger(p.store, p.other.space_id).withdraw(p.head, erased=True))
    with pytest.raises(StateUnavailable):
        ledger.withdraw(p.head, erased=True)  # Outside the owner's transaction.
    target = ledger.withdrawable_head(erased=True)
    assert target.state is None and rows(p) == before
    with p.store.together():
        withdrawn = ledger.withdraw(p.head, erased=True)
    after = rows(p)
    rejected(*unreadable, lambda: ledger.restore(withdrawn, p.head), lambda: ledger.restore(withdrawn, p.first),
             lambda: ledger.withdrawable_head(erased=True), lambda: ledger.withdraw(withdrawn, erased=True))
    assert ledger.head().revision == withdrawn and rows(p) == after


@pytest.mark.parametrize("event", ["cancel", "tamper", "trust", "expired", "first-deletion", "second-deletion",
                                   "mark", "new-approval"])
def test_exact_erased_selection_must_survive_until_commit(app, event):
    p = app
    several(p)
    if event != "first-deletion":
        erase(p, 0)
    visited = []

    def interrupt():
        if event == "cancel":
            p.ui.answer = False
        elif event == "tamper":
            p.ui.text += " "
        elif event == "trust":
            p.trusted = False
        elif event == "expired":
            p.now += 901
        elif event in ("first-deletion", "second-deletion"):
            erase(p, 1)
        elif event == "mark":
            change_source(SimpleNamespace(**{**vars(p), "ref": p.refs[1]}), "mark")
        else:
            with p.store.together():
                p.ledger.restart(p.ledger.withdraw(p.head, erased=True), fresh(p), **APPROVAL)
        visited.append(rows(p))

    p.ui.during = interrupt
    assert p.run("withdraw", p.head) == ("CLOSED" if event == "cancel" else "UNAVAILABLE")
    assert len(visited) == 1 and rows(p) == visited[0] and p.ui.closed and p.ui.text is None
    if event == "new-approval":
        assert p.ledger.head().state == fresh(p)
    else:
        assert p.ledger._chain()[0] == p.head


def test_withdrawal_survives_reopening_and_only_a_fresh_review_starts_again(app, tmp_path):
    p = app
    with p.control.held_write():
        p.control.install_flag_cutover()
    grant, token = p.control.create_grant("codex", mode=MODE_AUTO_MEMORY)
    other, secret = p.control.create_grant("claude")
    path, sid, cid, oid = p.store.path, p.space.space_id, grant.connection_id, other.connection_id
    writer, reader = ProjectReader(path, cid, token), ProjectReader(path, oid, secret)

    def hosts():
        return (writer.read(cid, sid), reader.read(oid, sid), writer.filtered_revision(cid, sid),
                writer.withdrawn_revision(cid, sid), reader.withdrawn_revision(oid, sid))

    def backup(store, name):
        """The product validates the pair when it makes a backup and again before a restore."""
        saved = project_restore.create_project_backup(store, tmp_path / name, "test")
        assert check_pair(saved)[0] == PAIR_MATCHED
        project_restore.verify_restore(store, saved, pair_path(saved))
        with SQLiteMemoryStore(saved, read_only=True) as copy:
            return StateLedger(copy, sid)._chain()

    several(p)
    assert forget_memory(p.store, p.control, p.space.curated, p.refs[1].memory_id).completed
    assert hosts() == (None,) * 5 and backup(p.store, "erased.sqlite3") == p.ledger._chain()
    assert p.run("withdraw", p.head) == "WITHDRAWN"
    chain = p.ledger._chain()
    assert hosts() == (None, None, None, chain[0], None)
    p.store.close()
    p.control.close()
    with SQLiteMemoryStore(path) as store, ControlStore(p.control.path) as control:
        ledger = StateLedger(store, sid)
        assert ledger._chain() == chain and ledger.head().action == "withdraw" and ledger.head().state is None
        assert hosts() == (None, None, None, chain[0], None) and backup(store, "withdrawn.sqlite3") == chain
        body = ProjectState(sid, (Task("fresh", "A new review", "active"),), ())
        body = record_failure(body, "new", "A new attempt.", author="codex", observed=STAMP)
        binding = Binding("1" * 32, repository_id(path), sid, cid, "2" * 32, "3" * 32, "4" * 32, 7)
        with ProjectSession(path, binding, body, chain[0], peer_live=lambda: True, token=token) as session:
            view = session.current(binding)
            assert view.current is None and view.withdrawn and not view.sources
            revision = session.commit_review(body.encode(), generation=0, confirm=lambda: True)
        assert ledger._chain() == [revision, *chain] == backup(store, "fresh.sqlite3")
        for result in hosts()[:2]:
            assert result["revision"] == revision and result["payload"] == json.loads(body.encode())
        assert hosts()[2:] == (None, None, None) and not control.open_flags()
        with pytest.raises(StateUnavailable):
            ledger.revision(p.head)
