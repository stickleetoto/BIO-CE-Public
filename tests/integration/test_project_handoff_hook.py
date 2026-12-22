# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Synthetic hook sessions with real folder mappings, grants and memory reads."""

from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from bio_ce import host_hooks as hooks
from bio_ce.control_store import MODE_PAUSED, MODE_READ_ONLY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.project_state import Item, ProjectState, Task
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


STAMP = "2026-11-15T08:15:00Z"
TITLE = 'Stage "Quartz"\nSecond line'
PROJECT_NOTE = "Quartz recall sentinel"
GENERAL_NOTE = "General recall sentinel"


def snapshot(space_id, *, large=False):
    items = tuple(Item(f"step{i}", "next", "proposal", "writer", STAMP,
                       body="Review the report. " * (24 if large else 1), task="build")
                  for i in range(16 if large else 1))
    state = ProjectState(space_id, (Task("build", TITLE, "active"),), items)
    return {"revision": "handoff-r17", "author": "writer", "updated_at": STAMP, "days_ago": 37,
            "payload": json.loads(state.encode())}


class Handoff:
    def __init__(self, value, during_read=None):
        self.value = value
        self.during_read = during_read
        self.calls = []

    def read(self, connection_id, space_id):
        self.calls.append((connection_id, space_id))
        if self.during_read is not None:
            self.during_read()
        return self.value


@pytest.fixture
def session(tmp_path):
    database = tmp_path / "data" / "memories.sqlite3"
    folder = tmp_path / "work" / "quartz"
    folder.mkdir(parents=True)
    control = ControlStore(control_database_for(database))
    try:
        project = control.create_space("Quartz Project")
        key = control.link_folder(project.space_id, folder)
        grant, token = control.create_grant("codex")
        control.set_mode(grant.connection_id, MODE_READ_ONLY)
        source = SourceProvenance("user-entered", "test")
        with SQLiteMemoryStore(database) as store:
            store.add(project.curated, title=PROJECT_NOTE, content="The local build is ready.", source=source)
            store.add(MemoryScope(grant.project, grant.namespace), title=GENERAL_NOTE,
                      content="The default unit is metric.", source=source)
        request = hooks.HookRequest(hooks.SESSION_START, "codex", database, grant.connection_id, token)
        yield SimpleNamespace(control=control, request=request, folder=folder, key=key,
                              payload={"cwd": str(folder)}, space=project.space_id, cid=grant.connection_id)
    finally:
        control.close()


def test_approved_state_is_json_data_before_recall_in_a_read_only_session(session):
    value = snapshot(session.space)
    provider = Handoff(value)
    text = hooks.build_context(session.request, session.payload, handoff=provider)
    assert provider.calls == [(session.cid, session.space)]
    first, rest = text.split("\n", 1)
    state = json.loads(first)["project_state"]
    for key, expected in value.items():
        assert state[key] == expected
    assert TITLE not in text and "Second line" not in rest
    assert hooks.START_INCLUDED in rest and PROJECT_NOTE in rest and GENERAL_NOTE in rest
    assert len(text) <= hooks.SESSION_CONTEXT_LIMIT


def test_large_snapshot_has_a_bounded_repeatable_summary_and_full_read_hint(session):
    provider = Handoff(snapshot(session.space, large=True))
    text = hooks.build_context(session.request, session.payload, handoff=provider)
    first, rest = text.split("\n", 1)
    state = json.loads(first)["project_state"]
    assert state["truncated"] is True
    for key in ("revision", "author", "updated_at", "days_ago"):
        assert state[key] == provider.value[key]
    assert "bio_memory_project_state" in text
    assert hooks.START_INCLUDED in rest
    assert len(text) <= hooks.SESSION_CONTEXT_LIMIT
    assert hooks.build_context(session.request, session.payload, handoff=provider).split("\n", 1)[0] == first


@pytest.mark.parametrize("case", ["absent", "ambiguous", "denied", "prompt", "paused", "bad_token"])
def test_ineligible_events_do_not_probe_state_or_change_legacy_behavior(session, case):
    request = session.request
    payload = session.payload.copy()
    if case == "absent":
        payload.pop("cwd")
    elif case == "ambiguous":
        other = session.control.create_space("Another Project")
        session.control.link_folder(other.space_id, session.folder)
    elif case == "denied":
        session.control.set_connection_settings(session.cid, all_projects=False)
    elif case == "prompt":
        request = replace(request, event=hooks.USER_PROMPT)
        payload["prompt"] = "Quartz recall"
    elif case == "paused":
        session.control.set_mode(session.cid, MODE_PAUSED)
    else:
        request = replace(request, token="invalid")
    provider = Handoff(snapshot(session.space))
    legacy = hooks.build_context(request, payload)
    assert hooks.build_context(request, payload, handoff=provider) == legacy
    assert provider.calls == []


@pytest.mark.parametrize("case", ["missing", "error"])
def test_no_available_snapshot_preserves_existing_context(session, case):
    def unavailable():
        raise RuntimeError("private-provider-message")

    legacy = hooks.build_context(session.request, session.payload)
    assert PROJECT_NOTE in legacy
    provider = Handoff(None, unavailable if case == "error" else None)
    assert hooks.build_context(session.request, session.payload, handoff=provider) == legacy
    assert provider.calls == [(session.cid, session.space)]


@pytest.mark.parametrize("case", ["deny_project", "unlink", "pause", "revoke"])
def test_change_during_state_read_discards_state_and_stale_recall(session, case):
    def change():
        if case == "deny_project":
            session.control.set_connection_settings(session.cid, all_projects=False)
        elif case == "unlink":
            session.control.unlink_folder(session.space, session.key)
        elif case == "pause":
            session.control.set_mode(session.cid, MODE_PAUSED)
        else:
            session.control.revoke(session.cid)

    provider = Handoff(snapshot(session.space), change)
    text = hooks.build_context(session.request, session.payload, handoff=provider)
    assert provider.calls == [(session.cid, session.space)]
    assert "project_state" not in text and "handoff-r17" not in text and "Second line" not in text
    assert PROJECT_NOTE not in text
    if case in ("pause", "revoke"):
        assert text == ""


def test_pause_at_end_of_recall_discards_the_entire_response(session, monkeypatch):
    render = hooks._session_context

    def pause_after_render(*args, **kwargs):
        context = render(*args, **kwargs)
        session.control.set_mode(session.cid, MODE_PAUSED)
        return context

    monkeypatch.setattr(hooks, "_session_context", pause_after_render)
    provider = Handoff(snapshot(session.space))
    assert hooks.build_context(session.request, session.payload, handoff=provider) == ""
    assert session.control.grant(session.cid).mode == MODE_PAUSED
