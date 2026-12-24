# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""MCP reads must fail closed and give actionable, content-free storage advice."""

import sqlite3

from mcp.server.mcpserver.exceptions import ToolError
import pytest

from bio_ce.control_store import ControlStore, ControlStoreError, control_database_for
from bio_ce.mcp_server import create_mcp_server
from . import test_foreign_sidecars as sidecars
from .test_live_flag_permissions import BODY, MID, TITLE, live  # noqa: F401
from .test_managed_recall import LIST, SEARCH, USER, call


class UnresolvedStartupTests(sidecars._Fixture):
    def test_unresolved_probe_preserves_wal_guidance_without_opening_the_store(self):
        with ControlStore(control_database_for(self.database)) as control:
            grant, token = control.create_grant("codex")
        self.place(self.other_wal())
        before = sidecars.files(self.database)
        server, close = create_mcp_server(self.database, connection_id=grant.connection_id,
                                          token=token, replacements=None)
        self.addCleanup(close)
        for _ in range(2):
            with self.assertRaises(ToolError) as denied:
                call(server, SEARCH, query="Live")
            message = str(denied.exception)
            self.assertIn("-wal", message)
            self.assertIn("BIO CE", message)
            for private in (str(self.root), token, "Other 1", "Live"):
                self.assertNotIn(private, message)
            self.assertEqual(sidecars.files(self.database), before)


@pytest.mark.parametrize("failure", [ControlStoreError, sqlite3.OperationalError])
@pytest.mark.parametrize("tool", [SEARCH, LIST])
def test_unavailable_marks_are_never_unmarked_results(live, monkeypatch, failure, tool):
    scope = live.general.curated
    row = live.store.add(scope, memory_id=MID, title=TITLE, content=BODY, source=USER)
    live.control.flag_wrong(MID, row.revision_id, project=scope.project, namespace=scope.namespace)
    attempted = []

    def unavailable(control):
        attempted.append(True)
        raise failure(f"{TITLE} {MID} {row.revision_id} {BODY}")

    monkeypatch.setattr(ControlStore, "open_flags", unavailable)
    args = {"query": "qxglacierbody"} if tool == SEARCH else {}
    with pytest.raises(ToolError) as denied:
        call(live.viewer, tool, **args)
    assert attempted
    # A dispatch error has the SDK's tool-name prefix. A request fence
    # stops before tool dispatch, so the message has no prefix.
    detail = "Memory storage is unavailable."
    assert str(denied.value) in {detail, f"Error executing tool {tool}: {detail}"}
