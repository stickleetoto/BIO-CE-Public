# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Synthetic desktop backup pairs. No installed app, settings or external files."""

from contextlib import closing
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from uuid import uuid4

import pytest

from bio_ce.control_store import MODE_AUTO_MEMORY, MODE_READ_ONLY, ControlStore, control_database_for
from bio_ce.desktop import DesktopMemoryService
from bio_ce.handoff_items import record_decision
from bio_ce.project_state import Evidence, ProjectState, Task
from bio_ce.storage.backup import BackupError, PAIR_MATCHED, PAIR_MISSING, check_pair, file_sha256, pair_path
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.replacement_store import ReplacementStore
from bio_ce.storage.state_ledger import StateLedger
from bio_ce.supersession import Action, Change, Rights


@pytest.fixture
def live(tmp_path):
    path = tmp_path / "data" / "memories.sqlite3"
    with closing(DesktopMemoryService(path)) as app, ControlStore(control_database_for(path)) as control:
        grant, _ = control.create_grant("codex", mode=MODE_AUTO_MEMORY)
        other, _ = control.create_grant("claude", mode=MODE_AUTO_MEMORY)
        first = app.add(title="Original", content="Previous decision", source_ref="test")
        second = app.add(title="Current", content="Current decision", source_ref="test")
        old = app.create_backup(tmp_path / "legacy.sqlite3")
        yield SimpleNamespace(path=path, app=app, control=control, cid=grant.connection_id,
                              other=other.connection_id, old=old, backup=tmp_path / "project.sqlite3",
                              a=Evidence("general", first.memory_id, first.revision_id),
                              b=Evidence("general", second.memory_id, second.revision_id))


def test_closed_wal_mode_copy_restores_without_writing_beside_source(live, tmp_path):
    folder = tmp_path / "selected"
    folder.mkdir()
    source = folder / "copy.sqlite3"
    original = tmp_path / "original.sqlite3"
    with closing(DesktopMemoryService(original)) as other:
        made = other.add(title="Saved", content="Ready", source_ref="test")
    source.write_bytes(original.read_bytes())
    assert source.read_bytes()[18:20] == b"\x02\x02"
    before = {p.name: file_sha256(p) for p in folder.iterdir() if p.is_file()}
    assert set(before) == {source.name}
    live.app.restore_backup(source, control=live.control)
    assert live.app.read(made.memory_id).revision_id == made.revision_id
    assert {p.name: file_sha256(p) for p in folder.iterdir() if p.is_file()} == before


def test_copy_with_pending_wal_is_still_rejected(live, tmp_path):
    source = tmp_path / "pending.sqlite3"
    with closing(DesktopMemoryService(source)) as other:
        other.add(title="Unsaved", content="Still open", source_ref="test")
        assert Path(str(source) + "-wal").stat().st_size > 0
        with pytest.raises(BackupError):
            live.app.restore_backup(source, control=live.control)
    assert live.app.read(live.a.memory_id).revision_id == live.a.revision_id


def relationships(live):
    refs = frozenset((live.a, live.b))
    return ReplacementStore(live.app._store, lambda: Rights(1, refs, refs), scope_of={"general": live.app.scope}.__getitem__)


def append(live, expected, title):
    store = live.app._store
    state = ProjectState("general", (Task("plan", title, "active"),), ())
    state = record_decision(state, "choice", live.b, author="codex", observed="2026-12-01T00:00:00Z")
    ledger = StateLedger(store, "general")
    with store.together():
        revision = ledger.append(expected, state, author="codex", editor="user_app", confirmed_by="user_app")
    return revision, state


@pytest.fixture
def project(live):
    with live.control.held_write():
        live.control.install_flag_cutover()
    ensure_schema(live.app._store, initialize=True)
    links = relationships(live)
    change = Change(uuid4().hex, links.generation, Action.LINK, (live.a,), live.b)
    links.apply(change, confirm=lambda _: True, actor="user_app", confirmed_by="user_app")
    live.revision, live.state = append(live, None, "Approved before backup")
    assert live.app.create_backup(live.backup) == live.backup
    assert check_pair(live.backup) == (PAIR_MATCHED, pair_path(live.backup))
    live.newer, _ = append(live, live.revision, "Current live state")
    return live


