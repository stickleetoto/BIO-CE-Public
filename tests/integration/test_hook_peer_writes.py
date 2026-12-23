# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Installed SessionStart against a real second host. No sleeps, desktop, or host processes."""

from io import StringIO
import json
from types import SimpleNamespace

import pytest

from bio_ce import flags, host_hooks as hooks, mcp_server, recalls
from bio_ce.control_store import ControlStore, MODE_AUTO_MEMORY, MODE_READ_ONLY, control_database_for
from bio_ce.core.models import SourceProvenance
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from tests.integration.test_managed_recall import call


USER = SourceProvenance("user-entered", "synthetic")
PUBLIC = "Juniper public signal"
PRIVATE = "Peer orchard detail"
SESSION = "synthetic-first-host"


@pytest.fixture(params=[False, True], ids=["unconverted", "converted"])
def pair(request, tmp_path, monkeypatch):
    for marker, _ in hooks.FOREIGN_HOOK_MARKERS:
        monkeypatch.delenv(marker, raising=False)
    path = tmp_path / "memories.sqlite3"
    with SQLiteMemoryStore(path) as store, ControlStore(control_database_for(path)) as control:
        if request.param:
            ensure_schema(store, initialize=True)
            with control.held_write():
                control.install_flag_cutover()
        first, token = control.create_grant("codex", mode=MODE_READ_ONLY)
        peer, secret = control.create_grant("claude", mode=MODE_AUTO_MEMORY)
        control.set_connection_settings(first.connection_id, all_projects=False)
        other = control.create_space("Peer workspace")
        assert not control.space_access(first.connection_id, other)[0]
        assert control.space_access(peer.connection_id, other) == (True, True)
        scope = control.space("general").curated
        safe = store.add(scope, title=PUBLIC, content="Shared synthetic text.", source=USER)
        marked = store.add(scope, title="Query juniper", content="Ask about this once.", source=USER)
        control.flag_wrong(marked.memory_id, marked.revision_id, project=scope.project, namespace=scope.namespace)
        flag, = control.open_flags()
        note_path = recalls.hooks_folder(tmp_path) / flags.QUESTIONS_FILE
        command = hooks.HookRequest(hooks.SESSION_START, "codex", path, first.connection_id, token)

        def emit():
            output = StringIO()
            payload = {"session_id": SESSION, "cwd": str(tmp_path)}
            assert hooks.run_hook(command, StringIO(json.dumps(payload)), output, replacements=True) == 0
            raw = output.getvalue()
            return json.loads(raw)["hookSpecificOutput"]["additionalContext"] if raw else ""

        yield SimpleNamespace(**locals())


@pytest.mark.parametrize("change", ["memory", "audit", "second-host"])
def test_unrelated_commit_during_session_start_keeps_one_answer_and_one_receipt(pair, monkeypatch, change):
    p = pair
    render, save_note, note_hook = hooks._session_context, hooks._write_runtime_json, recalls.note_hook
    mutations, writes, recalled = [], [], []

    def render_then_commit(*args, **kwargs):
        context = render(*args, **kwargs)
        if not mutations:
            if change == "memory":
                with SQLiteMemoryStore(p.path) as peer:
                    row = peer.add(p.other.curated, title=PRIVATE, content="Peer-only note.", source=USER)
                    mutations.append(row.memory_id)
            elif change == "audit":
                with ControlStore(control_database_for(p.path)) as peer:
                    peer.record(host="claude", connection_id=p.peer.connection_id, action="search", outcome="ok")
                    mutations.append("audit")
            else:
                server, close = mcp_server.create_mcp_server(
                    p.path, connection_id=p.peer.connection_id, token=p.secret, replacements=p.request.param)
                try:
                    answer = call(server, "bio_memory_create", space=p.other.display_name, title=PRIVATE,
                                  content="The user prefers Italian headings for the manual.", category="preference",
                                  confidence="high", evidence="user_stated")
                    mutations.append(answer["memory_id"])
                finally:
                    close()
        return context

    def record_note(path, data):
        if path == p.note_path:
            writes.append(set(data))
        return save_note(path, data)

    def record_recall(*args, **kwargs):
        recalled.append(kwargs["session_id"])
        return note_hook(*args, **kwargs)

    monkeypatch.setattr(hooks, "_session_context", render_then_commit)
    monkeypatch.setattr(hooks, "_write_runtime_json", record_note)
    monkeypatch.setattr(recalls, "note_hook", record_recall)
    context = p.emit()
    mutation, = mutations
    if change != "audit":
        assert p.store.read(p.other.curated, mutation).title == PRIVATE
        assert mutation not in context
    assert context.count(PUBLIC) == 1 and PRIVATE not in context
    assert context.count(flags.QUESTION) == 1 and p.marked.memory_id in context
    expected = {recalls.session_hash(SESSION), flags.mark_key(p.flag)}
    assert writes == [expected] and set(flags.question_notes(p.note_path)) == expected
    assert recalled == [SESSION]
    following = p.emit()
    assert PUBLIC in following and flags.QUESTION not in following and p.marked.memory_id not in following
    assert writes == [expected] and recalled == [SESSION, SESSION]


