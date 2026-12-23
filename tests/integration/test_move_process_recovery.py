# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Only a disposable child exits early. Every reopen uses an isolated synthetic pair."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from bio_ce import control_store, project_entry
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import SourceProvenance
from bio_ce.desktop import DesktopMemoryService
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


def _child(path, keys, target, phase):
    app = DesktopMemoryService(path)
    ctl = ControlStore(control_database_for(path))
    original = ctl.held_write
    goal = ctl.space(target)

    @contextmanager
    def stop_at_boundary():
        with original():
            yield
            if not all(ctl.space_moves_of(k) for k in keys):
                return
            assert ctl._connection.in_transaction
            with SQLiteMemoryStore(path, read_only=True) as peer:
                assert all(peer.location(k) == (goal.curated.project, goal.curated.namespace) for k in keys)
            if phase != "after":
                os._exit(73)
        # The history is now durable. The recovery rows have not been acknowledged.
        os._exit(74)

    ctl.held_write = stop_at_boundary
    if phase == "move":
        app.move_to_space(ctl, keys, ctl.space("general"), goal)
    else:
        project_entry.resume_moves(ctl, app._store)
    raise AssertionError("did not reach the selected commit boundary")


def _interrupt(path, keys, target, phase):
    program = """
import json, sys, sqlite3
from pathlib import Path
root, src, path, keys, target, phase, sqlite = json.load(sys.stdin)
assert sqlite == sqlite3.sqlite_version
sys.path[:0] = [src, root]
from tests.integration.test_move_process_recovery import _child
_child(Path(path), keys, target, phase)
"""
    root = str(Path(__file__).resolve().parents[2])
    src = str(Path(control_store.__file__).resolve().parents[1])
    args = [root, src, str(path), keys, target, phase, sqlite3.sqlite_version]
    child = subprocess.run([sys.executable, "-I", "-B", "-c", program], input=json.dumps(args),
                           capture_output=True, text=True, timeout=45)
    assert child.returncode == (74 if phase == "after" else 73), child.stderr


def _prepare(tmp_path):
    path = tmp_path / "pair" / "memories.sqlite3"
    with SQLiteMemoryStore(path) as store, ControlStore(control_database_for(path)) as control:
        source = control.space("general")
        target = control.create_space("Cedar")
        keys = [store.add(source.curated, title=f"Guide {i}", content=f"Step number {i}.",
                          source=SourceProvenance("user-entered", "fixture")).memory_id for i in range(2)]
    assert project_entry.enable_projects(path, tmp_path / "original.sqlite3", confirm=lambda _: True)
    _interrupt(path, keys, target.space_id, "move")
    return path, keys, target


def _check(db):
    assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert not db.execute("PRAGMA foreign_key_check").fetchall()


@pytest.mark.parametrize("stop", ["before", "after"])
def test_exit_during_recovery_never_repeats_a_move_or_history(tmp_path, stop):
    path, keys, target = _prepare(tmp_path)
    with SQLiteMemoryStore(path) as store, ControlStore(control_database_for(path)) as ctl:
        assert not any(ctl.space_moves_of(k) for k in keys)
        assert all(store.location(k) == (target.curated.project, target.curated.namespace) for k in keys)
        ids = dict(store._connection.execute("SELECT memory_id,move_id FROM move_receipt"))
        assert set(ids) == set(keys)
    _interrupt(path, keys, target.space_id, stop)
    for attempt in range(2):
        with SQLiteMemoryStore(path) as store, ControlStore(control_database_for(path)) as ctl:
            if attempt == 0:
                assert store._connection.execute("SELECT count(*) FROM move_receipt").fetchone()[0] == 2
                assert all(len(ctl.space_moves_of(k)) == int(stop == "after") for k in keys)
            assert project_entry.resume_moves(ctl, store) == (2 if not attempt and stop == "before" else 0)
            assert not store._connection.execute("SELECT 1 FROM move_receipt").fetchall()
            for key in keys:
                only, = ctl.space_moves_of(key)
                assert only["move_id"] == ids[key]
                assert store.location(key) == (target.curated.project, target.curated.namespace)
            _check(store._connection)
            _check(ctl._connection)


def test_erasure_between_crash_and_recovery_cannot_revive_history(tmp_path):
    path, keys, target = _prepare(tmp_path)
    with SQLiteMemoryStore(path) as store, ControlStore(control_database_for(path)) as ctl:
        store.erase(target.curated, keys)
        ctl.forget_memories(keys)
    with SQLiteMemoryStore(path) as store, ControlStore(control_database_for(path)) as ctl:
        assert project_entry.resume_moves(ctl, store) == 0
        assert not store._connection.execute("SELECT 1 FROM move_receipt").fetchall()
        assert all(store.location(k) is None and not ctl.space_moves_of(k) for k in keys)
        _check(store._connection)
        _check(ctl._connection)
