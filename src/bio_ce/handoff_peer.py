# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Windows process evidence for a local handoff. No token impersonation or path-based trust fallback."""

from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
from dataclasses import dataclass
import os
import re
from typing import Callable

from bio_ce.handoff_install import InstalledTrust


class PipeError(Exception):
    """Deliberately free of identifiers, paths, frame contents and verifier diagnostics."""

    def __init__(self):
        super().__init__("Handoff transport unavailable.")


@dataclass(frozen=True, slots=True, repr=False)
class Identity:
    pid: int
    created: int  # process creation FILETIME, with no float conversion
    user_sid: str
    logon_sid: str
    session: int
    integrity: int
    elevated: bool
    image: str
    role: str


Verifier = Callable[[Identity], bool]


def check_logon(sid: str) -> None:
    if not isinstance(sid, str) or not re.fullmatch(r"S-1-5-5-[0-9]{1,10}-[0-9]{1,10}", sid):
        raise PipeError()
    if any(int(n) > 0xFFFFFFFF for n in sid.split("-")[-2:]):
        raise PipeError()


def _ordinary(identity: Identity) -> None:
    check_logon(identity.logon_sid)
    if (identity.role not in ("gui", "mcp") or not identity.image
            or identity.pid <= 0 or identity.created <= 0 or identity.session <= 0
            or identity.elevated is not False or identity.integrity != 0x2000
            or not re.fullmatch(r"S-1-(?:5-21|12-1)(?:-[0-9]{1,10}){4}", identity.user_sid)):
        raise PipeError()


def _check_pair(local: Identity, peer: Identity, previous: Identity | None = None) -> None:
    _ordinary(local)
    _ordinary(peer)
    if (local.role == peer.role or local.pid == peer.pid or local.user_sid != peer.user_sid
            or local.logon_sid != peer.logon_sid or local.session != peer.session
            or (previous is not None and peer != previous)):
        raise PipeError()


def _trust(verify: Verifier, identity: Identity) -> None:
    try:
        accepted = verify(identity) is True
    except Exception:
        accepted = False
    if not accepted:
        raise PipeError()


class _Sid(c.Structure):
    _fields_ = [("sid", c.c_void_p), ("attributes", w.DWORD)]


class _Groups(c.Structure):
    _fields_ = [("count", w.DWORD), ("groups", _Sid * 1)]


class _Security(c.Structure):
    _fields_ = [("length", w.DWORD), ("descriptor", c.c_void_p), ("inherit", w.BOOL)]


