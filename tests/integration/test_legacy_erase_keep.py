# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Isolated owner choice after the normal desktop entry has refused a legacy erase."""

from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest

from bio_ce import connections, desktop, desktop_projects, project_entry
from bio_ce.control_store import CURATION_KEPT, ControlStore, ControlStoreError, control_database_for
from bio_ce.core.models import SourceProvenance
from bio_ce.inbox import finish_pending_cleanups
from bio_ce.storage import backup
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from bio_ce.webview import app
from tests.integration.test_old_pair_erasure import blocked, intents, old_steps, pair, setting


def _stopped(root, *, before=True, stage="intent"):
    paths = desktop.AppDataPaths.under(root)
    path = paths.user_database
    authority = control_database_for(path)
    saved = root / "backups" / "before-projects-0abccafe9876426789ab001100223344.sqlite3"
    with closing(desktop.DesktopMemoryService(path)) as service, ControlStore(authority) as control:
        scope = control.space("general").curated
        service.use_space(scope)
        target = service.add(title="Private sentinel", content="Never send this phrase.", source_ref="test")
        safe = service.add(title="Survivor", content="Independent note.", source_ref="test")
        keep = control.flag_wrong(safe.memory_id, safe.revision_id, project=scope.project, namespace=scope.namespace)
        if before:
            removed = control.flag_wrong(target.memory_id, target.revision_id,
                                         project=scope.project, namespace=scope.namespace)
    assert project_entry.enable_projects(path, saved, confirm=lambda _: True)
    with ControlStore(authority) as control, SQLiteMemoryStore(path) as store:
        if not before:
            removed = control.flag_wrong(target.memory_id, target.revision_id,
                                         project=scope.project, namespace=scope.namespace)
        previous = json.loads(setting(control))
        old_steps(SimpleNamespace(**locals()), stage)
        blocked(control)
        with pytest.raises(ControlStoreError):
            project_entry.resume_moves(control, store)
        history = intents(control)
        audit = control.recent_activity()
    return SimpleNamespace(**locals())


def _evidence(p):
    with ControlStore(p.authority, read_only=True) as c:
        return setting(c), intents(c), c.recent_activity(), tuple(map(tuple, c._connection.execute(
            "SELECT * FROM memory_flags ORDER BY flag_id")))


class _ShowRefusal(Exception):
    pass


def _start(p, monkeypatch, *, answers=(6, 6), change=None, installed=True):
    # Run the installed startup composition. No real settings, windows, trust
    # inventory, desktop input, MCP manager or event loop are involved.
    requests, notices = [], []
    trust = SimpleNamespace(live=installed)

    def manager(database, root):
        control = ControlStore(control_database_for(database))
        return SimpleNamespace(control=control, close=control.close)

    def window(*args, **kwargs):
        ctx = kwargs["js_api"]._ctx
        assert ctx.state == "failed" and ctx.service is ctx.control is ctx.connections is None
        assert set(ctx.problem) == {"detail"}
        raise _ShowRefusal

    def message(title, body, flags, hwnd=None):
        assert all(part not in title + body for part in (
            p.target.memory_id, p.target.revision_id, p.target.title, p.target.content, str(p.path)))
        if flags & 4:
            assert flags & 0x100  # No is the default.
            requests.append(body)
            if len(requests) == 2 and change:
                change(trust)
            return answers[len(requests) - 1]
        notices.append(body)
        return 1

    def verify(peer):
        return trust.live

    verify.close = lambda: None
    with monkeypatch.context() as patch:
        patch.setitem(sys.modules, "webview", SimpleNamespace(settings={}, create_window=window))
        patch.setattr(sys, "frozen", True, raising=False)
        patch.setattr(desktop, "claim_single_instance", lambda: 1)
        patch.setattr(desktop, "privacy_acknowledged", lambda _: True)
        patch.setattr(desktop, "save_privacy_acknowledgement", lambda _: pytest.fail("unexpected settings write"))
        patch.setattr(desktop.AppDataPaths, "from_local_app_data", staticmethod(lambda: p.paths))
        patch.setattr(connections, "MCPConnectionManager", manager)
        patch.setattr(app.Bridge, "_language", lambda _: "en")
        patch.setattr(app, "focus_existing_window", lambda: False)
        patch.setattr(app, "webview2_version", lambda: "synthetic")
        patch.setattr(app, "_message_box", message)
        patch.setattr(desktop_projects, "_installed_gui", lambda: (verify, SimpleNamespace(role="gui")))
        try:
            assert app.run() == 0
        except _ShowRefusal:
            return False, requests, notices
    return True, requests, notices


