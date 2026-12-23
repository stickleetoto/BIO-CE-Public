# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Synthetic MCP writers sharing one grant."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import timedelta
from threading import Barrier
from types import SimpleNamespace

import pytest

from bio_ce import mcp_server
from bio_ce.auto_memory import MAX_WRITES_PER_HOUR
from bio_ce.control_store import ControlStore
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from .test_managed_recall import USER, call
from .test_marked_move_boundary import before_control_lock
from .test_write_outcome import arguments, desk  # noqa: F401


def _server(stack, desk):
    server, close = mcp_server.create_mcp_server(desk.path, connection_id=desk.cid, token=desk.token)
    stack.callback(close)
    return server


@pytest.mark.parametrize("remaining,accepted,code", [(MAX_WRITES_PER_HOUR, 3, "brake"), (2, 2, "rate_limited")])
def test_five_servers_share_the_retraction_brake_and_hourly_cap(desk, monkeypatch, remaining, accepted, code):
    ctl = desk.control
    scope = ctl.space("general").curated
    with ctl.held_write():
        for _ in range(MAX_WRITES_PER_HOUR - remaining):
            ctl.record(host="codex", connection_id=desk.cid, action="create", outcome="created")
    with SQLiteMemoryStore(desk.path) as store:
        targets = [desk.seed] + [store.add(scope, title=f"Plan {n}", content=f"Weekly task {n}", source=USER)
                                 for n in range(4)]

    # All initial reads must finish before any of these five independent handles can take the writer lock.
    ready = Barrier(5, timeout=15)
    original = ControlStore.held_write

    @contextmanager
    def together(control):
        ready.wait()
        with original(control):
            yield

    def retract(server, row):
        return call(server, "bio_memory_retract", memory_id=row.memory_id, expected_revision_id=row.revision_id)

    with ExitStack() as stack:
        servers = [_server(stack, desk) for _ in targets]
        with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=5) as pool:
            patch.setattr(ControlStore, "held_write", together)
            answers = list(pool.map(retract, servers, targets))

    changed = set()
    for row, answer in zip(targets, answers, strict=True):
        assert answer["memory_id"] == row.memory_id
        if answer["status"] == "retracted":
            changed.add(row.memory_id)
        else:
            assert (answer["status"], answer["code"]) == ("refused", code)
    assert len(changed) == accepted
    assert ("retract" in ctl.brakes(desk.cid)) == (code == "brake")
    assert ctl.writes_since(desk.cid, timedelta(hours=1)) == MAX_WRITES_PER_HOUR - remaining + accepted
    audit = ctl._connection.execute(
        "SELECT memory_id FROM audit_log WHERE connection_id=? AND action='retract' AND outcome='retracted'",
        (desk.cid,)).fetchall()
    assert sorted(row[0] for row in audit) == sorted(changed)
    with SQLiteMemoryStore(desk.path, read_only=True) as reader:
        assert reader.count_current(scope) == 5 - accepted
        for row in targets:
            history = reader.revisions_of([row.memory_id])[row.memory_id]
            assert history[0].revision_id == row.revision_id
            assert [r.kind.value for r in history] == (
                ["assertion", "retraction"] if row.memory_id in changed else ["assertion"])


@pytest.mark.parametrize("action", ["create", "update", "retract"])
@pytest.mark.parametrize("event", ["revoke", "rotate", "deny_space"])
def test_live_write_authority_after_initial_lookup(desk, monkeypatch, action, event):
    ctl = desk.control
    project = ctl.create_space("Maple")
    with SQLiteMemoryStore(desk.path) as store, ExitStack() as stack:
        seed = store.add(project.curated, title="Original plan", content="Original synthetic task.", source=USER)
        server = _server(stack, desk)
        changes = {
            "revoke": lambda: ctl.revoke(desk.cid),
            "rotate": lambda: ctl.reissue_token(desk.cid),
            "deny_space": lambda: ctl.set_connection_settings(desk.cid, all_projects=False),
        }
        fired = before_control_lock(monkeypatch, SimpleNamespace(peer=ctl), changes[event])
        args = arguments(SimpleNamespace(seed=seed), action)
        args["space"] = project.display_name
        with pytest.raises(mcp_server.ToolError) as error:
            call(server, "bio_memory_" + action, **args)
        assert fired == [True]
        assert "may have been saved" not in str(error.value).lower()
        assert store.read(project.curated, seed.memory_id).revision_id == seed.revision_id
        assert store._connection.execute("SELECT COUNT(*) FROM revisions").fetchone()[0] == 2
        assert ctl.writes_since(desk.cid, timedelta(hours=1)) == 0


def test_new_mark_before_create_lock_suppresses_the_similar_notice(desk, monkeypatch):
    # There is no existing head to edit on create. The marked candidate is not a recommendation.
    ctl = desk.control
    scope = ctl.space("general").curated

    def mark():
        ctl.flag_wrong(desk.seed.memory_id, desk.seed.revision_id, project=scope.project, namespace=scope.namespace)

    with ExitStack() as stack:
        server = _server(stack, desk)
        fired = before_control_lock(monkeypatch, SimpleNamespace(peer=ctl), mark)
        answer = call(server, "bio_memory_create", **arguments(desk, "create"))
    assert fired == [True] and ctl.open_flags()[0]["memory_id"] == desk.seed.memory_id
    assert answer["status"] == "created"
    assert "similar" not in answer
    assert all(value not in repr(answer) for value in (desk.seed.memory_id, desk.seed.revision_id, desk.seed.content))
