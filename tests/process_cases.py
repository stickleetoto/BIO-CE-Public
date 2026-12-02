# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Processes for the D-152 tests (owner 2026-11-28): one that has ended while its parent still holds its handle, one
that can't be checked, and the start time of a child. Windows only.

Each child is started from the base interpreter, not this environment's python.exe: a virtual environment's python.exe
is a launcher that starts the real interpreter as its own child, so the test would hold the launcher's handle, not the
handle of the process it means. (In the D-152 failures some program held the ended writer's handle for a few
milliseconds; it happens without a launcher too, and which program it was is not known.)"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import subprocess
import sys
import unittest

BASE_PYTHON = getattr(sys, "_base_executable", sys.executable)
ENVIRONMENT = {**os.environ, "PYTHONPATH": os.pathsep.join(entry for entry in sys.path if entry)}

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
_kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)

# The child takes every right to itself away (an empty, protected DACL): another process of the same user then gets
# "access denied" from OpenProcess, as for a process of another user. The test's own handle, from the start, still
# works (it can end it).
UNCHECKABLE = r"""
import ctypes, sys
from ctypes import wintypes
advapi32 = ctypes.WinDLL('advapi32', use_last_error=True)
kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
kernel32.GetCurrentProcess.restype = wintypes.HANDLE
advapi32.SetSecurityInfo.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p,
                                     ctypes.c_void_p, ctypes.c_void_p)
descriptor, dacl = ctypes.c_void_p(), ctypes.c_void_p()
present, defaulted = wintypes.BOOL(), wintypes.BOOL()
assert advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW('D:P', 1, ctypes.byref(descriptor), None)
assert advapi32.GetSecurityDescriptorDacl(descriptor, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted))
error = advapi32.SetSecurityInfo(kernel32.GetCurrentProcess(), 6, 4, None, None, dacl, None)  # kernel object, DACL
print('ready' if error == 0 else f'failed {error}', flush=True)
sys.stdin.read()  # until the test closes stdin
"""


def start_time(child: subprocess.Popen) -> int:
    """The child's start time (FILETIME), read through the test's own handle."""
    times = [wintypes.FILETIME() for _ in range(4)]
    assert _kernel32.GetProcessTimes(wintypes.HANDLE(int(child._handle)), *(ctypes.byref(t) for t in times))
    return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime


def open_error(pid: int) -> int:
    """0 when OpenProcess (query, wait) works for ``pid``; else its error (5: access denied, 87: no such process)."""
    handle = _kernel32.OpenProcess(0x00101000, False, pid)  # SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ctypes.get_last_error()
    _kernel32.CloseHandle(handle)
    return 0


def ended_but_held(code: int = 9, script: str | None = None, *arguments: str) -> subprocess.Popen:
    """A child that has ended (with ``code``, or as ``script`` ends) and whose handle the test still holds (the
    returned Popen object): Windows keeps the process object, so OpenProcess still works for its ID."""
    child = subprocess.Popen([BASE_PYTHON, "-c", script or f"import os; os._exit({code})", *arguments],
                             env=ENVIRONMENT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    child.output, child.errors = child.communicate(timeout=120)
    assert open_error(child.pid) == 0, "the ended process can still be opened while its handle is held"
    return child


def running(script: str = "import sys; sys.stdin.read()") -> subprocess.Popen:
    """A child that runs until its stdin is closed (``stop``)."""
    return subprocess.Popen([BASE_PYTHON, "-c", script], env=ENVIRONMENT, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)


def uncheckable() -> subprocess.Popen:
    """A running child that no other process can open (access denied).

    Skips the calling test where this account opens it anyway: an administrator with debug rights, as on GitHub's
    hosted Windows runners (release-qualification 46855136898, 2026-12-02), opens a process whatever its DACL says, so
    the case can't be made there. It runs on a normal user's PC."""
    child = running(UNCHECKABLE)
    line = child.stdout.readline().strip()
    assert line == "ready", line
    error = open_error(child.pid)
    if error == 0:
        stop(child)
        raise unittest.SkipTest("this account opens a process that denies every right (administrator with debug "
                                "rights), so a process that can't be checked can't be made here")
    assert error == 5, f"the child can't be opened: access denied (got error {error})"
    return child


def stop(child: subprocess.Popen) -> None:
    try:
        if child.stdin:
            child.stdin.close()
        child.wait(timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        child.kill()
        child.wait(timeout=30)
    for stream in (child.stdout, child.stderr):
        if stream:
            stream.close()
