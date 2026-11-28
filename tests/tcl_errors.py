# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Tcl's background errors in the tests (D-114, 2026-11-25). A pytest plugin, tests only.

Every Tk interpreter a test makes gets a background-error handler (``tests.tk_support.catch_background_errors``): an
error in an ``after`` or idle script or in an event binding is collected instead of being written to Tcl's stderr
channel. Under pytest that channel is a stale Windows handle once pytest has swapped file descriptor 2, and its
number can be given to a file the test opens next: D-114 was such a message written into a test database.

After each test's own teardown the callbacks still pending are run (``tests.tk_support.run_pending_events``), so a
callback that a closed window left behind reports now, in the test that left it. A test with a background error then
fails in its teardown, with the errors and the test whose window they came from. An error that arrives later (a
timer of an earlier test's window) fails the test it arrives in and names the test that made the window.

The app code is not changed.
"""

from __future__ import annotations

import tkinter as tk

import pytest

from tests.tk_support import catch_background_errors, run_pending_events

_original: dict[str, object] = {}
_errors: list[tuple[str, str]] = []  # (the test that made the interpreter, Tcl's message)
_state = {"test": "(before the first test)", "made": False}


class _Sink:
    """Where one interpreter's background errors go, with the test that made it."""

    def __init__(self, made_by: str) -> None:
        self.made_by = made_by

    def append(self, message: str) -> None:
        _errors.append((self.made_by, message))


def install() -> None:
    if _original:
        return
    _original["tk_init"] = tk.Tk.__init__

    def tk_init(self, *args, **kwargs):
        _original["tk_init"](self, *args, **kwargs)
        _state["made"] = True
        catch_background_errors(self, _Sink(_state["test"]))

    tk.Tk.__init__ = tk_init


def uninstall() -> None:
    if not _original:
        return
    tk.Tk.__init__ = _original.pop("tk_init")


def _take() -> list[tuple[str, str]]:
    if _state["made"]:
        run_pending_events()
    found = list(_errors)
    _errors.clear()
    return found


def _describe(found: list[tuple[str, str]], test: str) -> str:
    lines = [f"  {message}" + ("" if made_by == test else f"   (window made by {made_by})")
             for made_by, message in found]
    return ("Tcl reported background errors (an after/idle script or an event binding failed; without this check "
            "they go to Tcl's stderr, see D-114):\n" + "\n".join(lines))


def pytest_configure(config) -> None:
    install()


def pytest_unconfigure(config) -> None:
    uninstall()


def pytest_runtest_logstart(nodeid, location) -> None:
    _state["test"] = nodeid


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item, nextitem):
    try:
        result = yield
    except BaseException as exc:
        found = _take()
        if found:
            exc.add_note(_describe(found, item.nodeid))
        raise
    found = _take()
    if found:
        raise AssertionError(_describe(found, item.nodeid))
    return result
