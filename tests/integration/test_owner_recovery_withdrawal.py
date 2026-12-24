# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Owner recovery and withdrawal together, with no real dialogs or installed program."""

from contextlib import closing
from types import SimpleNamespace

import pytest

from bio_ce import desktop, native_state, project_entry
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.handoff_items import record_decision
from bio_ce.inbox import finish_pending_cleanups
from bio_ce.native_state import Selection, run_state_review
from bio_ce.project_state import Evidence, ProjectState, Task
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from bio_ce.storage.project_session import ProjectReader
from bio_ce.storage.state_ledger import StateLedger, StateUnavailable
from tests.integration.test_archived_withdrawal import Steps
from tests.integration.test_erased_source_withdrawal import damage
from tests.integration.test_legacy_erase_keep import _start
from tests.integration.test_native_state import PRIVATE, Screen, app  # noqa: F401
from tests.integration.test_old_pair_erasure import old_steps


@pytest.mark.parametrize("stage", ["control", "intent", "erased"])
@pytest.mark.parametrize("archived", [False, True])
def test_native_owner_can_withdraw_after_resolving_the_legacy_erase(tmp_path, monkeypatch, stage, archived):
    paths = desktop.AppDataPaths.under(tmp_path)
    path = paths.user_database
    authority = control_database_for(path)
    saved = tmp_path / "backups" / "before-projects-0abccafe9876426789ab001100223344.sqlite3"
    with closing(desktop.DesktopMemoryService(path)) as service, ControlStore(authority) as control:
        space = control.create_space("Atlas")
        scope = space.curated
        service.use_space(scope)
        target = service.add(title="Private sentinel", content="Never share this phrase.", source_ref="test")
    assert project_entry.enable_projects(path, saved, confirm=lambda _: True)
    sid = space.space_id
    key = target.memory_id
    task = "Synthetic task that must remain private"
    with ControlStore(authority) as control, SQLiteMemoryStore(path) as store:
        body = ProjectState(sid, (Task("task", task, "active"),), ())
        state = record_decision(body, "choice", Evidence(sid, key, target.revision_id),
                                author="codex", observed="2026-12-01T00:00:00Z")
        with store.together():
            head = StateLedger(store, sid).append(None, state, author="codex", editor="user_app",
                                                  confirmed_by="user_app")
        old = control.flag_wrong(key, target.revision_id, project=scope.project, namespace=scope.namespace)
        p = SimpleNamespace(**locals())
        old_steps(p, stage)
    if stage != "erased":
        assert _start(p, monkeypatch)[0]
    with ControlStore(authority) as control, SQLiteMemoryStore(path) as store:
        project_entry.resume_moves(control, store)
        finish_pending_cleanups(store, control)
        if archived:
            control.archive_space(sid)

        class Review(Screen):
            def select_space(self, choices):
                super().select_space(choices)
                return native_state.ARCHIVED if self.offer_archived else self.space

        screen = Review(sid, Selection("withdraw", head))
        owner = SimpleNamespace(InvokeRequired=False, IsDisposed=False, IsHandleCreated=True)
        result = run_state_review(owner, store, control, enabled=True, trusted=lambda: True,
                                  clock=lambda: 10.0, factory=lambda _: screen)
        assert result == "WITHDRAWN"
        assert len(screen.confirmations) == 1
        for private in (key, task, target.content, target.title):
            assert private not in str((screen.entries, screen.confirmations))
        assert (control.space(sid).archived_at is not None) == archived
        assert StateLedger(store, sid).head().action == "withdraw"
        if stage == "erased":
            assert store.location(key) is None and not control.open_flags()
        else:
            assert store.read(scope, key) == target
            mark, = control.open_flags()
            assert mark["flag_id"] > old and mark["memory_id"] == key


@pytest.mark.parametrize("archived", [False, True])
@pytest.mark.parametrize("confirm", [False, True])
@pytest.mark.parametrize("origin", ["erase", "indistinguishable-loss"])
def test_impaired_revision_allows_only_a_blind_owner_withdrawal_and_keeps_evidence(
        app, archived, confirm, origin):
    p, sid = app, app.space.space_id
    with p.control.held_write():
        p.control.install_flag_cutover()
    grant, token = p.control.create_grant("codex", mode=MODE_AUTO_MEMORY)
    reader = ProjectReader(p.store.path, grant.connection_id, token)
    assert reader.read(grant.connection_id, sid) is not None
    if origin == "erase":
        assert p.store.erase(p.space.curated, [p.ref.memory_id]).deleted == 1
    else:
        # The same surviving state rows are possible even if the source itself still exists.
        damage(p, "UPDATE state_revision SET impaired=1 WHERE HEAD",
               "DELETE FROM state_part WHERE HEAD AND section='items'")
        assert p.store.location(p.ref.memory_id) is not None
    if archived:
        p.control.archive_space(sid)
    p.control.record(host="bio-ce-desktop", connection_id=None, action="review", outcome="held")

    def evidence():
        history = p.store._connection
        audit = p.control._connection.execute("SELECT * FROM audit_log ORDER BY entry_id")
        return (list(map(tuple, audit)), p.control.space(sid),
                list(map(tuple, history.execute("SELECT * FROM state_revision WHERE action<>'withdraw' ORDER BY rev"))),
                list(map(tuple, history.execute("SELECT * FROM state_part ORDER BY rev,section,pos"))),
                list(map(tuple, history.execute("SELECT * FROM revisions ORDER BY revision_id"))))

    previous, chain = evidence(), p.ledger._chain()
    assert previous[0] and reader.read(grant.connection_id, sid) is None
    with pytest.raises(StateUnavailable):
        p.ledger.head()
    answers = (native_state.ARCHIVED, sid) if archived else (sid,)
    screen = Steps(*answers, choice=Selection("withdraw", p.head))
    screen.answer = confirm
    assert p.run(factory=lambda _: screen) == ("WITHDRAWN" if confirm else "CLOSED")
    assert evidence() == previous and reader.read(grant.connection_id, sid) is None
    if confirm:
        new = p.ledger.head()
        assert new.parent == p.head and new.action == "withdraw" and new.state is None
        assert p.ledger._chain() == [new.revision, *chain]
        with pytest.raises(StateUnavailable), p.store.together():
            p.ledger.restore(new.revision, p.head)
    else:
        assert p.ledger._chain() == chain
    with pytest.raises(StateUnavailable):
        p.ledger.revision(p.head)
    assert evidence() == previous
    (action, notice), = screen.confirmations
    assert action == "withdraw"
    for text in (screen.entries[0].document, notice):
        assert all(secret not in text for secret in (PRIVATE, p.ref.memory_id, "Use the local format."))
        assert "손상" in text and "damage" in text
