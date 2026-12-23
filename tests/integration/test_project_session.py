# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A trusted approval fixture and real project data. No desktop or named-pipe claims."""

from dataclasses import replace
from datetime import timedelta
import json
from types import SimpleNamespace

import pytest

from bio_ce.control_store import ControlStore, MODE_AUTO_MEMORY, MODE_PAUSED, control_database_for
from bio_ce.core.models import SourceProvenance
from bio_ce.project_state import Evidence, Item, ProjectState, Task
from bio_ce.state_drafts import Binding, Unavailable


STAMP = "2026-12-10T08:00:00Z"


@pytest.fixture
def project(tmp_path):
    from bio_ce.storage.project_session import ProjectReader, ProjectSession, repository_id
    from bio_ce.storage.project_schema import ensure_schema
    from bio_ce.storage.sqlite_store import SQLiteMemoryStore

    path = tmp_path / "memories.sqlite3"
    with SQLiteMemoryStore(path) as store, ControlStore(control_database_for(path)) as control:
        space = control.create_space("Atlas")
        grant, token = control.create_grant("codex", mode=MODE_AUTO_MEMORY)
        other, secret = control.create_grant("claude")
        cid, sid = grant.connection_id, space.space_id
        ensure_schema(store, initialize=True)
        with control.held_write():
            control.install_flag_cutover()
        peer = SimpleNamespace(live=True)
        binding = Binding("1"*32, repository_id(path), sid, cid, "2"*32, "3"*32, "4"*32, 7)
        note = Item("attempt", "failed", "observation", "codex", STAMP, "Tests used synthetic input.")
        state = ProjectState(sid, (Task("t", "Investigate retries", "active"),), (note,))

        def session(body=state, base=None, *, origin=binding, key=token, ttl=600):
            return ProjectSession(path, origin, body, base, peer_live=lambda: peer.live,
                                  token=key, seconds=ttl)

        def read():
            return ProjectReader(path, other.connection_id, secret).read(other.connection_id, sid)

        yield SimpleNamespace(**locals())


def test_restart_and_second_agent_see_only_the_displayed_approved_bytes(project):
    p = project
    edit = replace(p.state, items=(replace(p.note, body="Actually used the small fixture."),))
    assert p.read() is None
    with p.session() as session:
        assert session.current(p.binding).revision is None
        assert session.permits(p.binding, p.state)
        assert p.read() is None
        rev = session.commit_review(edit.encode(), generation=1, confirm=lambda: True)
        with pytest.raises(Unavailable):
            session.commit_review(edit.encode(), generation=1, confirm=lambda: True)
    snapshot = p.read()
    assert snapshot["revision"] == rev and snapshot["author"] == "codex" and snapshot["days_ago"] == 0
    assert snapshot["payload"]["items"][0]["body"] == edit.items[0].body
    assert p.store.count_current(p.space.curated) == 0
    assert p.control.writes_since(p.cid, timedelta(hours=1)) == 1
    assert "Actually used" not in str(p.control.recent_activity())
    p.control.set_connection_settings(p.other.connection_id, all_projects=False)
    assert p.read() is None


@pytest.mark.parametrize("case", ["pause", "rotate", "deny", "regrant", "lost", "cap", "brake",
                                  "archive", "race", "decline", "truthy", "exception"])
def test_fail_closed_before_a_write_no_replay(project, case):
    p = project
    with p.session() as session:
        def confirm():
            if case == "decline":
                return False
            if case == "truthy":
                return 1
            if case == "exception":
                raise RuntimeError("private detail")
            if case == "race":
                p.control.set_mode(p.cid, MODE_PAUSED)
            return True
        if case == "pause":
            p.control.set_mode(p.cid, MODE_PAUSED)
        if case == "rotate":
            p.control.reissue_token(p.cid)
        if case in ("deny", "regrant"):
            p.control.set_connection_settings(p.cid, all_projects=False)
            if case == "regrant":
                p.control.set_connection_settings(p.cid, all_projects=True)
        if case == "lost":
            p.peer.live = False
        if case == "cap":
            for _ in range(30):
                p.control.record(host="codex", connection_id=p.cid, action="create", outcome="created")
        if case == "brake":
            p.control.trip_brake(p.cid, "edit")
        if case == "archive":
            p.control.archive_space(p.sid)
        with pytest.raises(Unavailable) as error:
            session.commit_review(p.state.encode(), generation=0, confirm=confirm)
        assert "private detail" not in str(error.value)
        with pytest.raises(Unavailable):
            session.commit_review(p.state.encode(), generation=0, confirm=lambda: True)
    assert p.store._connection.execute("SELECT COUNT(*) FROM state_revision").fetchone()[0] == 0


