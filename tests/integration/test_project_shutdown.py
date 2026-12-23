# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Exercise exit without FormClosing and a busy web bridge without using Windows."""

import sys
from threading import Event, Thread
from types import SimpleNamespace

import pytest

from bio_ce.storage.project_schema import ensure_schema
from bio_ce.webview import app as webapp
from .test_desktop_projects import app  # noqa: F401 - synthetic desktop fixture
from .test_webview_projects import Signal


def test_review_expiry_runs_while_web_bridge_owns_the_service_lock(app):
    ensure_schema(app.store, initialize=True)
    with app.context.control.held_write():
        app.context.control.install_flag_cutover()
    app.context.state = "ready"
    app.runtime.tick()
    listener, = app.seen
    busy, release = Event(), Event()

    def hold_service():
        with app.runtime._guard:
            busy.set()
            release.wait(5)

    thread = Thread(target=hold_service)
    thread.start()
    try:
        assert busy.wait(2)
        app.runtime.tick()
        assert listener.tick.call_count == 1
    finally:
        release.set()
        thread.join(2)


def test_failed_message_loop_signals_listener_before_data_close_without_invoking_dead_ui(tmp_path, monkeypatch):
    from bio_ce import desktop

    native = SimpleNamespace(FormClosing=Signal(), IsDisposed=False, InvokeRequired=False, IsHandleCreated=True)
    window = SimpleNamespace(native=native, events=SimpleNamespace(shown=Signal()))
    held = []
    closed = []

    class Projects:
        def __init__(self, owner, context):
            stopped = Event()
            held.append(stopped)
            self.abort = stopped.set

        def tick(self):
            pass

        def close(self):
            raise AssertionError("the UI loop ended")

    class Timer:
        Tick = Signal()

        def Start(self):
            pass

    def fail(**kwargs):
        window.events.shown.fire()
        assert held and not held[0].is_set()
        native.IsDisposed = True
        raise RuntimeError("synthetic loop exit")

    def open_data(ctx):
        ctx.service = SimpleNamespace(close=lambda: closed.append(held[0].is_set()))

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(
        settings={}, start=fail, create_window=lambda *args, **kw: window))
    monkeypatch.setitem(sys.modules, "System.Windows.Forms", SimpleNamespace(Timer=Timer))
    monkeypatch.setitem(sys.modules, "bio_ce.desktop_projects", SimpleNamespace(DesktopProjects=Projects))
    monkeypatch.setitem(sys.modules, "bio_ce.project_entry", SimpleNamespace(current_mode=lambda ctx: False))
    bridge = webapp.Bridge
    monkeypatch.setattr(webapp, "Bridge", lambda ctx, **kw: bridge(ctx))
    monkeypatch.setattr(desktop, "claim_single_instance", lambda: object())
    monkeypatch.setattr(desktop, "privacy_acknowledged", lambda path: True)
    monkeypatch.setattr(desktop.AppDataPaths, "from_local_app_data", lambda: SimpleNamespace(settings_file=tmp_path / "s"))
    monkeypatch.setattr(webapp, "open_data", open_data)
    monkeypatch.setattr(webapp, "webview2_version", lambda: "synthetic")
    monkeypatch.setattr(webapp, "on_ui_thread", lambda win, work: work())
    monkeypatch.setattr(webapp, "dark_title_bar", lambda win: None)
    monkeypatch.setattr(webapp, "guard_navigation", lambda win: None)
    monkeypatch.setattr(webapp.Maintenance, "start", lambda self: None)
    with pytest.raises(RuntimeError, match="synthetic loop exit"):
        webapp.run()
    assert closed == [True]
