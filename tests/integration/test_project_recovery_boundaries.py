# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Synthetic restore boundaries. No real crash, installed application or user data."""

from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
from types import SimpleNamespace

import pytest

from bio_ce import desktop
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.storage.backup import BackupError, PAIR_MATCHED, check_pair, pair_path
from bio_ce.storage.project_schema import ensure_schema


@pytest.fixture
def snapshots(tmp_path):
    path = tmp_path / "local" / "memories.sqlite3"
    with closing(desktop.DesktopMemoryService(path)) as app, ControlStore(control_database_for(path)) as control:
        with control.held_write():
            control.install_flag_cutover()
        ensure_schema(app._store, initialize=True)
        app.add(title="First", content="One", source_ref="synthetic")
        first = app.create_backup(tmp_path / "first.sqlite3")
        app.add(title="Second", content="Two", source_ref="synthetic")
        second = app.create_backup(tmp_path / "second.sqlite3")
        latest = app.add(title="Third", content="Three", source_ref="synthetic")
        yield SimpleNamespace(path=path, app=app, control=control, first=first, second=second,
                              latest=latest, identity=path.stat().st_ino)


def assert_original(p):
    assert p.path.stat().st_ino == p.identity
    assert p.app.read(p.latest.memory_id).revision_id == p.latest.revision_id
    assert not p.control._connection.execute("SELECT 1 FROM audit_log WHERE action='restore'").fetchone()


@pytest.mark.parametrize("problem", ["read_only", "unreadable_queue"])
def test_control_merge_failure_does_not_install_unreconciled_memories(snapshots, problem):
    p = snapshots
    if problem == "unreadable_queue":
        with closing(sqlite3.connect(pair_path(p.first), isolation_level=None)) as pair:
            pair.execute("INSERT INTO curation_items(created_at,action,memory_ids_json,status) "
                         "VALUES ('2026-12-01T00:00:00Z','discard','[','pending')")
        assert check_pair(p.first)[0] == PAIR_MATCHED
    with ControlStore(control_database_for(p.path), read_only=problem == "read_only") as authority:
        with pytest.raises(BackupError):
            p.app.restore_backup(p.first, control=authority)
    assert_original(p)


def test_safety_snapshot_must_cover_the_last_write_before_replacement(snapshots, monkeypatch):
    p = snapshots
    stage = desktop.stage_restore
    added = []

    def write_after_safety(*args, **kwargs):
        added.append(p.app.add(title="Last", content="Concurrent update", source_ref="synthetic"))
        return stage(*args, **kwargs)

    monkeypatch.setattr(desktop, "stage_restore", write_after_safety)
    with pytest.raises(BackupError):
        p.app.restore_backup(p.first, control=p.control)
    assert_original(p)
    assert p.app.read(added[0].memory_id).revision_id == added[0].revision_id


def test_another_matched_pair_cannot_replace_the_selected_pair_during_restore(snapshots, monkeypatch):
    p = snapshots
    stage = desktop.stage_restore

    def swap_pair(source, directory):
        shutil.copyfile(p.second, source)
        shutil.copyfile(pair_path(p.second), pair_path(source))
        assert check_pair(source)[0] == PAIR_MATCHED
        return stage(source, directory)

    monkeypatch.setattr(desktop, "stage_restore", swap_pair)
    with pytest.raises(BackupError):
        p.app.restore_backup(p.first, control=p.control)
    assert_original(p)


def test_failed_file_replacement_cannot_publish_restore_audit(snapshots, monkeypatch):
    p = snapshots
    original = desktop.os.replace

    def interrupted(source, destination):
        if Path(destination) == p.path:
            raise OSError("synthetic replacement interruption")
        return original(source, destination)

    monkeypatch.setattr(desktop.os, "replace", interrupted)
    with pytest.raises((BackupError, OSError)):
        p.app.restore_backup(p.first, control=p.control)
    assert_original(p)
    assert not list(p.path.parent.glob(".bio-ce-restore-*.sqlite3"))


def test_failed_control_commit_after_swap_closes_the_uncertain_service(snapshots, monkeypatch):
    from contextlib import contextmanager

    p = snapshots
    original = p.control.held_write

    @contextmanager
    def interrupted():
        with original():
            yield
            raise sqlite3.OperationalError("synthetic control commit failure")

    monkeypatch.setattr(p.control, "held_write", interrupted)
    with pytest.raises(BackupError, match="Restore could not be confirmed"):
        p.app.restore_backup(p.first, control=p.control)
    assert p.path.stat().st_ino != p.identity
    with pytest.raises(RuntimeError, match="closed"):
        p.app.count()
    assert not p.control._connection.execute("SELECT 1 FROM audit_log WHERE action='restore'").fetchone()
    safety = [file for file in (p.path.parent / "backups").glob("auto-before-restore-*.sqlite3")
              if not file.name.endswith(".control.sqlite3")]
    assert len(safety) == 1 and check_pair(safety[0])[0] == PAIR_MATCHED
