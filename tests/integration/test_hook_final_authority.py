# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Changes during question rendering must not disclose or consume a question."""

from io import StringIO
import json

import pytest

from bio_ce import flags, host_hooks as hooks
from bio_ce.control_store import MODE_READ_ONLY, ControlStore, control_database_for
from bio_ce.core.models import SourceProvenance
from bio_ce.recalls import hooks_folder, session_hash
from bio_ce.space_moves import move_memories, undo_move
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


@pytest.mark.parametrize("migrated", [False, True], ids=["ordinary", "migrated"])
@pytest.mark.parametrize("event", [hooks.SESSION_START, hooks.USER_PROMPT])
@pytest.mark.parametrize("change", ["revoke", "regrant", "undo", "location-only"])
def test_question_losing_authority_during_render_is_neither_sent_nor_counted(
        tmp_path, monkeypatch, capsys, migrated, event, change):
    for name, _ in hooks.FOREIGN_HOOK_MARKERS:
        monkeypatch.delenv(name, raising=False)
    database = tmp_path / "memories.sqlite3"
    session = "synthetic-render-change"
    payload = {"session_id": session, "prompt": "orchard", "cwd": str(tmp_path)}
    with SQLiteMemoryStore(database) as store, ControlStore(control_database_for(database)) as control:
        control.set_personal_enabled(True)
        project = control.create_space("Orchard")
        grant, token = control.create_grant("codex", mode=MODE_READ_ONLY)
        cid = grant.connection_id
        request = hooks.HookRequest(event, "codex", database, cid, token)
        if migrated:
            ensure_schema(store, initialize=True)
            with control.held_write():
                control.install_flag_cutover()
        private, visible = PERSONAL_SPACE.curated, project.curated
        assert control.space_access(cid, project)[0] and not control.space_access(cid, PERSONAL_SPACE)[0]
        row = store.add(private, title="Orchard qxheading", content="Orchard qxbody",
                        source=SourceProvenance("user-entered", "synthetic"))
        moved = move_memories(store, control, connection_id=None, source=PERSONAL_SPACE,
                              target=project, memory_ids=[row.memory_id])
        move_id = moved["moved"][0]["move_id"]
        control.flag_wrong(row.memory_id, row.revision_id, project=visible.project, namespace=visible.namespace)

        def emit():
            output = StringIO()
            assert hooks.run_hook(request, StringIO(json.dumps(payload)), output, replacements=migrated) == 0
            captured = capsys.readouterr()
            assert not captured.out and not captured.err
            return output.getvalue()

        render = hooks.flag_item
        transitioned = []

        def interrupt(chosen):
            item = render(chosen)
            if change in ("revoke", "regrant"):
                control.set_connection_settings(cid, all_projects=False)
                if change == "regrant":
                    control.set_connection_settings(cid, all_projects=True)
            elif change == "undo":
                undo_move(store, control, move_id)
            else:
                # The memory database may change independently of the control file.
                store.move(visible, private, [row.memory_id])
            transitioned.append(item["memory_id"])
            return item

        with monkeypatch.context() as patch:
            patch.setattr(hooks, "flag_item", interrupt)
            output = emit()
        # run_hook absorbs exceptions. Verify the real transition outside its exception handler.
        assert transitioned == [row.memory_id]
        if change in ("undo", "location-only"):
            assert store.read(private, row.memory_id).revision_id == row.revision_id
        else:
            assert control.space_access(cid, project)[0] is (change == "regrant")
        for marker in (row.memory_id, row.revision_id, "qxheading", "qxbody", flags.QUESTION):
            assert marker not in output
        ledger = hooks_folder(tmp_path) / hooks.QUESTIONS_FILE
        if ledger.exists():
            assert session_hash(session) not in json.loads(ledger.read_text(encoding="utf-8"))

        # Restore the original readable position without changing the flag. The same
        # conversation must still have its one question available after cancellation.
        if change in ("undo", "location-only"):
            assert store.move(private, visible, [row.memory_id]) == 1
        elif change == "revoke":
            control.set_connection_settings(cid, all_projects=True)
        context = json.loads(emit())["hookSpecificOutput"]["additionalContext"]
        assert flags.QUESTION in context and row.memory_id in context
        assert row.memory_id not in emit()
