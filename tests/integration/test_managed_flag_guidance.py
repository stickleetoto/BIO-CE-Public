# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Read-only flag suggestions must use the same current-history boundary as recall."""

from types import SimpleNamespace

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from bio_ce import mcp_server
from bio_ce.control_store import MODE_AUTO_MEMORY
from .test_managed_recall import call, desk  # noqa: F401


@pytest.mark.parametrize("which,expected", [("d", "user_action_required"), ("a", "no_flag")])
def test_managed_suggestion_requires_a_current_mark_and_cannot_clear_it(desk, which, expected):
    desk.control.set_mode(desk.cid, MODE_AUTO_MEMORY)
    target = getattr(desk, which)
    desk.control.flag_wrong(target.memory_id, target.revision_id,
                            project=desk.scope.project, namespace=desk.scope.namespace)
    before = tuple(desk.control.open_flags())
    server = desk.open(replacements=True)
    result = call(server, "bio_memory_resolve_flag", memory_id=target.memory_id, outcome="kept")
    assert result["status"] == expected
    if expected == "no_flag":
        assert result == {"status": "no_flag", "memory_id": target.memory_id}
    assert tuple(desk.control.open_flags()) == before


@pytest.mark.parametrize("tool", ["bio_memory_create", "bio_memory_update", "bio_memory_retract"])
def test_frozen_pre_migration_server_cannot_use_an_old_write_path_after_opt_in(desk, monkeypatch, tool):
    desk.control.set_mode(desk.cid, MODE_AUTO_MEMORY)
    monkeypatch.setattr(mcp_server, "sys", SimpleNamespace(frozen=True))
    server = desk.open()
    args = {"space": "Woodland"}
    if tool != "bio_memory_create":
        args.update(memory_id=desk.d.memory_id, expected_revision_id=desk.d.revision_id)
    if tool != "bio_memory_retract":
        args.update(title="Local tracking", content="The user chose the CSV format for reports.",
                    evidence="user_stated", confidence="high")
        if tool == "bio_memory_create":
            args["category"] = "preference"
        else:
            args["change_type"] = "correction"
    # change_mark also includes the wall clock. Compare revision high-water
    # and the independent connection's SQLite data_version instead.
    before = desk.store.change_mark()[0], desk.store.data_version()
    with pytest.raises(ToolError):
        call(server, tool, **args)
    assert (desk.store.change_mark()[0], desk.store.data_version()) == before
