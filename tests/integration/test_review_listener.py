# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A synthetic channel and owner loop. Never open a Windows pipe or a form."""

from contextlib import contextmanager
from queue import Queue
from threading import Event, current_thread
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize("interrupted", [False, True])
def test_listener_serializes_owner_work_and_drops_stopped_replies(monkeypatch, interrupted):
    from bio_ce import desktop_projects as module

    fired, released = Event(), Event()
    queued, sent, seen = Queue(), [], []
    owner = SimpleNamespace(BeginInvoke=queued.put)
    controls = SimpleNamespace(stopped=Event(), action=lambda task: task)
    ui_thread = current_thread()

    class Server:
        closed = False

        def __init__(self, verify):
            pass

        def __enter__(self):
            return self

        @contextmanager
        def accept(self, **kwargs):
            if fired.is_set():
                self.closed = True
                raise module.PipeError()
            fired.set()
            yield object()

        def __exit__(self, *args):
            released.set()

    class Reviews:
        def __init__(self, database, verify, factory, timers, *, report):
            assert current_thread() is ui_thread and factory is controls
            timers.at(0, lambda: seen.append("expire"))
            timers.at(0, lambda: seen.append("cancelled")).cancel()

        def tick(self):
            seen.append("tick")

        def close(self):
            seen.append("closed")

    def receive(channel, desk, *, on_owner):
        def dispatch():
            assert current_thread() is ui_thread
            seen.append("dispatch")
            if interrupted:
                controls.stopped.set()
            return "answer"

        sent.append(on_owner(dispatch))

    monkeypatch.setattr(module, "winforms_factory", lambda owner, **kw: controls)
    monkeypatch.setattr(module, "DesktopReviews", Reviews)
    monkeypatch.setattr(module, "PipeServer", Server)
    monkeypatch.setattr(module, "receive_review", receive)
    listener = module.ReviewListener(owner, "synthetic", lambda identity: True, lambda result: None)
    try:
        callback = queued.get(timeout=3)
        listener.tick()
        listener.tick()
        callback()
        assert released.wait(3)
        assert controls.stopped.wait(1)
        assert sent == ([] if interrupted else ["answer"])
        assert seen.count("dispatch") == seen.count("expire") == 1
        assert "cancelled" not in seen and seen.count("tick") == 2
    finally:
        listener.close()
        listener.close()
    assert seen.count("closed") == 1
