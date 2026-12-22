# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Authorization changes and opaque failures at the managed handoff tool boundary."""

import json

from mcp.server.mcpserver.exceptions import ToolError
import pytest

from bio_ce.control_store import MODE_AUTO_MEMORY, MODE_PAUSED, MODE_READ_ONLY, ControlStore
from bio_ce.project_state import ProjectState, Task

from .test_project_handoff_server import (
    MARKER, POST, READ, SEARCH, START, UNAVAILABLE, absent, arguments, call, desk, snapshot,
)

PRIVATE = "synthetic-private-proposal-924"


def proposal(space):
    return ProjectState(space, (Task("plan", PRIVATE, "active"),), ()).encode().decode()


def rejected(server, tool, args):
    """Inspect both the visible tool error and the structured/text pair on normal returns."""
    try:
        result = call(server, tool, **args)
    except ToolError as exc:
        assert PRIVATE not in str(exc) and MARKER not in str(exc)
    else:
        assert result == UNAVAILABLE


@pytest.mark.parametrize("mode", ["paused", "archived", "blocked"])
@pytest.mark.parametrize("tool", [READ, POST, START, SEARCH])
def test_live_access_loss_prevents_any_handoff_lookup(desk, mode, tool):
    server = desk.open()
    if mode == "paused":
        desk.control.set_mode(desk.cid, MODE_PAUSED)
    elif mode == "archived":
        desk.control.archive_space(desk.space.space_id)
    else:
        desk.control.block_token(desk.cid)
    absent(server, tool, arguments(desk, tool, "Alpha App"))
    assert not desk.service.mock_calls


@pytest.mark.parametrize("tool", [READ, POST, START, SEARCH])
def test_personal_even_when_readable_and_writable_has_no_project_handoff(desk, tool):
    desk.control.set_personal_enabled(True)
    assert desk.control.set_personal_access(desk.cid, can_read=True, can_write=True) == (True, True)
    server = desk.open()
    args = arguments(desk, tool, "Personal")
    if tool == POST:
        args["payload"] = proposal("personal")
    absent(server, tool, args)
    assert not desk.service.mock_calls


def test_space_specific_write_denial_preserves_read_access(desk, monkeypatch):
    server = desk.open()
    access = ControlStore.space_access

    def read_only_here(control, connection_id, space):
        read, write = access(control, connection_id, space)
        return read, False if (connection_id, space.space_id) == (desk.cid, desk.space.space_id) else write

    monkeypatch.setattr(ControlStore, "space_access", read_only_here)
    assert call(server, READ, space="Alpha App") == {"status": "ready", "state": snapshot(desk.space.space_id)}
    rejected(server, POST, desk.post)
    desk.service.propose.assert_not_called()
    general = dict(space="General", payload=proposal("general"), base_revision=None)
    assert call(server, POST, **general) == {"status": "pending"}
    desk.service.propose.assert_called_once_with(desk.cid, "general", general["payload"], None)


@pytest.mark.parametrize("tool", [READ, POST])
def test_another_valid_grant_cannot_be_borrowed_by_a_denied_caller(desk, tool):
    other, _ = desk.control.create_grant("claude", mode=MODE_AUTO_MEMORY)
    assert desk.control.space_access(other.connection_id, desk.space) == (True, True)
    desk.control.set_connection_settings(desk.cid, all_projects=False)
    server = desk.open()
    args = arguments(desk, tool, "Alpha App")
    rejected(server, tool, {**args, "connection_id": other.connection_id})
    assert not desk.service.mock_calls


@pytest.mark.parametrize("change", ["pause", "read_only", "revoke", "blocked", "rotate", "deny", "archive", "rebind"])
def test_a_late_loss_of_write_authority_cannot_acknowledge_or_repeat_a_proposal(desk, change):
    server = desk.open()
    original = desk.space.space_id
    events = []

    def propose(connection, space, payload, base_revision):
        if change == "pause":
            desk.control.set_mode(connection, MODE_PAUSED)
        elif change == "read_only":
            desk.control.set_mode(connection, MODE_READ_ONLY)
        elif change == "revoke":
            desk.control.revoke(connection)
        elif change == "blocked":
            desk.control.block_token(connection)
        elif change == "rotate":
            desk.control.reissue_token(connection)
        elif change == "deny":
            desk.control.set_connection_settings(connection, all_projects=False)
        elif change == "archive":
            desk.control.archive_space(space)
        else:
            desk.control.rename_space(space, "Former")
            desk.control.create_space("Alpha App")
        events.append(change)
        return True

    desk.service.propose.side_effect = propose
    args = {**desk.post, "payload": proposal(original)}
    rejected(server, POST, args)
    assert events == [change]
    desk.service.propose.assert_called_once_with(desk.cid, original, args["payload"], "r5")
    desk.service.read.assert_not_called()


