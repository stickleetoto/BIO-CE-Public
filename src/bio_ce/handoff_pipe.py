# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Local Windows handoff channel. The caller owns HELLO/READY, JSON validation and approval state.

One owner per endpoint. Close the channel after one exchange. Keep a separate PeerPin only while a
review is pending, require it on reconnection, and close it on all terminal paths.
"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import math
import os
import time

from bio_ce import handoff_peer as peer
from bio_ce.handoff_peer import Identity, PeerPin, PipeError, Verifier, _check_pair

if os.name == "nt":
    import _winapi as win


_MAX_FRAME = 65536
_CLIENT_RIGHTS = 0x00100003  # SYNCHRONIZE | FILE_READ_DATA | FILE_WRITE_DATA, never FILE_CREATE_PIPE_INSTANCE
_CLIENT_FLAGS = 0x40110000  # FILE_FLAG_OVERLAPPED | SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION


def _pipe_name(logon: str) -> str:
    peer.check_logon(logon)
    suffix = hashlib.sha256(logon.encode("ascii")).hexdigest()
    return "\\\\.\\pipe\\BIO-CE-handoff-v1-" + suffix


def _security_descriptor(logon: str) -> str:
    peer.check_logon(logon)
    # Allow attribute reads only on the same logon's pipe. Do not request
    # FILE_GENERIC_WRITE: its append bit also grants FILE_CREATE_PIPE_INSTANCE.
    allowed = _CLIENT_RIGHTS | 0x80  # FILE_READ_ATTRIBUTES
    return f"D:P(D;;GA;;;AN)(D;;GA;;;NU)(A;;0x{allowed:08x};;;{logon})"


def _header(body: bytes) -> bytes:
    if type(body) is not bytes or not 1 <= len(body) <= _MAX_FRAME:
        raise PipeError()
    return len(body).to_bytes(4, "little")


def _length(header: bytes) -> int:
    if type(header) is not bytes or len(header) != 4:
        raise PipeError()
    size = int.from_bytes(header, "little")
    if not 1 <= size <= _MAX_FRAME:
        raise PipeError()
    return size


def _deadline(seconds: float) -> float:
    if type(seconds) not in (int, float) or not 0 < seconds <= 60:
        raise PipeError()
    return time.monotonic() + seconds


def _remaining(deadline: float) -> int:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise PipeError()
    return math.ceil(remaining * 1000)


def _cancel_and_drain(operation) -> None:
    try:
        operation.cancel()
    finally:
        try:
            operation.GetOverlappedResult(True)
        except OSError:
            pass


def _complete(operation, deadline: float) -> int:
    # Each overlapped object owns its event and I/O buffer. A timed-out operation must
    # finish cancellation before disconnection, handle reuse or disposal of that buffer.
    try:
        if win.WaitForSingleObject(operation.event, _remaining(deadline)) != 0:
            raise PipeError()
    except BaseException:
        _cancel_and_drain(operation)
        raise
    count, error = operation.GetOverlappedResult(True)
    if error:
        raise PipeError()
    _remaining(deadline)
    return count


def _read(handle: int, size: int, deadline: float) -> bytes:
    buf = bytearray()
    try:
        while len(buf) < size:
            _remaining(deadline)
            operation, _ = win.ReadFile(handle, size - len(buf), True)
            count = _complete(operation, deadline)
            if not count:
                raise PipeError()
            buf.extend(operation.getbuffer())
        return bytes(buf)
    finally:
        buf[:] = b"\0" * len(buf)


def _write(handle: int, data: bytes, deadline: float, guard=None) -> None:
    offset = 0
    while offset < len(data):
        _remaining(deadline)
        if guard is not None and guard() is not True:
            raise PipeError()
        operation, _ = win.WriteFile(handle, data[offset:], True)
        count = _complete(operation, deadline)
        if not count:
            raise PipeError()
        offset += count


def _finish(handle: int, deadline: float) -> None:
    # DisconnectNamedPipe discards unread replies. Wait for the client to close its
    # end, without an unbounded FlushFileBuffers or an extra application message.
    try:
        _read(handle, 1, deadline)
    except OSError as error:
        if error.winerror in (109, 232, 233):
            return
        raise
    raise PipeError()  # trailing data after the last reply


