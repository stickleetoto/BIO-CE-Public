# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Run the real desktop entry with synthetic owner events and no OS integration."""

import sys
from types import SimpleNamespace

import pytest

from bio_ce import desktop
from bio_ce.webview import app


class Signal(list):
    def __iadd__(self, callback):
        self.append(callback)
        return self

    def __isub__(self, callback):
        self.remove(callback)
        return self

    def fire(self, *args):
        for callback in tuple(self):
            callback(*args)


@pytest.mark.parametrize("installed", [True, False])
def test_entry_pumps_projects_on_owner_after_notice_and_stops_before_data_close(monkeypatch, tmp_path, installed):
    native = SimpleNamespace(FormClosing=Signal(), IsDisposed=False, InvokeRequired=False, IsHandleCreated=True)
    window = SimpleNamespace(native=native, events=SimpleNamespace(shown=Signal()))
    trace = []
    ticks = Signal()
    exposed = {}
    on_owner = False

    def invoke(target, work):
        nonlocal on_owner
        assert target is window
        on_owner = True
        try:
            work()
        finally:
            on_owner = False

    class Projects:
        def __init__(self, owner, context):
            assert on_owner and owner is native
            self.context = context
            trace.append("attach")

        def tick(self):
            trace.append(self.context.state)

        def close(self):
            trace.append("close")

    class Timer:
        Tick = ticks

        def Start(self):
            assert on_owner and 0 < self.Interval <= 2000

        def Stop(self):
            pass

        def Dispose(self):
            trace.append("dispose")

    def make_window(_title, **kwargs):
        exposed.update(kwargs)
        return window

    def create_bridge(ctx, **kwargs):
        exposed.update(kwargs)
        exposed["context"] = ctx
        return app_bridge(ctx)

    def pump(**kwargs):
        window.events.shown.fire()
        ctx = exposed["context"]
        assert ctx.state == "privacy"
        assert exposed["current_only"]() is False
        assert isinstance(exposed["js_api"], app_bridge)
        ctx.open_data()
        assert exposed["current_only"]() is True
        ticks.fire(None, None)
        if installed:
            assert trace.count("attach") == 1 and "ready" in trace
        else:
            assert not trace
        native.FormClosing.fire(None, None)
        before = trace.copy()
        ticks.fire(None, None)
        assert trace == before

    def open_synthetic(ctx):
        ctx.service = SimpleNamespace(close=lambda: trace.append("data closed"))
        ctx.state = "ready"

    app_bridge = app.Bridge
    monkeypatch.setattr(sys, "frozen", installed, raising=False)
    monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(settings={}, start=pump, create_window=make_window))
    monkeypatch.setitem(sys.modules, "System.Windows.Forms", SimpleNamespace(Timer=Timer))
    monkeypatch.setitem(sys.modules, "bio_ce.desktop_projects", SimpleNamespace(DesktopProjects=Projects))
    monkeypatch.setitem(sys.modules, "bio_ce.project_entry", SimpleNamespace(current_mode=lambda ctx: ctx.state == "ready"))
    monkeypatch.setattr(desktop, "claim_single_instance", lambda: object())
    monkeypatch.setattr(desktop, "privacy_acknowledged", lambda path: False)
    monkeypatch.setattr(desktop.AppDataPaths, "from_local_app_data", lambda: SimpleNamespace(settings_file=tmp_path / "s"))
    monkeypatch.setattr(app, "webview2_version", lambda: "synthetic")
    monkeypatch.setattr(app, "Bridge", create_bridge)
    monkeypatch.setattr(app, "open_data", open_synthetic)
    monkeypatch.setattr(app, "on_ui_thread", invoke)
    monkeypatch.setattr(app, "dark_title_bar", lambda window: None)
    monkeypatch.setattr(app, "guard_navigation", lambda window: None)
    monkeypatch.setattr(app.Maintenance, "start", lambda self: None)
    assert app.run() == 0
    assert trace[-1] == "data closed"
    if installed:
        assert trace.count("close") == trace.count("dispose") == 1
    else:
        assert trace == ["data closed"]
