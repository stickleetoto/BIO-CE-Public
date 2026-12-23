# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Real Windows pipe I/O. Both ends use a synthetic name and injected test-only image evidence."""

from contextlib import contextmanager
import multiprocessing
import os
import secrets
import sys
import time
from unittest.mock import patch

import pytest

from bio_ce import handoff_pipe as pipe


pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows named pipes")
HELLO = b'{"kind":"HELLO"}'
READY = b'{"kind":"READY"}'
BODY = b'{"text":"' + b"x" * (65536 - 11) + b'"}'
ACK = b'{"kind":"PENDING"}'


def _image(identity):
    # Synthetic process evidence. No registry, product installation or reusable exemption.
    return any(os.path.samefile(identity.image, image)
               for image in {sys.executable, getattr(sys, "_base_executable", sys.executable)})


def _run_gui(name, ready, release, client_pid, scenario):
    with patch.object(pipe, "_pipe_name", return_value=name):
        def verify(identity):
            if identity.role == "mcp":
                return identity.pid == client_pid and scenario != "deny_client" and _image(identity)
            return identity.role == "gui" and identity.pid == os.getpid() and _image(identity)

        with pipe.PipeServer(verify) as server:
            if scenario == "poll_boundary":
                # Release the client only AFTER a real idle poll timed out. Let the
                # kernel complete its connect before the server observes the timeout.
                native_wait = pipe.win.WaitForSingleObject

                def client_in_gap(event, millis):
                    outcome = native_wait(event, millis)
                    assert outcome == pipe.win.WAIT_TIMEOUT
                    ready.set()
                    assert native_wait(event, 5000) == 0
                    return outcome

                with patch.object(pipe.win, "WaitForSingleObject", client_in_gap):
                    with pytest.raises(pipe.PipeError):
                        with server.accept(timeout=.05):
                            pytest.fail("an expired poll accepted a peer")
                with server.accept(timeout=3) as channel:
                    assert channel.peer.pid == client_pid
                    assert channel.receive() == HELLO
                    channel.send(READY)
                assert release.wait(8)
                return
            ready.set()
            if scenario == "deny_client":
                with pytest.raises(pipe.PipeError):
                    with server.accept(timeout=5) as channel:
                        pytest.fail("rejected process reached the frame reader")
            elif scenario == "deny_server":
                with pytest.raises(pipe.PipeError):
                    with server.accept(timeout=5) as channel:
                        channel.receive()
            elif scenario == "idle":
                with server.accept(timeout=5) as channel:
                    assert channel.receive() == HELLO
                    assert release.wait(8)
            else:
                with server.accept(timeout=5) as channel:
                    assert channel.peer.pid == client_pid and channel.peer.role == "mcp"
                    assert not os.get_handle_inheritable(channel._handle)
                    assert channel.receive() == HELLO
                    channel.send(READY)
                    assert channel.receive() == BODY
                    channel.send(ACK)
                    # Retain the original process while releasing the pipe for review.
                    saved = channel.pin()
                with saved:
                    saved.check()
                    with server.accept(timeout=5, expected=saved) as poll:
                        poll.require(saved)
                        assert poll.receive() == HELLO
                        poll.send(READY)
            assert release.wait(8)


@contextmanager
def _server(scenario):
    name = "\\\\.\\pipe\\BIO-CE-test-" + secrets.token_hex(16)
    ctx = multiprocessing.get_context("spawn")
    ready, release = ctx.Event(), ctx.Event()
    child = ctx.Process(target=_run_gui, args=(name, ready, release, os.getpid(), scenario))
    with patch.object(pipe, "_pipe_name", return_value=name):
        child.start()
        try:
            deadline = time.monotonic() + 12
            while not ready.wait(.1):
                assert child.is_alive() and time.monotonic() < deadline, "synthetic server did not start"
            try:
                yield child.pid
            except pipe.PipeError as failure:
                cause = failure.__context__
                if isinstance(cause, OSError):
                    trace = cause.__traceback__
                    while trace and trace.tb_next:
                        trace = trace.tb_next
                    source = trace.tb_frame.f_code.co_name if trace else "unknown"
                    failure.add_note(f"synthetic pipe: {source}, winerror={getattr(cause, 'winerror', None)}")
                raise
            release.set()
            child.join(10)
            assert child.exitcode == 0
        finally:
            release.set()
            if child.is_alive():
                child.terminate()
                child.join(5)
            child.close()


