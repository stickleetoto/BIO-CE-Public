# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""An interrupted move must not be repeated just to repair a rejected history commit."""

from contextlib import ExitStack, closing, contextmanager
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from bio_ce import mcp_server
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.desktop import DesktopMemoryService
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from .test_managed_recall import USER, call
from .test_owner_commit_restart import reject_commit
from .test_write_outcome import assert_uncertain, desk  # noqa: F401


@pytest.mark.parametrize("undo", [False, True], ids=["move", "undo"])
@pytest.mark.parametrize("after", ["rollback", "peer", "already-committed"])
def test_failed_history_commit_keeps_the_original_event_identity(tmp_path, monkeypatch, undo, after):
    path = tmp_path / "synthetic" / "memories.sqlite3"
    with closing(DesktopMemoryService(path)) as app, ControlStore(control_database_for(path)) as ctl:
        ensure_schema(app._store, initialize=True)
        with ctl.held_write():
            ctl.install_flag_cutover()
        source, target = ctl.space("general"), ctl.create_space("Willow")
        row = app.add(title="Plan", content="Synthetic item.", source_ref="fixture")
        key = row.memory_id
        if undo:
            first = app.move_to_space(ctl, [key], source, target)["moved"][0]["move_id"]
            source, target = target, source
        original = ctl.held_write
        denied, captured = [], []

        @contextmanager
        def fail():
            if after == "already-committed":
                with original():
                    yield
                    captured.append(ctl.space_moves_of(key)[-1])
                raise sqlite3.OperationalError("synthetic error after commit")
            try:
                with reject_commit(ctl._connection, denied), original():
                    yield
                    captured.append(ctl.space_moves_of(key)[-1])
            except sqlite3.DatabaseError:
                if after == "peer":
                    # Even a round trip with unchanged text invalidates an in-memory receipt.
                    with SQLiteMemoryStore(path) as peer:
                        assert peer.move(target.curated, source.curated, [key]) == 1
                        assert peer.move(source.curated, target.curated, [key]) == 1
                raise

        with monkeypatch.context() as patch:
            patch.setattr(ctl, "held_write", fail)
            with pytest.raises(sqlite3.DatabaseError):
                if undo:
                    app.undo_space_move(ctl, first)
                else:
                    app.move_to_space(ctl, [key], source, target)
        event, = captured
        assert denied == ([] if after == "already-committed" else ["COMMIT"])
        assert not ctl._connection.in_transaction and not app._store._connection.in_transaction

    with SQLiteMemoryStore(path) as store, ControlStore(control_database_for(path)) as ctl:
        assert store.read(target.curated, key).revision_id == row.revision_id
        history = ctl.space_moves_of(key)
        recorded = after != "peer"
        assert len(history) == int(undo) + int(recorded)
        if recorded:
            assert history[-1] == event
        if undo:
            assert history[0]["undone_by"] == (event["move_id"] if recorded else None)
        else:
            assert len([r for r in ctl.recent_activity() if r.action == "space-move"]) == int(recorded)


_REOPEN_MOVES = """
import json, sqlite3, sys
src, path, keys = json.load(sys.stdin)
sys.path.insert(0, src)
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

with SQLiteMemoryStore(path, read_only=True) as store, ControlStore(
        control_database_for(path), read_only=True) as control:
    rows = []
    for key in keys:
        moves = control.space_moves_of(key)
        rows.append([store.location(key), [[m['to_project'], m['to_namespace']] for m in moves]])
    print(json.dumps([sqlite3.sqlite_version, rows]))
"""


def test_reopened_move_locations_and_history_agree_after_denied_control_commit(desk, monkeypatch):
    """Reject the real control COMMIT. This exercises rollback, not power loss or hard termination."""
    source = desk.control.space("general")
    target = desk.control.create_space("Willow")
    with SQLiteMemoryStore(desk.path) as store:
        other = store.add(source.curated, title="Second task", content="Synthetic checklist.", source=USER)
    keys = [desk.seed.memory_id, other.memory_id]
    original = ControlStore.held_write
    denied, staged = [], []

    @contextmanager
    def interrupt(control):
        with reject_commit(control._connection, denied), original(control):
            yield
            # The memory transaction is now closed. The history transaction is still open.
            with SQLiteMemoryStore(desk.path, read_only=True) as reader:
                staged.extend((reader.location(key), len(control.space_moves_of(key))) for key in keys)

    with ExitStack() as stack:
        server, close = mcp_server.create_mcp_server(desk.path, connection_id=desk.cid, token=desk.token)
        stack.callback(close)
        with monkeypatch.context() as patch, pytest.raises(mcp_server.ToolError) as error:
            patch.setattr(ControlStore, "held_write", interrupt)
            call(server, "bio_memory_move", memory_ids=keys, space=source.display_name, to_space=target.display_name)
    assert denied == ["COMMIT"]
    destination = (target.curated.project, target.curated.namespace)
    assert staged == [(destination, 1)] * len(keys)
    assert_uncertain(str(error.value).lower())

    # A normally exiting reader sees only durable rows. Pass no grant token to the child.
    data = [str(Path(mcp_server.__file__).resolve().parents[1]), str(desk.path), keys]
    child = subprocess.run([sys.executable, "-I", "-B", "-c", _REOPEN_MOVES], input=json.dumps(data),
                           capture_output=True, text=True, check=True)
    version, rows = json.loads(child.stdout)
    assert version == sqlite3.sqlite_version
    initial = [source.curated.project, source.curated.namespace]
    # Do not bless a durable move with missing history merely because the caller got an uncertain reply.
    assert rows in ([[initial, []]] * len(keys), [[list(destination), [list(destination)]]] * len(keys)), rows
