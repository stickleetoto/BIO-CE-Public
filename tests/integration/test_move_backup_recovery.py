# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A backup can finish a proven move log but cannot grant access or infer a missing event."""

from contextlib import closing
from types import SimpleNamespace

import pytest

from bio_ce.control_store import MODE_PAUSED
from bio_ce.desktop import DesktopMemoryService
from bio_ce.space_moves import undo_move
from bio_ce.storage import backup, move_commit, move_receipts
from bio_ce.webview.bridge import Bridge, Context
from tests.integration.test_move_receipts_durable import USER, add, move, pending, project, split  # noqa: F401


pytestmark = pytest.mark.data_safety


@pytest.mark.parametrize("automatic", [False, True])
@pytest.mark.parametrize("undo", [False, True])
def test_backup_reconciles_only_the_proven_history_once_and_is_restorable(project, monkeypatch, automatic, undo):
    p = project
    row, target = add(p), p.control.create_space("Second")
    if undo:
        with move_commit.move_write(p.control, p.store):
            first = move(p, row, target)
        with split(p, monkeypatch):
            assert undo_move(p.store, p.control, first)["status"] == "undone"
            expected = p.control.space_moves_of(row.memory_id)
    else:
        with split(p, monkeypatch):
            first = move(p, row, target)
            expected = p.control.space_moves_of(row.memory_id)
    assert pending(p.store)
    where = p.space.curated if undo else target.curated
    with closing(DesktopMemoryService(p.path)) as app:
        saved = (app.automatic_backup("before-move", control=p.control) if automatic
                 else app.create_backup(p.path.parent / "manual.sqlite3"))
        assert backup.check_pair(saved) == (backup.PAIR_MATCHED, backup.pair_path(saved))
        assert not pending(p.store) and p.control.space_moves_of(row.memory_id) == expected
        assert move_receipts.recover_moves(p.control, p.store) == 0
        assert p.store.read(where, row.memory_id).revision_id == row.revision_id
        app.create_backup(p.path.parent / "another.sqlite3")
        assert p.control.space_moves_of(row.memory_id) == expected
    # The fixture also opened the memory database. Release its WAL handle before
    # exercising real replacement, just as a user must close other programs.
    p.store.close()
    with closing(DesktopMemoryService(p.path)) as fresh:
        fresh.restore_backup(saved, control=p.control)
        assert fresh._store.read(where, row.memory_id).revision_id == row.revision_id
        assert not pending(fresh._store) and p.control.space_moves_of(row.memory_id) == expected


@pytest.mark.parametrize("change", ["reissue", "pause", "archive", "edited", "moved-back", "stale"])
def test_unprovable_move_explains_preservation_without_writing_or_disclosing(project, monkeypatch, change):
    p = project
    row, target = add(p), p.control.create_space("Second")
    path = p.path.parent / "existing.sqlite3"
    with closing(DesktopMemoryService(p.path)) as app:
        app.create_backup(path)
        previous = tuple(backup.file_sha256(f) for f in (path, backup.pair_path(path)))
        with split(p, monkeypatch):
            event = move(p, row, target)
        if change == "reissue":
            p.control.reissue_token(p.cid)
        elif change == "pause":
            p.control.set_mode(p.cid, MODE_PAUSED)
        elif change == "archive":
            p.control.archive_space(target.space_id)
        elif change == "edited":
            p.store.revise(target.curated, row.memory_id, expected_revision_id=row.revision_id,
                           title="Changed", content="Later revision", source=USER)
        elif change == "moved-back":
            assert p.store.move(target.curated, p.space.curated, [row.memory_id]) == 1
        else:
            with p.store.together():
                p.store._connection.execute("UPDATE move_receipt SET moved_at='2000-01-01T00:00:00Z'")
        before = pending(p.store)
        out = p.path.parent / "unsafe.sqlite3"
        dialog = SimpleNamespace(ask_save_file=lambda _: out)
        ui = Bridge(Context(paths=None, dialogs=dialog, service=app, control=p.control))
        for language, advice in [("en", "close"), ("ko", "종료")]:
            p.control.set_ui_language(language)
            error = ui.create_backup()
            assert error["ok"] is False and advice in error["error"].lower()
            assert "WAL" in error["error"] and "SHM" in error["error"]
            assert all(x not in str(error) for x in (row.memory_id, row.title, p.cid, str(p.path), event))
            with pytest.raises(backup.BackupValidationError):
                app.automatic_backup("before-move", control=p.control)
            assert not out.exists() and not backup.pair_path(out).exists()
            assert pending(p.store) == before and p.control.space_move(event) is None
        with pytest.raises(backup.BackupError):
            app.restore_backup(path, control=p.control)
        assert tuple(backup.file_sha256(f) for f in (path, backup.pair_path(path))) == previous
        assert pending(p.store) == before and p.control.space_move(event) is None