@pytest.mark.parametrize("before", [True, False], ids=["open-at-cutover", "marked-later"])
@pytest.mark.parametrize("stage", ["control", "intent"])
def test_owner_keeps_only_the_bound_revision_then_restarts(tmp_path, monkeypatch, before, stage):
    p = _stopped(tmp_path, before=before, stage=stage)
    hashes = backup.file_sha256(p.saved), backup.file_sha256(backup.pair_path(p.saved))
    saved, requests, notices = _start(p, monkeypatch)
    assert saved and len(requests) == 2 and len(notices) == 1
    assert requests[0] != requests[1]
    with ControlStore(p.authority) as c, SQLiteMemoryStore(p.path) as store:
        assert project_entry.resume_moves(c, store) == 0
        current = json.loads(setting(c))
        assert current == {**p.previous, "open": [p.keep]}
        flags = {row["memory_id"]: row for row in c.open_flags()}
        assert set(flags) == {p.target.memory_id, p.safe.memory_id}
        assert flags[p.safe.memory_id]["flag_id"] == p.keep
        mark = flags[p.target.memory_id]
        assert mark["flag_id"] > p.removed and mark["revision_id"] == p.target.revision_id
        if stage == "intent":
            item, = c.curation_items(statuses=(CURATION_KEPT,))
            assert item["item_id"] == p.history[0][0] and item["memory_ids"] == [p.target.memory_id]
        else:
            assert not intents(c)
        log, *prior = c.recent_activity()
        assert tuple(prior) == p.audit and log.connection_id is None and log.title is None
        assert log.host == "bio-ce-desktop" and log.outcome == "kept"
        assert p.target.content not in str(log) and p.target.title not in str(log)
        assert finish_pending_cleanups(store, c) == 0 and project_entry.resume_moves(c, store) == 0
        assert store.read(p.scope, p.target.memory_id) == p.target
        assert store.read(p.scope, p.safe.memory_id) == p.safe
    assert hashes == (backup.file_sha256(p.saved), backup.file_sha256(backup.pair_path(p.saved)))


@pytest.mark.parametrize("answers", [(7,), (6, 7), (6, 0)])
def test_no_or_closed_native_dialog_preserves_old_refusal(tmp_path, monkeypatch, answers):
    p = _stopped(tmp_path)
    initial = _evidence(p)
    saved, requests, notices = _start(p, monkeypatch, answers=answers)
    assert not saved and len(requests) == len(answers) and not notices
    assert _evidence(p) == initial


@pytest.mark.parametrize("fault", ["untrusted", "other-id", "duplicate", "changed", "missing-backup", "live-peer",
                                   "different-backup-pair", "unexpected-trigger"])
def test_no_choice_for_ambiguous_or_unverified_evidence(tmp_path, monkeypatch, fault):
    p = _stopped(tmp_path)
    if fault in ("other-id", "duplicate"):
        with ControlStore(p.authority) as control:
            if fault == "duplicate":
                control.open_discard([p.target.memory_id])
            else:
                with control.held_write():
                    control._connection.execute("UPDATE curation_items SET memory_ids_json=?",
                                                (json.dumps([p.safe.memory_id]),))
    elif fault == "changed":
        with SQLiteMemoryStore(p.path) as store:
            store.revise(p.scope, p.target.memory_id, expected_revision_id=p.target.revision_id,
                         title="Later revision", content="A changed decision.",
                         source=SourceProvenance("user-entered", "synthetic"))
    elif fault == "missing-backup":
        p.saved.rename(p.saved.with_suffix(".unavailable"))
    elif fault == "different-backup-pair":
        other = _stopped(tmp_path / "other")
        shutil.copyfile(other.saved, p.saved)
        shutil.copyfile(backup.pair_path(other.saved), backup.pair_path(p.saved))
        assert backup.check_pair(p.saved) == (backup.PAIR_MATCHED, backup.pair_path(p.saved))
    elif fault == "unexpected-trigger":
        with ControlStore(p.authority) as control, control.held_write():
            control._connection.execute("""CREATE TRIGGER unexpected AFTER INSERT ON memory_flags
                BEGIN UPDATE spaces SET display_name='unexpected'; END""")
    peer = ControlStore(p.authority) if fault == "live-peer" else None
    try:
        initial = _evidence(p)
        assert _start(p, monkeypatch, installed=fault != "untrusted") == (False, [], [])
        assert _evidence(p) == initial
    finally:
        if peer:
            peer.close()


@pytest.mark.parametrize("change", ["trust", "intent", "text", "peer", "identical-copy"])
def test_native_confirmation_is_not_a_lease_on_the_pair(tmp_path, monkeypatch, change):
    p = _stopped(tmp_path)
    after = []
    peers = []

    def interleave(trust):
        if change == "trust":
            trust.live = False
        elif change == "peer":
            peers.append(SQLiteMemoryStore(p.path))
        elif change == "identical-copy":
            copy = p.saved.with_suffix(".copy")
            shutil.copy2(p.saved, copy)
            copy.replace(p.saved)
        else:
            path = p.authority if change == "intent" else p.path
            with closing(sqlite3.connect(path, timeout=0, isolation_level=None)) as db:
                if change == "intent":
                    db.execute("UPDATE curation_items SET status='failed'")
                else:
                    db.execute("UPDATE revisions SET content='changed' WHERE memory_id=?", (p.target.memory_id,))
        after.append(_evidence(p))

    try:
        saved, requests, notices = _start(p, monkeypatch, change=interleave)
        assert len(requests) == 2 and not saved and not notices
        assert after == [_evidence(p)]
    finally:
        for peer in peers:
            peer.close()