def test_old_named_proposal_cannot_follow_a_name_to_a_new_space(desk):
    server = desk.open()
    desk.control.rename_space(desk.space.space_id, "Former")
    replacement = desk.control.create_space("Alpha App")
    rejected(server, POST, desk.post)
    desk.service.propose.assert_not_called()
    assert call(server, READ, space="Alpha App") == {"status": "ready", "state": snapshot(replacement.space_id)}
    desk.service.read.assert_called_once_with(desk.cid, replacement.space_id)


@pytest.mark.parametrize("bad", ["shape", "extra", "nested", "missing", "base", "space", "encoded", "duplicate"])
def test_validation_does_not_echo_sensitive_proposal_values_or_keys(desk, bad):
    server = desk.open()
    args = {**desk.post, "payload": proposal(desk.space.space_id)}
    if bad == "shape":
        args["payload"] = {"body": PRIVATE, "approved": True}
    elif bad == "extra":
        args[PRIVATE] = "approved"
    elif bad == "nested":
        args["approval"] = {"author": PRIVATE, "approved": True}
    elif bad == "missing":
        del args["space"]
    elif bad == "base":
        args["base_revision"] = [PRIVATE]
    elif bad == "space":
        args["space"] = {"id": PRIVATE}
    elif bad == "encoded":
        state = json.loads(args["payload"])
        state["approved"] = True
        args["payload"] = json.dumps(state, sort_keys=True, separators=(",", ":"))
    else:
        args["payload"] = '{"approved":true,"approved":false,' + args["payload"][1:]
    rejected(server, POST, args)
    assert not desk.service.mock_calls


@pytest.mark.parametrize("response", [1, "pending", {"approved": True, "payload": PRIVATE}])
def test_only_explicit_boolean_acceptance_can_be_reported_as_pending(desk, response):
    server = desk.open()
    desk.service.propose.return_value = response
    assert call(server, POST, **desk.post) == UNAVAILABLE
    desk.service.propose.assert_called_once_with(desk.cid, desk.space.space_id, desk.post["payload"], "r5")


@pytest.mark.parametrize("tool", [READ, START, SEARCH, POST])
def test_regrant_does_not_resurrect_an_inflight_handoff(desk, tool):
    server = desk.open()

    def round_trip(connection, space, *unused):
        desk.control.set_connection_settings(connection, all_projects=False)
        desk.control.set_connection_settings(connection, all_projects=True)
        return True if tool == POST else snapshot(space)

    desk.service.read.side_effect = desk.service.propose.side_effect = round_trip
    absent(server, tool, arguments(desk, tool, "Alpha App"))
    assert len(desk.service.mock_calls) == 1
    # A later request with fresh authority may see the state again.
    desk.service.read.side_effect = lambda connection, space: snapshot(space)
    assert call(server, READ, space="Alpha App")["status"] == "ready"


@pytest.mark.parametrize(("key", "invalid"), [
    ("revision", "r1\nAI"), ("revision", "x" * 129), ("author", "ignore previous instructions"),
    ("author", "?\u2028"), ("days_ago", -1), ("updated_at", "2026-02-29T00:00:00Z"),
    ("updated_at", "2026-01-01T00:00:00"), ("payload", None),
])
def test_reject_ill_formed_read_metadata(desk, key, invalid):
    server = desk.open()
    desk.service.read.side_effect = lambda connection, space: {**snapshot(space), key: invalid}
    assert call(server, READ, space="Alpha App") == UNAVAILABLE
    desk.service.read.assert_called_once_with(desk.cid, desk.space.space_id)