if os.name == "nt":
    import _winapi as win

    _kernel = c.WinDLL("kernel32", use_last_error=True)
    _advapi = c.WinDLL("advapi32", use_last_error=True)

    def _bind(lib, name, result, *types):
        func = getattr(lib, name)
        func.argtypes, func.restype = types, result
        return func

    _ptr = c.c_void_p
    _dword = c.POINTER(w.DWORD)
    _open = _bind(_kernel, "OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
    _times = _bind(_kernel, "GetProcessTimes", w.BOOL, w.HANDLE, _ptr, _ptr, _ptr, _ptr)
    _pid = _bind(_kernel, "GetProcessId", w.DWORD, w.HANDLE)
    _image = _bind(_kernel, "QueryFullProcessImageNameW", w.BOOL, w.HANDLE, w.DWORD, w.LPWSTR, _dword)
    _token = _bind(_advapi, "OpenProcessToken", w.BOOL, w.HANDLE, w.DWORD, c.POINTER(w.HANDLE))
    _info = _bind(_advapi, "GetTokenInformation", w.BOOL, w.HANDLE, w.DWORD, _ptr, w.DWORD, _dword)
    _convert = _bind(_advapi, "ConvertSidToStringSidW", w.BOOL, _ptr, c.POINTER(w.LPWSTR))
    _free = _bind(_kernel, "LocalFree", _ptr, _ptr)
    _sddl = _bind(_advapi, "ConvertStringSecurityDescriptorToSecurityDescriptorW", w.BOOL,
                  w.LPCWSTR, w.DWORD, c.POINTER(_ptr), _ptr)
    _client = _bind(_kernel, "GetNamedPipeClientProcessId", w.BOOL, w.HANDLE, _dword)
    _server = _bind(_kernel, "GetNamedPipeServerProcessId", w.BOOL, w.HANDLE, _dword)
    _disconnect = _bind(_kernel, "DisconnectNamedPipe", w.BOOL, w.HANDLE)


def create_server(name: str, descriptor: str) -> int:
    raw = c.c_void_p()
    if not _sddl(descriptor, 1, c.byref(raw), None):
        raise PipeError()
    try:
        security = _Security(c.sizeof(_Security), raw, False)
        # DUPLEX | FIRST_PIPE_INSTANCE | OVERLAPPED, byte mode | REJECT_REMOTE_CLIENTS.
        return win.CreateNamedPipe(name, 0x40080003, 0x8, 1, 65540, 65540, 0, c.addressof(security))
    finally:
        _free(raw)


def disconnect(handle: int) -> None:
    if not _disconnect(handle) and c.get_last_error() != 233:  # ERROR_PIPE_NOT_CONNECTED
        raise PipeError()


def _sid(pointer: int) -> str:
    value = w.LPWSTR()
    if not pointer or not _convert(pointer, c.byref(value)):
        raise PipeError()
    try:
        return value.value
    finally:
        _free(value)


def _token_dword(token: int, kind: int) -> int:
    # TokenSessionId and TOKEN_ELEVATION are each exactly one DWORD.
    # Do not depend on support for a zero-length probe for fixed-size classes.
    value, size = w.DWORD(), w.DWORD()
    if not _info(token, kind, c.byref(value), c.sizeof(value), c.byref(size)) or size.value != c.sizeof(value):
        raise PipeError()
    return value.value


def _information(token: int, kind: int):
    size = w.DWORD()
    if _info(token, kind, None, 0, c.byref(size)) or c.get_last_error() != 122 or not 4 <= size.value <= 1048576:
        raise PipeError()
    buf = c.create_string_buffer(size.value)
    if not _info(token, kind, buf, len(buf), c.byref(size)):
        raise PipeError()
    return buf


def _groups(token: int) -> str:
    # Logon SID and INTERACTIVE must be enabled on the process's own primary token.
    buf = _information(token, 2)
    count = w.DWORD.from_buffer(buf).value
    offset = _Groups.groups.offset
    if offset + count * c.sizeof(_Sid) > len(buf):
        raise PipeError()
    logons = []
    interactive = False
    for group in (_Sid * count).from_buffer(buf, offset):
        if not group.attributes & 4 or group.attributes & 16:  # disabled or deny-only
            continue
        sid = _sid(group.sid)
        if sid in ("S-1-5-2", "S-1-5-7"):
            raise PipeError()
        if sid == "S-1-5-4":
            interactive = True
        if group.attributes & 0xC0000000 == 0xC0000000:
            logons.append(sid)
    if not interactive or len(logons) != 1:
        raise PipeError()
    return logons[0]


def _live(handle: int) -> None:
    if win.WaitForSingleObject(handle, 0) != 258:  # WAIT_TIMEOUT
        raise PipeError()


def _inspect(handle: int, role: str) -> Identity:
    _live(handle)
    times = [c.c_ulonglong() for _ in range(4)]
    image = c.create_unicode_buffer(32768)
    size = w.DWORD(len(image))
    if not _times(handle, *(c.byref(t) for t in times)) or not _image(handle, 0, image, c.byref(size)):
        raise PipeError()
    token = w.HANDLE()
    if not _token(handle, 8, c.byref(token)):  # TOKEN_QUERY
        raise PipeError()
    try:
        user = _information(token.value, 1)
        level = _information(token.value, 25)
        integrity = _sid(_Sid.from_buffer(level).sid)
        if integrity != "S-1-16-8192":
            raise PipeError()
        identity = Identity(
            _pid(handle), times[0].value, _sid(_Sid.from_buffer(user).sid), _groups(token.value),
            _token_dword(token.value, 12), 8192,
            bool(_token_dword(token.value, 20)), image.value, role,
        )
    finally:
        win.CloseHandle(token.value)
    _live(handle)
    _ordinary(identity)
    return identity


def _open_process(pid: int) -> int:
    if os.name != "nt" or pid <= 0:
        raise PipeError()
    handle = _open(0x101000, False, pid)  # SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        raise PipeError()
    return handle


def local_identity(role: str, verify: Verifier) -> Identity:
    handle = _open_process(os.getpid())
    try:
        identity = _inspect(handle, role)
        _trust(verify, identity)
        return identity
    finally:
        win.CloseHandle(handle)


def pipe_pid(handle: int, role: str) -> int:
    pid = w.DWORD()
    if not (_client if role == "gui" else _server)(handle, c.byref(pid)) or not pid.value:
        raise PipeError()
    return pid.value


class PeerPin:
    """Own a process handle independently of the transient pipe connection. Close at review end."""

    def __init__(self, handle: int, identity: Identity, local: Identity, verify: Verifier):
        self._handle = handle
        self._identity = identity
        self._local = local
        self._verify = verify

    @property
    def identity(self) -> Identity:
        return self._identity

    @classmethod
    def acquire(cls, pipe: int, local: Identity, verify: Verifier) -> PeerPin:
        pid = pipe_pid(pipe, local.role)
        handle = _open_process(pid)
        try:
            peer = _inspect(handle, "mcp" if local.role == "gui" else "gui")
            _check_pair(local, peer)
            _trust(verify, peer)
            if peer.pid != pid or pipe_pid(pipe, local.role) != pid:
                raise PipeError()
            _live(handle)
            return cls(handle, peer, local, verify)
        except BaseException:
            win.CloseHandle(handle)
            raise

    def check(self) -> None:
        if not self._handle:
            raise PipeError()
        try:
            handle = _open_process(os.getpid())
            try:
                local = _inspect(handle, self._local.role)
                if local != self._local:
                    raise PipeError()
                peer = _inspect(self._handle, self.identity.role)
                _check_pair(local, peer, self.identity)
                if type(self._verify) is InstalledTrust:
                    if self._verify.verify_pair(local, peer) is not True:
                        raise PipeError()
                else:
                    _trust(self._verify, local)
                    _trust(self._verify, peer)
                # Verify both original handles again after the potentially slow inventory.
                if (_inspect(handle, local.role) != local
                        or _inspect(self._handle, peer.role) != peer):
                    raise PipeError()
                _live(self._handle)
            finally:
                win.CloseHandle(handle)
        except OSError:
            raise PipeError() from None

    def clone(self) -> PeerPin:
        self.check()
        current = win.GetCurrentProcess()
        handle = win.DuplicateHandle(current, self._handle, current, 0, False, 2)
        return PeerPin(handle, self.identity, self._local, self._verify)

    def close(self) -> None:
        if self._handle:
            handle, self._handle = self._handle, None
            win.CloseHandle(handle)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