def test_denied_owner_decision_commit_keeps_all_evidence(tmp_path, monkeypatch):
    p = _stopped(tmp_path)
    initial = _evidence(p)
    record = ControlStore.record
    denied = []

    def deny(op, command, *_):
        if op == sqlite3.SQLITE_TRANSACTION and command == "COMMIT":
            denied.append(command)
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    def arm(control, **kwargs):
        result = record(control, **kwargs)
        if kwargs.get("outcome") == "kept":
            assert control._connection.in_transaction
            control._connection.set_authorizer(deny)
        return result

    monkeypatch.setattr(ControlStore, "record", arm)
    saved, requests, notices = _start(p, monkeypatch)
    assert len(requests) == 2 and denied == ["COMMIT"] and not saved and not notices
    assert _evidence(p) == initial


def _kill_at_decision(stop, removed, row):
    paths = desktop.AppDataPaths.under(Path.cwd())
    p = SimpleNamespace(paths=paths, path=paths.user_database, target=SimpleNamespace(**row))
    held = ControlStore.held_write

    @contextmanager
    def observe(owner):
        with held(owner):
            yield
            db = owner._connection
            marked = db.execute("SELECT 1 FROM memory_flags WHERE flag_id>? AND memory_id=? AND status='open'",
                                (removed, p.target.memory_id)).fetchone()
            if marked and owner._held == 1:
                assert db.in_transaction
                assert owner.curation_items(statuses=(CURATION_KEPT,))
                assert owner.recent_activity()[0].outcome == "kept"
                owner.require_flag_cutover()
                if stop == "before":
                    os._exit(71)
        if marked and not db.in_transaction and stop == "after":
            os._exit(72)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ControlStore, "held_write", observe)
        _start(p, patch)
    raise AssertionError("Did not reach the owner decision commit.")


@pytest.mark.parametrize("stop,code", [("before", 71), ("after", 72)])
def test_process_exit_at_the_single_control_commit_is_all_or_nothing(tmp_path, stop, code):
    p = _stopped(tmp_path)
    initial = _evidence(p)
    row = {k: getattr(p.target, k) for k in ("memory_id", "revision_id", "title", "content")}
    program = """
import json, runpy, sqlite3, sys
root, src, file, engine, stop, removed, row = json.load(sys.stdin)
assert sqlite3.sqlite_version == engine
sys.path[:0] = [src, root]
runpy.run_path(file)["_kill_at_decision"](stop, removed, row)
"""
    source = Path(__file__).resolve()
    args = [str(source.parents[2]), str(Path(desktop.__file__).resolve().parents[1]), str(source),
            sqlite3.sqlite_version, stop, p.removed, row]
    child = subprocess.run([sys.executable, "-I", "-B", "-c", program], cwd=tmp_path, input=json.dumps(args),
                           text=True, timeout=45, capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert child.returncode == code, child.stderr[-500:]
    for _ in range(2):
        with ControlStore(p.authority) as control, SQLiteMemoryStore(p.path) as store:
            if stop == "before":
                with pytest.raises(ControlStoreError):
                    project_entry.resume_moves(control, store)
                assert _evidence(p) == initial
            else:
                assert project_entry.resume_moves(control, store) == 0
                assert {f["memory_id"] for f in control.open_flags()} == {p.target.memory_id, p.safe.memory_id}
                item, = control.curation_items(statuses=(CURATION_KEPT,))
                assert item["item_id"] == p.history[0][0]
                assert control.recent_activity()[0].outcome == "kept"
                assert finish_pending_cleanups(store, control) == 0
            assert store.read(p.scope, p.target.memory_id) == p.target
            assert store.read(p.scope, p.safe.memory_id) == p.safe


def test_already_listed_cleanup_must_recheck_the_owner_decision_under_lock(tmp_path, monkeypatch):
    with pair(tmp_path, before=True) as p:
        item = p.control.open_discard([p.target.memory_id])
        listed = p.control.curation_items

        def race(*args, **kwargs):
            result = listed(*args, **kwargs)
            with ControlStore(control_database_for(p.path)) as peer:
                peer.set_curation_status(item, CURATION_KEPT)
            return result

        monkeypatch.setattr(p.control, "curation_items", race)
        assert finish_pending_cleanups(p.store, p.control) == 0
        assert p.store.read(p.scope, p.target.memory_id) == p.target
        assert [r["item_id"] for r in listed(statuses=(CURATION_KEPT,))] == [item]
