# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Explicit hosted test plan. Normal Windows runs always execute the original IPC tests.

Only the hosted jobs load this plugin. They record exactly which cases require
a separate interactive Windows session. Reconcile the original JUnit from both
SQLite versions on that checkout before promotion. The hosted result alone
cannot certify successful communication.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import re
import subprocess
import sys

import pytest

PIPE = "tests/integration/test_handoff_pipe_windows.py::"
RUNTIME = "tests/integration/test_handoff_runtime.py::"
STDIO = "tests/integration/test_project_stdio.py::"
REVIEW = RUNTIME + "test_mcp_and_desktop_with_real_pipe_and_synthetic_decision"
NORMAL = frozenset({
    PIPE + "test_two_process_max_frame_and_pinned_reconnect_then_process_exit",
    *(PIPE + "test_client_requires_positive_gui_verdict_before_any_frame[" + x + "]"
      for x in ("False", "None", "1", "exception")),
    PIPE + "test_gui_rejects_untrusted_client_before_reading",
    PIPE + "test_read_deadline_does_not_depend_on_server_returning",
    PIPE + "test_listener_timeout_preserves_first_instance_and_close_releases_it",
    PIPE + "test_client_connecting_at_idle_poll_boundary_is_checked_once_without_redial",
    PIPE + "test_failed_wait_retires_listener_and_drains_pending_connect",
    *(REVIEW + "[" + x + "]" for x in (
        "approve", "evidence", "reject", "revoke", "tamper", "exit", "interrupt", "restart", "decline-restart")),
    STDIO + "test_two_stdio_hosts_receive_only_the_edited_approval_and_the_hook_rechecks_access",
})
SHARED = frozenset({
    REVIEW + "[offline]",
    RUNTIME + "test_canceled_review_releases_its_slot_while_authority_remains_current",
    RUNTIME + "test_interrupt_during_final_peer_check_blocks_the_approved_frame",
})
PROBES = frozenset("tests/integration/test_windows_ci_role.py::test_windows_process_boundary[" + role + "]"
                   for role in ("gui", "mcp"))


def classify(elevation, integrity, session, interactive):
    if elevation == 1 and integrity == 0x3000:
        return True
    if elevation == 0 and integrity == 0x2000 and session > 0 and interactive:
        return False
    raise pytest.UsageError("Unsupported or ambiguous Windows process identity")


def elevated() -> bool:
    """Observe our process independently of the product. Fail on unknown token state."""
    if sys.platform != "win32":
        raise pytest.UsageError("Windows required for the hosted plan")
    import win32api
    import win32con
    import win32security

    info = ctypes.WinDLL("advapi32", use_last_error=True).GetTokenInformation
    info.argtypes = (wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p,
                     wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
    info.restype = wintypes.BOOL
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        def read(kind, value):
            length = wintypes.DWORD()
            if not info(int(token), kind, ctypes.byref(value), ctypes.sizeof(value), ctypes.byref(length)):
                raise ctypes.WinError(ctypes.get_last_error())
            return length.value

        elevation, session = wintypes.DWORD(), wintypes.DWORD()
        if read(20, elevation) != 4 or read(12, session) != 4:
            raise pytest.UsageError("Invalid token information")
        # TOKEN_MANDATORY_LABEL contains one SID_AND_ATTRIBUTES with an inline S-1-16-RID.
        label = ctypes.create_string_buffer(256)
        length = read(25, label)
        sid = ctypes.c_void_p.from_buffer(label).value
        start = ctypes.addressof(label)
        if not sid or length > ctypes.sizeof(label) or not start <= sid <= start + length - 12:
            raise pytest.UsageError("Invalid mandatory label")
        data = label.raw[sid - start:sid - start + 12]
        if data[:8] != bytes((1, 1, 0, 0, 0, 0, 0, 16)):
            raise pytest.UsageError("Unexpected mandatory label")
        groups = win32security.GetTokenInformation(token, win32security.TokenGroups)
        interactive = any(win32security.ConvertSidToStringSid(s) == "S-1-5-4"
                          and flags & 4 and not flags & 16 for s, flags in groups)
        return classify(elevation.value, int.from_bytes(data[8:], "little"), session.value, interactive)
    finally:
        token.Close()


def checkout():
    values = subprocess.check_output(
        ["git", "rev-parse", "HEAD", "HEAD^{tree}"], text=True).splitlines()
    head, tree = values
    return head, tree


def mode():
    if not elevated():
        return "ordinary"
    head, tree = checkout()
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("GITHUB_SHA") != head:
        raise pytest.UsageError("Hosted plan requires the checked-out workflow SHA")
    if not all(re.fullmatch("[0-9a-f]{40}", field) for field in (head, tree)):
        raise pytest.UsageError("Invalid hosted checkout")
    return "elevated"


def partition(items):
    selected = [i.nodeid for i in items if i.nodeid.startswith((PIPE, RUNTIME, STDIO))]
    if len(selected) != 23 or set(selected) != NORMAL | SHARED or len(NORMAL) != 20:
        raise pytest.UsageError("IPC inventory changed; review both Windows test plans")
    return ([i for i in items if i.nodeid not in NORMAL],
            [i for i in items if i.nodeid in NORMAL])


def complete(lane, passed):
    if lane not in ("ordinary", "elevated"):
        return False
    required = SHARED | PROBES | (NORMAL if lane == "ordinary" else frozenset())
    return len(passed) == len(required) and set(passed) == required


class _Results:
    def __init__(self, lane):
        self.lane = lane
        self.passed = {phase: [] for phase in ("setup", "call", "teardown")}
        self.invalid = False

    def pytest_runtest_logreport(self, report):
        if report.nodeid in NORMAL | SHARED | PROBES:
            if not report.passed or hasattr(report, "wasxfail") or report.when not in self.passed:
                self.invalid = True
            else:
                self.passed[report.when].append(report.nodeid)

    @pytest.hookimpl(tryfirst=True)
    def pytest_sessionfinish(self, session, exitstatus):
        if not exitstatus and (self.invalid or any(
                not complete(self.lane, phase) for phase in self.passed.values())):
            session.exitstatus = pytest.ExitCode.TESTS_FAILED


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    probes = [i.nodeid for i in items if i.nodeid.startswith("tests/integration/test_windows_ci_role.py::")]
    if len(probes) != 2 or set(probes) != PROBES:
        raise pytest.UsageError("Both independent Windows role probes are mandatory")
    common, ordinary = partition(items)
    lane = mode()
    config.pluginmanager.register(_Results(lane))
    if lane == "ordinary":
        return
    if any(i.get_closest_marker("data_safety") is not None for i in ordinary):
        raise pytest.UsageError("Cannot transfer a data-safety test out of the hosted run")
    reporter = config.pluginmanager.get_plugin("terminalreporter")
    if reporter is None:
        raise pytest.UsageError("Hosted test evidence requires a terminal log")
    reporter.write_line("Elevated Windows only. Required ordinary Windows cases follow (NOT RUN here).")
    for item in ordinary:
        reporter.write_line("ORDINARY_REQUIRED " + item.nodeid)
    config.hook.pytest_deselected(items=ordinary)
    items[:] = common
