# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A failed control COMMIT does not, by itself, authorize a receipt identifying a memory."""

from contextlib import contextmanager
import re
import sqlite3
from types import SimpleNamespace

import pytest

from bio_ce import mcp_server
from bio_ce.control_store import ControlStore, MODE_PAUSED
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from tests.integration.test_managed_recall import USER, call
from tests.integration.test_owner_commit_restart import reject_commit
from tests.integration.test_write_outcome import ORIGINAL, REVISED, arguments, assert_uncertain, desk  # noqa: F401


def _invoke(desk, monkeypatch, action, event, *, managed=True):
    peer = desk.control
    space = peer.create_space("Orchard")
    with SQLiteMemoryStore(desk.path) as store:
        seed = store.add(space.curated, title="Weekly plan", content=ORIGINAL, source=USER)
    options = arguments(SimpleNamespace(seed=seed), action)
    options["space"] = space.display_name
    held, together, record = ControlStore.held_write, SQLiteMemoryStore.together, ControlStore.record
    attempted, denied = [], []

    def capture(control, **fields):
        if fields["action"] == action and fields["outcome"] in ("created", "updated", "retracted"):
            attempted.append((fields["memory_id"], fields["revision_id"]))
        return record(control, **fields)

    @contextmanager
    def reject_memory(store):
        with reject_commit(store._connection, denied), together(store):
            yield

    @contextmanager
    def reject_control(control):
        try:
            with reject_commit(control._connection, denied), held(control):
                yield
        except sqlite3.DatabaseError:
            # The real control rollback is complete. A peer changes the disclosure boundary
            # before the failed call can construct an error message.
            (mid, rid), = attempted
            if event == "revoke":
                peer.revoke(desk.cid)
            elif event == "rotate":
                peer.reissue_token(desk.cid)
            elif event == "pause":
                peer.set_mode(desk.cid, MODE_PAUSED)
            elif event == "deny_space":
                peer.set_connection_settings(desk.cid, all_projects=False)
            elif event == "replace":
                with SQLiteMemoryStore(desk.path) as other:
                    other.revise(space.curated, mid, expected_revision_id=rid, title="Later decision",
                                 content="A later and different synthetic update.", source=USER)
            elif event == "move":
                from bio_ce.spaces import PERSONAL_SPACE

                peer.set_personal_enabled(True)
                with SQLiteMemoryStore(desk.path) as other:
                    assert other.move(space.curated, PERSONAL_SPACE.curated, [mid]) == 1
            else:
                assert event == "unchanged"
            raise

    server, close = mcp_server.create_mcp_server(desk.path, connection_id=desk.cid, token=desk.token,
                                                replacements=managed)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(ControlStore, "record", capture)
            if event == "rollback":
                patch.setattr(SQLiteMemoryStore, "together", reject_memory)
            else:
                patch.setattr(ControlStore, "held_write", reject_control)
            with pytest.raises(mcp_server.ToolError) as error:
                call(server, "bio_memory_" + action, **options)
    finally:
        close()

    (mid, rid), = attempted
    assert denied == ["COMMIT"]
    with SQLiteMemoryStore(desk.path, read_only=True) as reader:
        rows = reader.revisions_of([mid])[mid]
        assert sum(row.revision_id == rid for row in rows) == int(event != "rollback")
        if event == "replace":
            assert rows[-1].previous_revision_id == rid
        else:
            assert rows[-1].revision_id == (seed.revision_id if event == "rollback" else rid)
    message = str(error.value)
    if event != "rollback":
        assert_uncertain(message.lower())
    assert all(value not in message for value in
               (ORIGINAL, REVISED, seed.revision_id, space.display_name, desk.token, "not authorized"))
    return message, rid


@pytest.mark.parametrize("managed", [False, True], ids=["legacy", "managed"])
@pytest.mark.parametrize("action", ["create", "update"])
def test_only_the_reopened_readable_head_can_be_named_after_control_commit_denial(
        desk, monkeypatch, managed, action):
    message, rid = _invoke(desk, monkeypatch, action, "unchanged", managed=managed)
    assert re.findall(r"rev_[0-9a-f]{64}", message) == [rid]


@pytest.mark.parametrize("event", ["revoke", "rotate", "pause", "deny_space", "replace", "move", "rollback"])
def test_changed_or_uncommitted_target_gets_no_identifier(desk, monkeypatch, event):
    message, _ = _invoke(desk, monkeypatch, "update", event)
    assert "mem_" not in message and "rev_" not in message


def test_a_retracted_head_is_not_readable_evidence_for_an_error_receipt(desk, monkeypatch):
    message, _ = _invoke(desk, monkeypatch, "retract", "unchanged")
    assert "mem_" not in message and "rev_" not in message