def test_backup_after_permanent_erasure_does_not_recreate_pending_history(project, monkeypatch):
    p = project
    row, target = add(p), p.control.create_space("Second")
    with split(p, monkeypatch):
        event = move(p, row, target)
    assert p.store.erase(target.curated, [row.memory_id]).deleted == 1
    with closing(DesktopMemoryService(p.path)) as app:
        saved = app.create_backup(p.path.parent / "after.sqlite3")
        assert not pending(p.store) and not p.control.space_move(event)
        assert p.store.location(row.memory_id) is None
        assert row.content.encode() not in saved.read_bytes()


def test_backup_keeps_durable_history_if_acknowledgement_must_be_retried(project, monkeypatch):
    import sqlite3

    p = project
    row, target = add(p), p.control.create_space("Second")
    with split(p, monkeypatch):
        event = move(p, row, target)
        expected = p.control.space_moves_of(row.memory_id)
    destination = p.path.parent / "retry.sqlite3"
    checked = []

    def interrupted(control, store, batch):
        # Another connection can see the committed history before cleanup.
        checked.append(p.control.space_move(event))
        assert not control._connection.in_transaction and not store._connection.in_transaction
        raise sqlite3.OperationalError("synthetic task interruption")

    with closing(DesktopMemoryService(p.path)) as app:
        with monkeypatch.context() as patch:
            patch.setattr(move_receipts, "acknowledge", interrupted)
            with pytest.raises(backup.BackupValidationError):
                app.create_backup(destination)
        assert checked == [p.control.space_move(event)] and checked[0]
        assert pending(p.store) and not destination.exists() and not backup.pair_path(destination).exists()
        app.create_backup(destination)
    assert not pending(p.store) and p.control.space_moves_of(row.memory_id) == expected


def test_backup_rechecks_pending_history_in_the_snapshot_transaction(project, monkeypatch):
    p = project
    row, target = add(p), p.control.create_space("Second")
    destination = p.path.parent / "race.sqlite3"
    original = move_receipts.recover_moves
    events = []

    def concurrent_move(control, store, **kwargs):
        result = original(control, store, **kwargs)
        # No transaction spans recovery and publication. Simulate a peer
        # finishing the memory write but losing the history in that gap.
        with monkeypatch.context() as patch:
            patch.setattr(move_receipts, "recover_moves", original)
            with split(p, patch):
                events.append(move(p, row, target))
        return result

    with closing(DesktopMemoryService(p.path)) as app:
        with monkeypatch.context() as patch:
            patch.setattr(move_receipts, "recover_moves", concurrent_move)
            with pytest.raises(backup.BackupValidationError):
                app.create_backup(destination)
        assert len(events) == 1 and pending(p.store) and not p.control.space_move(events[0])
        assert not destination.exists() and not backup.pair_path(destination).exists()
        app.create_backup(destination)
        assert p.control.space_move(events[0]) and not pending(p.store)


def test_no_history_repair_when_the_control_boundary_is_missing(project, monkeypatch):
    p = project
    row, target = add(p), p.control.create_space("Second")
    with split(p, monkeypatch):
        event = move(p, row, target)
    before = pending(p.store)
    with p.control.held_write():
        p.control._connection.execute("DELETE FROM app_settings WHERE key='flags.cutover.v1'")
    destination = p.path.parent / "missing.sqlite3"
    with closing(DesktopMemoryService(p.path)) as app, pytest.raises(backup.BackupValidationError):
        app.create_backup(destination)
    assert not destination.exists() and not backup.pair_path(destination).exists()
    assert before == pending(p.store) and not p.control.space_move(event)