def test_recent_fallback_never_reintroduces_expired_or_future_rows_into_session_start(pair):
    p = pair
    old = p.store.add(p.scope, title="Expired sentinel", content="Outside validity.", source=USER,
                      valid_until="2001-01-01T00:00:00Z")
    future = p.store.add(p.scope, title="Future sentinel", content="Not yet valid.", source=USER,
                         valid_from="2100-01-01T00:00:00Z")
    context = p.emit()
    assert PUBLIC in context and flags.QUESTION in context
    for row in (old, future):
        assert row.title not in context and row.memory_id not in context
    assert {old.memory_id, future.memory_id} <= {row.memory_id for row in p.store.list_current(p.scope)}


def test_unrelated_commit_must_not_hide_a_simultaneous_revoke_and_regrant(pair, monkeypatch):
    p = pair
    original = hooks._session_context
    changed = []

    def interleave(*args, **kwargs):
        context = original(*args, **kwargs)
        if not changed:
            with SQLiteMemoryStore(p.path) as other, ControlStore(control_database_for(p.path)) as peer:
                other.add(p.other.curated, title=PRIVATE, content="Peer-only note.", source=USER)
                peer.set_mode(p.first.connection_id, "paused")
                peer.set_mode(p.first.connection_id, MODE_READ_ONLY)
                changed.append(True)
        return context

    monkeypatch.setattr(hooks, "_session_context", interleave)
    assert p.emit() == ""
    assert changed == [True] and not flags.question_notes(p.note_path)
    assert flags.QUESTION in p.emit()


@pytest.mark.parametrize("change", ["second-write", "round-trip"])
def test_session_recheck_is_bounded_and_cannot_spend_an_undelivered_question(pair, monkeypatch, change):
    p = pair
    render = hooks._session_context
    writes, calls = [], []

    def race(*args, **kwargs):
        context = render(*args, **kwargs)
        with SQLiteMemoryStore(p.path) as peer:
            if change == "second-write":
                row = peer.add(p.other.curated, title=PRIVATE, content="Another unrelated write.", source=USER)
                writes.append(row.memory_id)
            elif not writes:
                key = p.safe.memory_id
                writes.append(peer.move(p.scope, p.other.curated, [key]))
                writes.append(peer.move(p.other.curated, p.scope, [key]))
        return context

    with monkeypatch.context() as patch:
        patch.setattr(hooks, "_session_context", race)
        patch.setattr(hooks, "_note_recall", lambda *args: calls.append(True))
        assert p.emit() == ""
    if change == "second-write":
        assert len(set(writes)) == 2
    else:
        assert writes == [1, 1] and p.store.read(p.scope, p.safe.memory_id) == p.safe
    assert not calls and not flags.question_notes(p.note_path)
    context = p.emit()
    assert context.count(flags.QUESTION) == 1 and PUBLIC in context
@pytest.mark.parametrize("risk", ["personal-cycle", "clock-reversal"])
def test_recheck_never_outlives_first_authority_or_clock(pair, monkeypatch, risk):
    from bio_ce.spaces import PERSONAL_SPACE

    p = pair
    if risk == "personal-cycle":
        p.control.set_personal_enabled(True)
        p.control.set_personal_access(p.first.connection_id, can_read=True, can_write=False)
        assert p.store.move(p.scope, PERSONAL_SPACE.curated, [p.marked.memory_id]) == 1
    original, events, ticks = hooks._session_context, [], []

    def clock():
        # Never alter the OS clock. Only the first pass's last validity check
        # may still see the original time after a peer has written.
        if events:
            ticks.append(1)
        if risk == "clock-reversal" and len(ticks) > 1:
            return "2026-12-12T12:00:00Z"
        return "2026-12-12T12:01:00Z"

    def race(*args, **kwargs):
        context = original(*args, **kwargs)
        if not events:
            with ControlStore(control_database_for(p.path)) as peer:
                if risk == "personal-cycle":
                    for readable in (False, True):
                        peer.set_personal_access(p.first.connection_id, can_read=readable, can_write=False)
                else:
                    peer.record(host="claude", connection_id=p.peer.connection_id, action="search", outcome="ok")
            events.append(True)
        return context

    monkeypatch.setattr(hooks, "utc_now", clock)
    monkeypatch.setattr(hooks, "_session_context", race)
    text = p.emit()
    assert events == [True]
    assert not text and not flags.question_notes(p.note_path)
    if risk == "clock-reversal":
        assert len(ticks) > 1
    else:
        assert p.control.personal_access(p.first.connection_id) == (True, False)
    assert PUBLIC in p.emit()
