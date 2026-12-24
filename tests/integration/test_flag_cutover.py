# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Check wrong-mark protection with synthetic control files and writes made by older clients."""

from contextlib import closing
import json
import sqlite3

import pytest

from bio_ce.control_store import ControlStore, ControlStoreError


KEY = "flags.cutover.v1"
MID = "mem_" + "a" * 32
OTHER = "mem_" + "b" * 32
REV = "rev_" + "c" * 64
NEW = "rev_" + "d" * 64
BOT = "conn_1234567890abcdef"


@pytest.fixture
def ctrl(tmp_path):
    with ControlStore(tmp_path / "control.sqlite3") as control:
        yield control


def mark(c, mid=MID, rev=REV):
    return c.flag_wrong(mid, rev, project="general", namespace="default")


def install(c):
    with c.held_write():
        c.install_flag_cutover()


def value(c):
    return c._connection.execute("SELECT value FROM app_settings WHERE key=?", (KEY,)).fetchone()[0]


def legacy_close(c, mid=MID, status="kept", by=BOT):
    with c.held_write():
        changed = c._connection.execute(
            "UPDATE memory_flags SET status=?, closed_at=?, closed_by=?, closed_revision_id=? "
            "WHERE memory_id=? AND status='open'",
            (status, "2000-01-01T00:00:00.000000Z", by, NEW if status != "kept" else None, mid))
        assert changed.rowcount == 1


def snapshot(c, path):
    with closing(sqlite3.connect(path)) as db:
        c._connection.backup(db)
    return path


def restore(c, path):
    return c.apply_restore(memories=[(k, "general", "default") for k in (MID, OTHER)],
                           backup_control=path, pair_status="matched")["marks_restored"]


@pytest.mark.parametrize("status", ["kept", "fixed", "retracted"])
def test_old_ai_cannot_close_at_cutover_or_later_but_previously_closed_stays_closed(ctrl, status):
    c = ctrl
    mark(c, OTHER)
    legacy_close(c, OTHER, status)
    first = mark(c)
    schema = list(c._connection.execute("SELECT sql FROM sqlite_master ORDER BY name"))
    install(c)
    baseline = value(c)
    assert [r["flag_id"] for r in c.open_flags()] == [first]
    legacy_close(c, status=status)
    later = mark(c, OTHER, NEW)
    legacy_close(c, OTHER, status)
    install(c)
    assert value(c) == baseline
    from bio_ce.flag_cutover import GUARD
    after = list(c._connection.execute("SELECT sql FROM sqlite_master ORDER BY name"))
    assert [row for row in after if row[0] != GUARD] == schema
    assert sum(row[0] == GUARD for row in after) == 1
    with ControlStore(c.path, read_only=True) as reader:
        reader.require_flag_cutover()
        assert {x["flag_id"] for x in reader.open_flags()} == {first, later}
        assert reader._connection.total_changes == 0
    assert mark(c) == first
    assert c.close_flag(MID, "cleared", closed_by="user_app")
    assert not c.close_flag(MID, "cleared", closed_by="user_app")
    assert [row["flag_id"] for row in c.open_flags()] == [later]


@pytest.mark.parametrize("status", ["cleared", "retracted"])
def test_newer_owner_decision_supersedes_older_ai_closures_without_revival(ctrl, tmp_path, status):
    c = ctrl
    install(c)
    mark(c)
    legacy_close(c)
    backup = snapshot(c, tmp_path / "old.sqlite3")
    # v1.2 sees no raw open row, so a second mark gets its own identity.
    with c.held_write():
        c._connection.execute(
            "INSERT INTO memory_flags(memory_id,revision_id,project,namespace,created_at) VALUES(?,?,?,?,?)",
            (MID, NEW, "general", "default", "1999-01-01T00:00:00.000000Z"))
    current, = c.open_flags()
    assert current["revision_id"] == NEW
    legacy_close(c, status=status, by="user_app")
    assert not c.open_flags()
    assert restore(c, backup) == 0 and not c.open_flags()
    later = mark(c)
    assert later > current["flag_id"]
    assert [x["flag_id"] for x in c.open_flags()] == [later]


def test_high_water_includes_forgotten_ids_and_forget_prunes_the_single_setting(ctrl):
    c = ctrl
    first = mark(c)
    gap = mark(c, OTHER)
    c.forget_memories([OTHER])
    install(c)
    assert json.loads(value(c)) == {"version": 1, "upper": gap, "open": [first]}
    c.forget_memories([MID])
    assert json.loads(value(c)) == {"version": 1, "upper": gap, "open": []}
    c.require_flag_cutover()
    assert not c.open_flags()
    assert mark(c) > gap
    legacy_close(c)
    assert len(c.open_flags()) == 1


def test_restore_imports_effective_marks_once_and_keeps_live_boundary(ctrl, tmp_path):
    c = ctrl
    mark(c)
    install(c)
    legacy_close(c, status="fixed")
    mark(c, OTHER)
    backup = snapshot(c, tmp_path / "paired.sqlite3")
    c.forget_memories([MID, OTHER])
    live = value(c)
    assert restore(c, backup) == 2
    assert {r["memory_id"] for r in c.open_flags()} == {MID, OTHER}
    assert value(c) == live
    assert restore(c, backup) == 0
    assert c.close_flag(MID, "cleared", closed_by="user_app")
    assert restore(c, backup) == 0
    assert [r["memory_id"] for r in c.open_flags()] == [OTHER]