def test_two_process_max_frame_and_pinned_reconnect_then_process_exit():
    seen = []

    def verify(identity):
        seen.append((identity.role, identity.pid))
        return _image(identity)

    with _server("roundtrip") as pid:
        with pytest.raises(pipe.PipeError):
            with pipe.PipeServer(verify):
                pytest.fail("second server claimed an existing pipe")
        with pipe.connect(verify, timeout=5) as channel:
            assert channel.peer.pid == pid and channel.peer.role == "gui"
            assert not os.get_handle_inheritable(channel._handle)
            assert ("mcp", os.getpid()) in seen and ("gui", pid) in seen
            saved = channel.pin()
            channel.send(HELLO)
            assert channel.receive() == READY
            channel.send(BODY)
            assert channel.receive() == ACK
        saved.check()
        with pipe.connect(verify, timeout=5, expected=saved) as poll:
            poll.require(saved)
            poll.send(HELLO)
            assert poll.receive() == READY
    with saved, pytest.raises(pipe.PipeError):
        saved.check()


@pytest.mark.parametrize("verdict", [False, None, 1, "exception"])
def test_client_requires_positive_gui_verdict_before_any_frame(verdict):
    def verify(identity):
        if identity.role == "gui":
            if verdict == "exception":
                raise ValueError("synthetic confidential diagnostic")
            return verdict
        return _image(identity)

    with _server("deny_server"):
        with pytest.raises(pipe.PipeError) as rejected:
            with pipe.connect(verify, timeout=3):
                pytest.fail("unverified server reached the sender")
        assert "confidential" not in str(rejected.value)


def test_gui_rejects_untrusted_client_before_reading():
    with _server("deny_client"), pytest.raises(pipe.PipeError):
        with pipe.connect(_image, timeout=3) as channel:
            channel.send(HELLO)
            channel.receive()


def test_read_deadline_does_not_depend_on_server_returning():
    with _server("idle"):
        with pipe.connect(_image, timeout=1) as channel:
            channel.send(HELLO)
            start = time.monotonic()
            with pytest.raises(pipe.PipeError):
                channel.receive()
            assert time.monotonic() - start < 4


def test_listener_timeout_preserves_first_instance_and_close_releases_it():
    name = "\\\\.\\pipe\\BIO-CE-test-" + secrets.token_hex(16)
    with patch.object(pipe, "_pipe_name", return_value=name):
        with pipe.PipeServer(_image) as server:
            with pytest.raises(pipe.PipeError):
                with server.accept(timeout=0.1):
                    pytest.fail("no client exists")
            with pytest.raises(pipe.PipeError):
                with pipe.PipeServer(_image):
                    pytest.fail("timed-out listener lost exclusivity")
        with pipe.PipeServer(_image):
            pass
        with pytest.raises(pipe.PipeError):
            with pipe.connect(_image, timeout=0.2):
                pytest.fail("closed server was still reachable")


def test_client_connecting_at_idle_poll_boundary_is_checked_once_without_redial():
    with _server("poll_boundary") as pid:
        with pipe.connect(_image, timeout=5) as channel:
            assert channel.peer.pid == pid
            channel.send(HELLO)
            assert channel.receive() == READY


def test_failed_wait_retires_listener_and_drains_pending_connect():
    name = "\\\\.\\pipe\\BIO-CE-test-" + secrets.token_hex(16)
    with patch.object(pipe, "_pipe_name", return_value=name):
        with pipe.PipeServer(_image) as server:
            with patch.object(pipe.win, "WaitForSingleObject", side_effect=OSError("wait failed")):
                with pytest.raises(pipe.PipeError):
                    with server.accept(timeout=1):
                        pytest.fail("an invalid wait reached the frame reader")
            assert server.closed
        with pipe.PipeServer(_image):
            pass