class Channel:
    def __init__(self, handle: int, local: Identity, pin: PeerPin, deadline: float):
        self._handle = handle
        self._local = local
        self._pin = pin
        self._deadline = deadline
        self._sent_last = False
        self._send_guard = None

    def guard_reply(self, check) -> None:
        """Bind the final owner cancellation check to this one exchange."""
        if self._send_guard is not None or not callable(check):
            raise PipeError()
        self._send_guard = check

    @property
    def peer(self) -> Identity:
        return self._pin.identity

    def _check(self) -> None:
        _remaining(self._deadline)
        if not self._handle:
            raise PipeError()
        self._pin.check()
        if peer.pipe_pid(self._handle, self._local.role) != self.peer.pid:
            raise PipeError()
        _remaining(self._deadline)

    def pin(self) -> PeerPin:
        if not self._handle:
            raise PipeError()
        try:
            return self._pin.clone()
        except OSError:
            raise PipeError() from None

    def require(self, original: PeerPin) -> None:
        if not isinstance(original, PeerPin):
            raise PipeError()
        original.check()
        self._check()
        _check_pair(self._local, self.peer, original.identity)

    def send(self, body: bytes) -> None:
        header = _header(body)
        try:
            self._check()
            guard = self._send_guard
            if guard is not None and guard() is not True:
                raise PipeError()
            _write(self._handle, header + body, self._deadline, guard)
            self._sent_last = True
        except (PipeError, OSError):
            self._handle = None
            raise PipeError() from None

    def receive(self) -> bytes:
        try:
            self._check()
            size = _length(_read(self._handle, 4, self._deadline))
            body = _read(self._handle, size, self._deadline)
            self._check()
            self._sent_last = False
            return body
        except (PipeError, OSError):
            self._handle = None
            raise PipeError() from None


@contextmanager
def _channel(handle: int, local: Identity, verify: Verifier, deadline: float, expected: PeerPin | None):
    if os.get_handle_inheritable(handle):
        raise PipeError()
    with PeerPin.acquire(handle, local, verify) as pin:
        channel = Channel(handle, local, pin, deadline)
        try:
            if expected is not None:
                channel.require(expected)
            else:
                channel._check()
            yield channel
            if channel._handle and local.role == "gui" and channel._sent_last:
                _finish(handle, deadline)
        finally:
            channel._handle = None


class PipeServer:
    """One first-instance handle for the GUI lifetime. Only one accept may be active."""

    def __init__(self, verify: Verifier):
        self._handle = None
        self._verify = verify
        self._busy = False
        self._pending = None
        try:
            self._local = peer.local_identity("gui", verify)
            sid = self._local.logon_sid
            self._handle = peer.create_server(_pipe_name(sid), _security_descriptor(sid))
            if os.get_handle_inheritable(self._handle):
                self.close()
                raise PipeError()
        except OSError:
            self.close()
            raise PipeError() from None

    @property
    def closed(self) -> bool:
        return self._handle is None

    def _wait_for_client(self, deadline: float) -> None:
        # A poll lets the GUI check shutdown. A client may connect between
        # WAIT_TIMEOUT and cancellation, so keep one connect across idle polls.
        if self._pending is None:
            self._pending = win.ConnectNamedPipe(self._handle, True)
        millis = _remaining(deadline)
        try:
            result = win.WaitForSingleObject(self._pending.event, millis)
        except OSError:
            self._dispose()
            raise
        if result == win.WAIT_TIMEOUT:
            raise PipeError()
        if result != 0:
            self._dispose()
            raise PipeError()
        _remaining(deadline)
        operation, self._pending = self._pending, None
        _, error = operation.GetOverlappedResult(True)
        if error:
            raise PipeError()

    @contextmanager
    def accept(self, *, timeout: float = 3.0, exchange_timeout: float = 5.0, expected: PeerPin | None = None):
        if not self._handle or self._busy:
            raise PipeError()
        _deadline(exchange_timeout)
        deadline = _deadline(timeout)
        self._busy = True
        try:
            try:
                self._wait_for_client(deadline)
                with _channel(self._handle, self._local, self._verify, _deadline(exchange_timeout), expected) as channel:
                    yield channel
            finally:
                try:
                    if self._handle and self._pending is None:
                        peer.disconnect(self._handle)
                except PipeError:
                    # A damaged listener must never be reused or silently replaced.
                    self._dispose()
                    raise
        except OSError:
            raise PipeError() from None
        finally:
            self._busy = False

    def close(self) -> None:
        if self._busy:
            raise PipeError()
        self._dispose()

    def _dispose(self) -> None:
        if self._handle:
            handle, self._handle = self._handle, None
            try:
                if self._pending is not None:
                    operation, self._pending = self._pending, None
                    _cancel_and_drain(operation)
            finally:
                win.CloseHandle(handle)

    def __enter__(self):
        if not self._handle:
            raise PipeError()
        return self

    def __exit__(self, *args):
        self.close()


def _dial(name: str, deadline: float) -> int:
    while True:
        _remaining(deadline)
        try:
            return win.CreateFile(name, _CLIENT_RIGHTS, 0, 0, 3, _CLIENT_FLAGS, 0)
        except OSError as error:
            if error.winerror != 231:  # ERROR_PIPE_BUSY, before any connection or frame
                raise
            win.WaitNamedPipe(name, _remaining(deadline))


@contextmanager
def connect(verify: Verifier, *, timeout: float = 3.0, expected: PeerPin | None = None):
    """Connect once. A busy first instance can be awaited, never replay an exchange."""
    deadline = _deadline(timeout)
    try:
        local = peer.local_identity("mcp", verify)
        handle = _dial(_pipe_name(local.logon_sid), deadline)
        try:
            with _channel(handle, local, verify, deadline, expected) as channel:
                yield channel
        finally:
            win.CloseHandle(handle)
    except OSError:
        raise PipeError() from None
