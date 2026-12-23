# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A wrong mark follows an undone move. Both hooks must use today's read grant."""

from io import StringIO
import json
from types import SimpleNamespace

import pytest

from bio_ce import flags, host_hooks as hooks
from bio_ce.control_store import MODE_READ_ONLY, ControlStore, control_database_for
from bio_ce.core.models import SourceProvenance
from bio_ce.space_moves import move_memories, undo_move
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

USER = SourceProvenance("user-entered", "synthetic")
TITLE = "Orchard qxhiddenheading"
BODY = "Orchard notes qxhiddenbody"
PUBLIC = "Orchard qxpublic"


@pytest.fixture(params=[False, True], ids=["ordinary", "migrated"])
def case(request, tmp_path, monkeypatch, capsys):
    migrated = request.param
    for name, _ in hooks.FOREIGN_HOOK_MARKERS:
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "memories.sqlite3"
    folder = tmp_path / "orchard"
    folder.mkdir()
    with SQLiteMemoryStore(path) as store, ControlStore(control_database_for(path)) as control:
        control.set_personal_enabled(True)
        old = control.create_space("Former project")
        project = control.create_space("Current vault")
        control.link_folder(project.space_id, folder)
        grant, token = control.create_grant("codex", mode=MODE_READ_ONLY)
        cid = grant.connection_id
        if migrated:
            ensure_schema(store, initialize=True)
            with control.held_write():
                control.install_flag_cutover()
        store.add(control.space("general").curated, title=PUBLIC, content="Public notes", source=USER)

        def access(space, allowed):
            if space.is_personal:
                control.set_personal_access(cid, can_read=allowed, can_write=False)
            else:
                with control._write():
                    control._connection.execute(
                        "INSERT INTO connection_spaces(connection_id, space_id, can_read, can_write) "
                        "VALUES (?, ?, ?, 0) ON CONFLICT(connection_id, space_id) DO UPDATE SET "
                        "can_read=excluded.can_read, can_write=0", (cid, space.space_id, int(allowed)))
            scope = space.curated
            assert ((scope.project, scope.namespace) in control.readable_scopes(cid)) is allowed

        def emit(event, session):
            payload = {"session_id": session, "prompt": "orchard", "cwd": str(folder)}
            output = StringIO()
            req = hooks.HookRequest(event, "codex", path, cid, token)
            assert hooks.run_hook(req, StringIO(json.dumps(payload)), output, replacements=migrated) == 0
            captured = capsys.readouterr()
            assert not captured.out and not captured.err
            response = json.loads(output.getvalue())
            context = response["hookSpecificOutput"]["additionalContext"]
            assert PUBLIC in context  # An empty or failed hook is not a privacy success.
            assert response == {"hookSpecificOutput": {
                "hookEventName": hooks.HOOK_EVENTS[event], "additionalContext": context}}
            return context

        def marked(origin, *, undo):
            row = store.add(origin.curated, title=TITLE, content=BODY, source=USER)
            if undo:
                # The person can move out of Personal. The observing AI cannot.
                moved = move_memories(store, control, connection_id=None, source=origin,
                                      target=old, memory_ids=[row.memory_id])
                move_id = moved["moved"][0]["move_id"]
            current = store.read(old.curated, row.memory_id)
            control.flag_wrong(row.memory_id, current.revision_id, project=old.curated.project,
                               namespace=old.curated.namespace)
            if undo:
                assert undo_move(store, control, move_id)["status"] == "undone"
                assert store.read(origin.curated, row.memory_id).revision_id == row.revision_id
            return row

        yield SimpleNamespace(access=access, emit=emit, marked=marked, old=old, project=project)


def _question(text, row):
    assert text.count(flags.QUESTION) == 1
    assert text.count(TITLE) == text.count(BODY) == text.count(row.memory_id) == 1
    assert f"- {TITLE}: {BODY} [{row.memory_id}]" in text


def _absent(text, row):
    for value in (TITLE, BODY, row.memory_id, row.revision_id, flags.QUESTION):
        assert value not in text


@pytest.mark.parametrize("event", [hooks.SESSION_START, hooks.USER_PROMPT])
def test_ordinary_readable_mark_is_asked_once(case, event):
    row = case.marked(case.old, undo=False)
    _question(case.emit(event, "ordinary-mark"), row)
    _absent(case.emit(event, "ordinary-mark"), row)


@pytest.mark.parametrize("event", [hooks.SESSION_START, hooks.USER_PROMPT])
@pytest.mark.parametrize("personal", [True, False], ids=["personal", "restricted-project"])
def test_undo_uses_current_location_without_spending_a_denied_question(case, event, personal):
    origin = PERSONAL_SPACE if personal else case.project
    case.access(origin, True)
    case.access(origin, False)
    case.access(case.old, True)
    before = case.emit(event, "baseline")
    row = case.marked(origin, undo=True)
    denied = case.emit(event, "same-conversation")
    _absent(denied, row)
    assert denied == before  # Includes counts, notices and any other hint of existence.

    case.access(case.old, False)
    case.access(origin, True)
    _question(case.emit(event, "same-conversation"), row)
    _absent(case.emit(event, "same-conversation"), row)
    case.access(origin, False)
    case.access(case.old, True)
    assert case.emit(event, "after-revocation") == before