def snapshot(live):
    db = live.app._store._connection
    tables = ("memories", "revisions", "state_head", "state_revision", "state_part",
              "replacement_event", "replacement_current")
    return (live.path.stat().st_ino, live.control.grant(live.cid),
            tuple(tuple(tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY 1,2")) for table in tables))


def refused(live, path):
    before = snapshot(live)
    with pytest.raises(BackupError):
        live.app.restore_backup(path, control=live.control)
    assert snapshot(live) == before
    ensure_schema(live.app._store)


def alter_pair(path: Path, sql: str):
    # Keep the digest matched so that a structural failure cannot be masked by the pair check.
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.execute(sql)
        assert db.execute("PRAGMA quick_check").fetchone() == ("ok",)
    with closing(sqlite3.connect(pair_path(path), isolation_level=None)) as control:
        control.execute("UPDATE backup_info SET memory_sha256=?", (file_sha256(path),))
    assert check_pair(path)[0] == PAIR_MATCHED


def test_verified_pair_restores_the_approved_state_and_relationship_but_not_old_authority(project):
    p = project
    p.control.set_mode(p.cid, MODE_READ_ONLY)
    p.control.set_connection_settings(p.cid, all_projects=False)
    p.control.revoke(p.other)
    report = p.app.restore_backup(p.backup, control=p.control)
    assert report["pair"] == PAIR_MATCHED
    assert check_pair(report["safety_backup"])[0] == PAIR_MATCHED
    assert p.control.grant(p.cid).mode == MODE_READ_ONLY
    assert p.control.connection_settings(p.cid)["all_projects"] is False
    assert not p.control.grant(p.other).active
    ledger = StateLedger(p.app._store, "general")
    head = ledger.head()
    assert head.revision == p.revision and head.state.encode() == p.state.encode()
    assert ledger.revision(p.revision) == head
    links = relationships(p)
    assert links.current(p.a) is None and links.current(p.b) == p.b
    assert links.rank_checked([(p.a, 1.0)]).rows == (p.b,)
    with closing(DesktopMemoryService(p.path)) as reopened:
        assert StateLedger(reopened._store, "general").head() == head


@pytest.mark.parametrize("damage", ["missing", "mismatch", "control_corrupt", "memory_corrupt"])
def test_project_restore_requires_the_intact_matching_pair_before_replacement(project, damage):
    p = project
    pair = pair_path(p.backup)
    if damage == "missing":
        pair.rename(pair.with_suffix(".saved"))
    elif damage == "mismatch":
        pair.write_bytes(pair_path(p.old).read_bytes())
    elif damage == "control_corrupt":
        pair.write_bytes(b"synthetic invalid control")
    else:
        p.backup.write_bytes(b"synthetic invalid database")
    refused(p, p.backup)


@pytest.mark.parametrize("sql", [
    "DROP TRIGGER state_erased",
    "DROP INDEX replacement_current_by_dst",
    "DROP TABLE state_part",
    "UPDATE state_head SET rev='missing'",
    "UPDATE state_revision SET parent=rev WHERE parent IS NULL",
    "UPDATE state_part SET fragment=x'7b7d' WHERE section='tasks'",
    "UPDATE state_part SET memory='missing' WHERE section='items'",
    "UPDATE state_part SET evidence_rev='missing' WHERE section='items'",
    "INSERT INTO state_part VALUES ('orphan','tasks',0,x'7b7d',NULL,NULL,0)",
    "UPDATE replacement_current SET event_seq=999999",
    "UPDATE replacement_event SET dst_rev='missing'",
    "UPDATE replacement_current SET dst='missing'",
    "UPDATE replacement_event SET prior=seq",
    "DELETE FROM replacement_current",
])
def test_pair_digest_and_quick_check_do_not_prove_project_integrity(project, sql):
    alter_pair(project.backup, sql)
    refused(project, project.backup)


@pytest.mark.parametrize("damage", ["state", "relation", "partial"])
def test_cannot_publish_a_project_backup_that_has_lost_its_references(project, damage):
    p = project
    sql = {"state": "UPDATE state_head SET rev='missing'",
           "relation": "UPDATE replacement_current SET event_seq=999999",
           "partial": "DROP TRIGGER replacement_erased"}[damage]
    with p.app._store.together():
        p.app._store._connection.execute(sql)
    target = p.backup.with_name("invalid.sqlite3")
    with pytest.raises(BackupError):
        p.app.create_backup(target)
    assert not target.exists() and not pair_path(target).exists()


@pytest.mark.parametrize("erase", ["state", "source", "target"])
def test_a_valid_pre_erasure_backup_does_not_authorize_resurrection(project, erase):
    p = project
    store = p.app._store
    if erase == "state":
        ledger = StateLedger(store, "general")
        with store.together():
            ledger.erase(p.newer)
    else:
        erased = p.a if erase == "source" else p.b
        store.erase(p.app.scope, [erased.memory_id])
    assert check_pair(p.backup)[0] == PAIR_MATCHED
    refused(p, p.backup)


def test_legacy_single_file_cannot_silently_discard_an_active_project(project):
    pair_path(project.old).rename(project.old.with_suffix(".saved"))
    refused(project, project.old)


def test_legacy_only_restore_retains_its_existing_memory_only_contract(live):
    pair_path(live.old).rename(live.old.with_suffix(".saved"))
    live.app.add(title="Later", content="Only in active store", source_ref="test")
    report = live.app.restore_backup(live.old, control=live.control)
    assert report["pair"] == PAIR_MISSING
    assert live.app.count() == 2
    assert live.app.read(live.a.memory_id).revision_id == live.a.revision_id
    assert live.app._store._connection.execute(
        "SELECT 1 FROM sqlite_master WHERE name='state_head'").fetchone() is None


def test_same_revision_identifier_cannot_substitute_different_evidence(project):
    alter_pair(project.backup, "UPDATE revisions SET content='Different decision'")
    refused(project, project.backup)


def test_staged_contents_must_match_the_selected_snapshot(project, monkeypatch):
    from bio_ce import desktop

    original = desktop.stage_restore

    def substitute(*args, **kwargs):
        staged = original(*args, **kwargs)
        with closing(sqlite3.connect(staged, isolation_level=None)) as db:
            db.execute("DELETE FROM state_part")
            db.execute("DELETE FROM state_revision")
            db.execute("DELETE FROM state_head")
        return staged

    monkeypatch.setattr(desktop, "stage_restore", substitute)
    refused(project, project.backup)


@pytest.mark.parametrize("change", ["move", "withdraw"])
def test_project_restore_cannot_reexpose_independent_memory(live, change):
    from bio_ce.core.models import SourceProvenance

    p = live
    store = p.app._store
    with p.control.held_write():
        p.control.install_flag_cutover()
    ensure_schema(store, initialize=True)
    p.app.create_backup(p.backup)
    if change == "move":
        other = p.control.create_space("Other")
        assert store.move(p.app.scope, other.curated, [p.a.memory_id]) == 1
    else:
        store.retract(p.app.scope, p.a.memory_id, expected_revision_id=p.a.revision_id,
                      source=SourceProvenance("user-entered", "synthetic"))
    refused(p, p.backup)