@pytest.mark.parametrize("case", ["wrong_store", "token", "base", "space", "expired", "author", "false_origin"])
def test_untrusted_provenance_cannot_be_laundered_by_a_user_gesture(project, case):
    p = project
    original = p.state
    binding = p.binding
    if case == "wrong_store":
        binding = replace(binding, repository="9"*32)
    if case == "space":
        binding = replace(binding, space="general")
    if case == "author":
        original = replace(original, items=(replace(p.note, author="user_app"),))
    if case == "false_origin":
        original = replace(original, items=(replace(p.note, origin="user_confirmed"),))
    with pytest.raises(Unavailable), p.session(original, "stale" if case == "base" else None, origin=binding,
                                                ttl=0 if case == "expired" else 20,
                                                key="bad" if case == "token" else p.token):
        pytest.fail("opened an unauthorized draft")


@pytest.mark.parametrize("case", ["stale_display", "unknown_edit", "changed_author", "wrong_space", "invalid"])
def test_approved_edit_is_bound_to_the_origin_and_allowed_edit_grammar(project, case):
    p = project
    changed = replace(p.state, items=(replace(p.note, body="Revised."),))
    if case == "changed_author":
        changed = replace(changed, items=(replace(p.note, author="claude"),))
    if case == "unknown_edit":
        changed = replace(changed, tasks=())
    if case == "wrong_space":
        changed = replace(changed, space="general")
    with p.session() as session, pytest.raises(Unavailable):
        session.commit_review(b"{}" if case == "invalid" else changed.encode(),
                              generation=0 if case == "stale_display" else 1, confirm=lambda: True)
    assert p.read() is None


def test_reference_checks_across_approval_and_later_recall(project):
    p = project
    source = p.store.add(p.space.curated, title="Storage", content="Use SQLite",
                         source=SourceProvenance("user-entered", "synthetic"))
    ref = Evidence(p.sid, source.memory_id, source.revision_id)
    decision = Item("why", "decision", "user_confirmed", "codex", STAMP, source=ref)
    body = replace(p.state, items=(decision,))
    with p.session(body) as current, p.ProjectSession.for_display(
            p.path, p.binding, body, None, peer_live=lambda: True) as display:
        display.evidence_for_review()
        current.commit_review(body.encode(), generation=0, confirm=lambda: True,
                              evidence_digest=display.review_digest())
    assert p.read()["payload"]["items"][0]["source"]["memory_id"] == ref.memory_id
    p.control.flag_wrong(ref.memory_id, ref.revision_id, project=p.space.project, namespace=p.space.curated.namespace)
    assert p.read() is None


def test_open_draft_cannot_overwrite_a_peer_commit(project):
    p = project
    with p.session() as first, p.session() as second:
        rev = first.commit_review(p.state.encode(), generation=0, confirm=lambda: True)
        with pytest.raises(Unavailable):
            second.commit_review(p.state.encode(), generation=0, confirm=lambda: True)
    assert p.read()["revision"] == rev
    assert p.control.writes_since(p.cid, timedelta(hours=1)) == 1



def test_reader_never_returns_a_flagged_or_unconfirmed_source_as_a_decision(project):
    p = project
    source = p.store.add(p.space.curated, title="Design", content="Queued",
                         source=SourceProvenance("ai-auto-memory", "synthetic",
                                                 {"evidence": "user_confirmed", "guess": True}))
    item = Item("d", "decision", "user_confirmed", "codex", STAMP,
                source=Evidence(p.sid, source.memory_id, source.revision_id))
    with pytest.raises(Unavailable), p.session(replace(p.state, items=(item,))):
        pytest.fail("inferred source reached review")


