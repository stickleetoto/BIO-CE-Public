# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Opt-in hook recall against synthetic repositories and real host permissions."""

from contextlib import ExitStack
from io import StringIO
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from bio_ce import host_hooks as hooks
from bio_ce.control_store import MODE_READ_ONLY, ControlStore, control_database_for
from bio_ce.core.models import SourceProvenance
from bio_ce.project_state import Evidence
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.replacement_store import ReplacementStore
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from bio_ce.supersession import Action, Change, Rights


USER = SourceProvenance("user-entered", "synthetic")
OLD = "Quartz superseded"
CURRENT = "Current decision"
OTHER = "Independent answer"


@pytest.fixture
def setup(tmp_path):
    path = tmp_path / "memories.sqlite3"
    folder = tmp_path / "work" / "quartz"
    folder.mkdir(parents=True)
    with ExitStack() as stack:
        store = stack.enter_context(SQLiteMemoryStore(path))
        control = stack.enter_context(ControlStore(control_database_for(path)))
        project = control.create_space("Juniper")
        control.link_folder(project.space_id, folder)
        grant, token = control.create_grant("codex", mode=MODE_READ_ONLY)

        def add(title):
            row = store.add(project.curated, title=title, content="Synthetic notes", source=USER)
            return Evidence(project.space_id, row.memory_id, row.revision_id)

        target, other = add(CURRENT), add(OTHER)
        sources = tuple(add(f"{OLD} {n}") for n in range(12))

        def install():
            ensure_schema(store, initialize=True)
            with control.held_write():
                control.install_flag_cutover()
            refs = frozenset((*sources, target, other))
            links = ReplacementStore(store, lambda: Rights(0, refs, refs),
                                     scope_of=lambda key: control.space(key).curated)
            links.apply(Change(uuid4().hex, links.generation, Action.LINK, sources, target),
                        actor="user_app", confirmed_by="user_app", confirm=lambda _: True)

        def request(event):
            return hooks.HookRequest(event, "codex", path, grant.connection_id, token)

        payload = {"cwd": str(folder), "prompt": "quartz", "session_id": "synthetic-session"}

        def recall(event=hooks.SESSION_START, **kwargs):
            return hooks.build_context(request(event), payload, replacements=True, **kwargs)

        yield SimpleNamespace(request=request, payload=payload, install=install, recall=recall,
                              control=control, store=store, project=project, target=target,
                              sources=sources, cid=grant.connection_id)


@pytest.mark.parametrize("event", [hooks.SESSION_START, hooks.USER_PROMPT])
def test_clean_unmigrated_files_retain_existing_recall_without_initialization(setup, event):
    s = setup
    original = hooks.build_context(s.request(event), s.payload)
    assert OLD in original
    assert s.recall(event) == original
    assert not s.store._connection.execute("SELECT 1 FROM sqlite_master WHERE name='replacement_current'").fetchall()


def test_folder_recall_refills_after_twelve_stops_and_uses_current_space_count(setup):
    s = setup
    s.install()
    assert OLD in hooks.build_context(s.request(hooks.SESSION_START), s.payload)
    text = s.recall()
    assert OLD not in text and not any(ref.memory_id in text for ref in s.sources)
    assert text.count(CURRENT) == text.count(OTHER) == 1
    assert any("Juniper" in line and "2 memories" in line for line in text.splitlines())
    assert len(text) <= hooks.SESSION_CONTEXT_LIMIT


def test_folder_and_always_overlap_never_duplicate_the_promoted_result(setup):
    s = setup
    s.control.set_space_recall(s.project.space_id, "always")
    s.install()
    for event in (hooks.USER_PROMPT, hooks.SESSION_START):
        text = s.recall(event)
        assert text.count(CURRENT) == 1 and text.count(s.target.memory_id) == 1
        assert OLD not in text


def test_prompt_hook_entry_point_forwards_the_opt_in_and_emits_only_the_terminal(setup, monkeypatch):
    s = setup
    s.install()
    for name, _ in hooks.FOREIGN_HOOK_MARKERS:
        monkeypatch.delenv(name, raising=False)
    output = StringIO()
    assert hooks.run_hook(s.request(hooks.USER_PROMPT), StringIO(json.dumps(s.payload)), output,
                          replacements=True) == 0
    text = json.loads(output.getvalue())["hookSpecificOutput"]["additionalContext"]
    assert CURRENT in text and OLD not in text and OTHER not in text
    assert len(text) <= hooks.PROMPT_CONTEXT_LIMIT


def test_question_filter_does_not_resurrect_a_retired_source(setup):
    s = setup
    s.install()
    source = s.sources[0]
    scope = s.project.curated
    s.control.flag_wrong(source.memory_id, source.revision_id, project=scope.project, namespace=scope.namespace)
    text = s.recall()
    assert OLD not in text and source.memory_id not in text
    assert "One BIO CE memory the user marked wrong" not in text
    assert CURRENT in text


def test_wrong_destination_never_promotes_or_falls_back_to_old_notes(setup):
    s = setup
    s.install()
    scope = s.project.curated
    s.control.flag_wrong(s.target.memory_id, s.target.revision_id, project=scope.project, namespace=scope.namespace)
    s.payload.pop("session_id")
    assert s.recall(hooks.USER_PROMPT) == ""
    text = s.recall()
    assert OLD not in text and CURRENT not in text and OTHER in text


@pytest.mark.parametrize("event", [hooks.SESSION_START, hooks.USER_PROMPT])
@pytest.mark.parametrize("fault", ["partial", "bad_event"])
def test_untrustworthy_projection_suppresses_the_response_not_just_the_old_candidate(setup, event, fault):
    s = setup
    s.install()
    with s.store.together():
        if fault == "partial":
            s.store._connection.execute("DROP TRIGGER replacement_changed")
        else:
            s.store._connection.execute("UPDATE replacement_current SET event_seq=999999")
    assert s.recall(event) == ""


@pytest.mark.parametrize("event", [hooks.SESSION_START, hooks.USER_PROMPT])
@pytest.mark.parametrize("mutation", ["regrant", "edit"])
def test_recall_rendering_rechecks_control_and_memory_before_output(setup, event, mutation, monkeypatch):
    s = setup
    s.install()
    render = hooks._memory_line
    seen = []

    def change(*args, **kwargs):
        text = render(*args, **kwargs)
        if not seen:
            seen.append(True)
            if mutation == "regrant":
                s.control.set_connection_settings(s.cid, all_projects=False)
                s.control.set_connection_settings(s.cid, all_projects=True)
            else:
                s.store.revise(s.project.curated, s.target.memory_id, expected_revision_id=s.target.revision_id,
                               title="Changed", content="A later version", source=USER)
        return text

    monkeypatch.setattr(hooks, "_memory_line", change)
    assert s.recall(event) == ""
    assert seen


def test_project_denial_and_regrant_never_revive_old_notes(setup):
    s = setup
    s.install()
    s.control.set_connection_settings(s.cid, all_projects=False)
    assert s.recall(hooks.USER_PROMPT) == ""
    denied = s.recall()
    assert "Juniper" not in denied and CURRENT not in denied and OLD not in denied
    s.control.set_connection_settings(s.cid, all_projects=True)
    restored = s.recall()
    assert CURRENT in restored and OTHER in restored and OLD not in restored
