# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Installed shell composition with injected controls. No registry, user profile, screen or input."""

from contextlib import ExitStack
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from bio_ce.webview.bridge import Bridge
from bio_ce.webview.rules import JS_API


@pytest.fixture
def app(tmp_path, monkeypatch):
    from bio_ce import desktop_projects as entry

    root = tmp_path / "synthetic"
    database = root / "data" / "memories.sqlite3"
    seen = []
    with ExitStack() as handles:
        store = handles.enter_context(SQLiteMemoryStore(database))
        control = handles.enter_context(ControlStore(control_database_for(database)))
        service = SimpleNamespace(database=database, _store=store)
        paths = SimpleNamespace(root=root, user_database=database)
        context = SimpleNamespace(state="privacy", paths=paths, service=service, control=control)
        window = SimpleNamespace(InvokeRequired=False, IsHandleCreated=True, IsDisposed=False)
        trust = Mock(return_value=True)
        local = SimpleNamespace(role="gui")
        provider = Mock(return_value=(trust, local))
        menu = Mock()
        attached = {}
        delivered = []

        def install(owner, *, actions):
            assert owner is window
            attached.update(actions)
            return menu

        class Listener:
            def __init__(self, owner, db, verify, report):
                assert owner is window and db == database and verify is trust
                self.stopped = Event()
                self.tick = Mock()
                self.close = Mock(side_effect=self.stopped.set)
                self.report = report
                seen.append(self)

        confirm = Mock(return_value=False)
        state = Mock(return_value="CLOSED")
        replace = Mock(return_value=True)
        monkeypatch.setattr(entry, "_installed_gui", provider)
        monkeypatch.setattr(entry, "install_native_menu", install)
        monkeypatch.setattr(entry, "native_notice", lambda owner, message: delivered.append(message))
        monkeypatch.setattr(entry, "native_confirm", lambda owner: confirm)
        monkeypatch.setattr(entry, "run_state_review", state)
        monkeypatch.setattr(entry, "run_replacement_review", replace)
        monkeypatch.setattr(entry, "ReviewListener", Listener)
        runtime = entry.DesktopProjects(window, context)
        handles.callback(runtime.close)
        yield SimpleNamespace(**locals())


def test_no_automatic_migration_or_listener_before_consent_or_on_startup(app):
    a = app
    a.runtime.tick()
    assert not a.attached and not a.seen
    a.provider.assert_not_called()
    a.context.state = "ready"
    a.runtime.tick()
    a.runtime.tick()
    assert set(a.attached) == {"enable", "state", "relationships"}
    assert not set(a.attached) & (set(vars(Bridge)) | set(JS_API))
    a.attached["state"]()
    a.attached["relationships"]()
    assert not a.state.called and not a.replace.called
    a.attached["enable"]()
    a.confirm.assert_called_once()
    assert not a.seen and not list(a.root.rglob("*before*.sqlite3"))
    assert not a.store._connection.execute("SELECT 1 FROM sqlite_master WHERE name='state_head'").fetchone()


def test_opt_in_verifies_backup_and_repeated_tick_is_idempotent(app):
    a = app
    a.context.state = "ready"
    a.runtime.tick()
    a.confirm.return_value = True
    a.attached["enable"]()
    a.runtime.tick()
    a.runtime.tick()
    ensure_schema(a.store)
    assert len(a.seen) == 1
    assert any(path.parent != a.database.parent for path in a.root.rglob("*.sqlite3"))
    for name, callback in (("state", a.state), ("relationships", a.replace)):
        a.attached[name]()
        assert callback.call_args.args == (a.window, a.store, a.control)
        assert callback.call_args.kwargs["enabled"] is True
        assert callback.call_args.kwargs["trusted"]() is True
    a.runtime.close()
    a.runtime.close()
    a.menu.close.assert_called_once()
    a.seen[0].close.assert_called_once()
    assert a.state.call_args.kwargs["trusted"]() is False


@pytest.mark.parametrize("reason", ["identity", "storage", "session", "schema", "privacy"])
def test_lost_trust_or_replacement_tears_down_existing_listener_and_cannot_auto_retry(app, reason):
    a = app
    ensure_schema(a.store, initialize=True)
    with a.context.control.held_write():
        a.context.control.install_flag_cutover()
    a.context.state = "ready"
    a.runtime.tick()
    assert len(a.seen) == 1
    if reason == "identity":
        a.trust.return_value = False
    if reason == "storage":
        a.context.service = SimpleNamespace(database=Path("another"), _store=a.store)
    if reason == "session":
        a.seen[0].stopped.set()
    if reason == "schema":
        a.store._connection.execute("DROP TRIGGER state_changed")
    if reason == "privacy":
        a.context.state = "refused"
    a.runtime.tick()
    a.attached["state"]()
    a.attached["relationships"]()
    a.trust.return_value = True
    a.context.state = "ready"
    a.runtime.tick()
    assert len(a.seen) == 1 and a.seen[0].close.called
    assert not a.state.called and not a.replace.called


def test_activation_refuses_a_selection_changed_during_confirmation(app):
    a = app
    a.context.state = "ready"
    a.runtime.tick()

    def change(_):
        a.trust.return_value = False
        return True

    a.confirm.side_effect = change
    a.attached["enable"]()
    assert not a.seen and not a.store._connection.execute(
        "SELECT 1 FROM sqlite_master WHERE name='state_head'").fetchone()


@pytest.mark.parametrize("cancel", [True, False])
def test_owner_dispatcher_ignores_late_callbacks_after_cancellation_or_timeout(cancel):
    from bio_ce.desktop_projects import OnOwner

    enqueued, stopped = Event(), Event()
    calls = []
    rejected = []
    pending = []

    def queue(callback):
        pending.append(callback)
        enqueued.set()

    deliver = OnOwner(queue, stopped, timeout=.12)

    def work():
        try:
            deliver(lambda: calls.append("must not show"))
        except Exception:
            rejected.append(True)

    task = Thread(target=work)
    task.start()
    assert enqueued.wait(2)
    if cancel:
        stopped.set()
    task.join(3)
    assert not task.is_alive() and rejected == [True]
    pending[0]()
    assert not calls


def test_development_host_does_not_read_installed_settings(monkeypatch):
    from bio_ce import desktop_projects as entry

    monkeypatch.setattr(entry, "installed_anchor", Mock(side_effect=AssertionError("must never read HKCU")))
    assert entry._installed_gui() is None
    entry.installed_anchor.assert_not_called()