def test_missing_policy_never_created_by_reader_or_rolled_back_install(ctrl):
    c = ctrl
    mark(c)
    with pytest.raises(ControlStoreError):
        c.install_flag_cutover()
    with pytest.raises(RuntimeError, match="abort"):
        with c.held_write():
            c.install_flag_cutover()
            raise RuntimeError("abort")
    with ControlStore(c.path, read_only=True) as reader:
        with pytest.raises(ControlStoreError):
            reader.require_flag_cutover()
        assert len(reader.open_flags()) == 1 and reader._connection.total_changes == 0
    install(c)
    with c.held_write():
        c._connection.execute("DELETE FROM app_settings WHERE key=?", (KEY,))
    with pytest.raises(ControlStoreError):
        c.require_flag_cutover()


def test_busy_install_does_not_publish_half_a_policy(ctrl):
    with ControlStore(ctrl.path) as peer:
        peer._connection.execute("PRAGMA busy_timeout=0")
        with ctrl.held_write():
            with pytest.raises(sqlite3.OperationalError):
                install(peer)
        with pytest.raises(ControlStoreError):
            peer.require_flag_cutover()
        install(peer)
        ctrl.require_flag_cutover()


@pytest.mark.parametrize("bad", ["{", "null", '{"version":true,"upper":1,"open":[1]}',
                                  '{"version":1,"upper":2,"open":[1]}',
                                  '{"version":1,"upper":1,"open":[1,1]}',
                                  '{"version":1,"upper":1,"open":[true]}',
                                  '{"version":1,"upper":1,"open":[]}',
                                  '{"version":1,"upper":1,"open":[1],"open":[1]}'])
def test_corrupt_cutover_never_becomes_an_empty_or_fresh_baseline(ctrl, bad):
    mark(ctrl)
    install(ctrl)
    with ctrl.held_write():
        ctrl._connection.execute("UPDATE app_settings SET value=? WHERE key=?", (bad, KEY))
    for operation in (ctrl.require_flag_cutover, ctrl.open_flags, lambda: install(ctrl)):
        with pytest.raises(ControlStoreError):
            operation()
    assert value(ctrl) == bad


def test_explicit_owner_action_cannot_clear_a_different_mark(ctrl):
    old = mark(ctrl)
    install(ctrl)
    assert not ctrl.close_flag(MID, "kept", closed_by=BOT)
    legacy_close(ctrl)
    assert not ctrl.close_flag(MID, "cleared", closed_by="user_app", expected_flag_id=True)
    assert ctrl.close_flag(MID, "cleared", closed_by="user_app", expected_flag_id=old)
    new = mark(ctrl, MID, NEW)
    legacy_close(ctrl, status="fixed")
    assert not ctrl.close_flag(MID, "cleared", closed_by="user_app", expected_flag_id=old)
    assert [row["flag_id"] for row in ctrl.open_flags()] == [new]
    assert ctrl.close_flag(MID, "cleared", closed_by="user_app", expected_flag_id=new)
    assert not ctrl.open_flags()


def test_restore_never_imports_a_corrupt_policy_or_overwrites_the_local_one(ctrl, tmp_path):
    mark(ctrl)
    install(ctrl)
    backup = snapshot(ctrl, tmp_path / "bad-backup.sqlite3")
    with closing(sqlite3.connect(backup)) as db:
        db.execute("UPDATE app_settings SET value='{}' WHERE key=?", (KEY,))
        db.commit()
    before = value(ctrl), ctrl.open_flags(), ctrl.recent_activity()
    with pytest.raises(ControlStoreError):
        restore(ctrl, backup)
    assert (value(ctrl), ctrl.open_flags(), ctrl.recent_activity()) == before


@pytest.mark.parametrize("tamper", ["drop", "replace", "lose-setting", "erase-list", "bad-id"])
def test_loss_of_the_legacy_delete_guard_stops_access(ctrl, tamper):
    mark(ctrl)
    install(ctrl)
    with ctrl.held_write():
        db = ctrl._connection
        if tamper in ("drop", "replace"):
            db.execute("DROP TRIGGER IF EXISTS remember_flag_erase")
            if tamper == "replace":
                db.execute("CREATE TRIGGER remember_flag_erase AFTER DELETE ON memory_flags BEGIN SELECT 1; END")
        elif tamper == "lose-setting":
            db.execute("DELETE FROM app_settings WHERE key=?", (KEY,))
        else:
            record = json.loads(value(ctrl))
            record["erased"] = [] if tamper == "erase-list" else [[True, MID]]
            db.execute("UPDATE app_settings SET value=? WHERE key=?", (json.dumps(record), KEY))
    with pytest.raises(ControlStoreError):
        ctrl.open_flags()
    with pytest.raises(ControlStoreError):
        ctrl.require_flag_cutover()
    with pytest.raises(ControlStoreError):
        install(ctrl)


def test_legacy_delete_cannot_commit_without_the_pending_evidence(ctrl):
    flag = mark(ctrl)
    install(ctrl)
    db = ctrl._connection
    with pytest.raises(sqlite3.IntegrityError):
        with ctrl.held_write():
            db.execute("""CREATE TEMP TRIGGER reject_setting BEFORE UPDATE ON main.app_settings
                          BEGIN SELECT RAISE(ABORT,'synthetic refusal'); END""")
            db.execute("DELETE FROM memory_flags WHERE flag_id=?", (flag,))
    assert [x["flag_id"] for x in ctrl.open_flags()] == [flag]
    assert json.loads(value(ctrl))["open"] == [flag]