def test_review_peer_cannot_take_the_original_mcp_write_role(project):
    from bio_ce.storage.project_session import ProjectSession

    p = project
    with ProjectSession.for_display(p.path, p.binding, p.state, None, peer_live=lambda: True) as ui:
        assert ui.current(p.binding).revision is None
        assert ui.permits(p.binding, p.state)
        with pytest.raises(Unavailable):
            ui.commit_review(p.state.encode(), generation=0, confirm=lambda: True)
    assert p.read() is None


def test_prior_writer_is_distinct_even_for_the_same_tool(project):
    p = project
    with p.session() as session:
        base = session.commit_review(p.state.encode(), generation=0, confirm=lambda: True)
    other, key = p.control.create_grant("codex", mode=MODE_AUTO_MEMORY)
    second = replace(p.binding, connection=other.connection_id)
    body = replace(p.state, items=(replace(p.note, body="Different attempt."),))
    with p.session(body, base, origin=second, key=key) as session:
        session.commit_review(body.encode(), generation=0, confirm=lambda: True)
    assert p.control.changes_since(other.connection_id, timedelta(minutes=10), kind="edit") == 1


def test_audit_error_is_unknown_and_never_reuses_a_decision(project, monkeypatch):
    from bio_ce.state_drafts import Reason

    p = project
    with p.session() as session:
        def failed(*args, **kwargs):
            raise OSError("private marker")

        monkeypatch.setattr(ControlStore, "record", failed)
        with pytest.raises(Unavailable) as e:
            session.commit_review(p.state.encode(), generation=0, confirm=lambda: True)
        assert e.value.reason is Reason.UNKNOWN and "private" not in str(e.value)
        with pytest.raises(Unavailable):
            session.commit_review(p.state.encode(), generation=0, confirm=lambda: True)
    assert p.read()["payload"] == json.loads(p.state.encode())


def test_missing_projection_cannot_reenable_superseded_evidence(project):
    from uuid import uuid4

    from bio_ce.storage.replacement_store import ReplacementStore
    from bio_ce.supersession import Action, Change, Rights

    p = project
    refs = []
    for value in ("Original", "Replacement"):
        record = p.store.add(p.space.curated, title=value, content=value,
                             source=SourceProvenance("user-entered", "synthetic"))
        refs.append(Evidence(p.sid, record.memory_id, record.revision_id))
    first, second = refs
    decision = Item("why", "decision", "user_confirmed", "codex", STAMP, source=first)
    body = replace(p.state, items=(decision,))
    with p.session(body) as current, p.ProjectSession.for_display(
            p.path, p.binding, body, None, peer_live=lambda: True) as display:
        display.evidence_for_review()
        current.commit_review(body.encode(), generation=0, confirm=lambda: True,
                              evidence_digest=display.review_digest())
    assert p.read() is not None
    allowed = frozenset(refs)
    links = ReplacementStore(p.store, lambda: Rights(1, allowed, allowed),
                             scope_of={p.sid: p.space.curated}.__getitem__)
    links.apply(Change(uuid4().hex, links.generation, Action.LINK, (first,), second),
                confirm=lambda _: True, actor="user_app", confirmed_by="user_app")
    assert p.read() is None
    with p.store.together():
        p.store._connection.execute("DELETE FROM replacement_current")
    assert p.read() is None


def test_final_peer_check_cannot_outlive_review_deadline(project, monkeypatch):
    from bio_ce.storage import project_session

    p = project
    clock = SimpleNamespace(now=0)
    monkeypatch.setattr(project_session, "time", SimpleNamespace(monotonic=lambda: clock.now))

    def check_peer():
        if session._store._connection.execute("SELECT 1 FROM state_revision").fetchone():
            clock.now = 600
        return True

    with p.session() as session:
        monkeypatch.setattr(session, "_peer", check_peer)
        with pytest.raises(Unavailable):
            session.commit_review(p.state.encode(), generation=0, confirm=lambda: True)
    assert p.read() is None
    assert p.control.writes_since(p.cid, timedelta(hours=1)) == 0
