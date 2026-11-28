# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Whether a process still runs: the one check every part of BIO CE uses (D-152, owner 2026-11-28).

On Windows a process that has ended keeps its object, with its ID, its start time and its exit code, while any program
still holds a handle to it (its parent, a launcher, a debugger). OpenProcess then still succeeds, so "it can be opened"
does not mean "it runs" (D-152: the D-127 guard took a killed writer for a running one and skipped its file checks).
The exit code alone can't say either: a process that ended with code 259 reads as STILL_ACTIVE. So the check opens the
process for SYNCHRONIZE and waits on it with a zero timeout: an ended process is signalled at once, a running one is
not. That is what the kernel itself answers, whatever the exit code.

Three answers:

- ``RUNNING``: it runs; with ``started`` given, it is that very process (same start time, so its ID was not reused);
- ``ENDED``: it has ended, there is no process with that ID, or the ID now belongs to a process that started at
  another time;
- ``UNKNOWN``: it can't be checked (access denied, or a call failed). Owner 2026-11-28 item 2 (option B): nothing
  takes it for running; a caller that must not act on a process that may still run checks for ``ENDED`` instead.

Elsewhere than Windows (tests only: BIO CE runs on Windows) a signal 0 answers; no start times there.
"""

from __future__ import annotations

import os
import sys

RUNNING = "running"
ENDED = "ended"
UNKNOWN = "unknown"

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _kernel32.WaitForSingleObject.restype = wintypes.DWORD
    _kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    _kernel32.GetProcessTimes.restype = wintypes.BOOL
    _kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    _kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    _kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)

    _SYNCHRONIZE = 0x00100000
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _WAIT_OBJECT_0 = 0
    _WAIT_TIMEOUT = 0x102
    _ERROR_INVALID_PARAMETER = 87  # OpenProcess: no process has this ID

    def _start_time(handle) -> int:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not _kernel32.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            return 0
        return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime

    def _check(pid: int) -> tuple[str, int]:
        handle = _kernel32.OpenProcess(_SYNCHRONIZE | _PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return (ENDED if ctypes.get_last_error() == _ERROR_INVALID_PARAMETER else UNKNOWN), 0
        try:
            waited = _kernel32.WaitForSingleObject(handle, 0)
            if waited == _WAIT_OBJECT_0:
                return ENDED, 0  # ended; only its object is left, held by some program
            if waited != _WAIT_TIMEOUT:
                return UNKNOWN, 0
            started = _start_time(handle)
            return (RUNNING, started) if started else (UNKNOWN, 0)
        finally:
            _kernel32.CloseHandle(handle)

    THIS_PROCESS_STARTED = _start_time(_kernel32.GetCurrentProcess())
else:
    def _check(pid: int) -> tuple[str, int]:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return ENDED, 0
        except OSError:
            return UNKNOWN, 0
        return RUNNING, 0

    THIS_PROCESS_STARTED = 0


def process_state(pid: int, started: int | None = None) -> str:
    """``RUNNING``, ``ENDED`` or ``UNKNOWN`` for the process with this ID; ``started``: the start time recorded for
    it (``THIS_PROCESS_STARTED`` of that process), so a reused ID is not taken for it."""
    if pid <= 0:
        return ENDED
    state, now = _check(pid)
    if state == RUNNING and started and now and now != started:
        return ENDED  # the recorded process ended; another one has its ID now
    return state


def process_started(pid: int) -> int | None:
    """The start time of the running process with this ID (0 where start times aren't known); None when it is not
    running or can't be checked."""
    if pid <= 0:
        return None
    state, now = _check(pid)
    return now if state == RUNNING else None


def process_alive(pid: int, started: int | None = None) -> bool:
    """True only when the process runs (``RUNNING``): an ended one, or one that can't be checked, is not."""
    return process_state(pid, started) == RUNNING


__all__ = ["ENDED", "RUNNING", "THIS_PROCESS_STARTED", "UNKNOWN", "process_alive", "process_started", "process_state"]
