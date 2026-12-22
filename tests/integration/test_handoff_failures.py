# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Failures outside the tool callback also need to respect the disclosure boundary."""

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from bio_ce.storage.state_ledger import StateLedger, StateUnavailable
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from bio_ce.project_state import ProjectState, Task
from .test_project_handoff_server import START, call, desk


@pytest.mark.parametrize("phase", ["prepare", "attach"])
def test_supplementary_context_errors_are_opaque_and_do_not_retry_writes(desk, phase):
    def fail(*args):
        raise RuntimeError("synthetic sensitive detail")

    server = desk.open()
    server.prepare_state = fail if phase == "prepare" else lambda *_: fail
    with pytest.raises(ToolError) as exc:
        call(server, START, space="Alpha App")
    assert "synthetic" not in str(exc.value)
    saved = call(server, "bio_memory_create", space="Alpha App", title="Manual",
                 content="The manual uses Italian headings.", category="preference",
                 confidence="high", evidence="user_stated")
    assert saved["status"] == "created" and "project_state" not in saved


def test_actor_identity_is_connection_bound_and_not_arbitrary_text(tmp_path):
    with SQLiteMemoryStore(tmp_path / "memories.sqlite3") as store:
        ensure_schema(store, initialize=True)
        ledger = StateLedger(store, "general")
        state = ProjectState("general", (Task("key", "Review", "active"),), ())
        with store.together():
            for bad in ("codex.private", "codex.conn_FFFFFFFFFFFFFFFF", "user_app.conn_0123456789abcdef"):
                with pytest.raises(StateUnavailable):
                    ledger.append(None, state, author=bad, editor=bad, confirmed_by="user_app")
            actor = "codex.conn_0123456789abcdef"
            ledger.append(None, state, author=actor, editor=actor, confirmed_by="user_app")
        assert ledger.head().author == actor
