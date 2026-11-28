# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Shared Tk test helpers."""

from __future__ import annotations

import time
import tkinter as tk

# Messages Tcl raises when it cannot read its own script library while a new
# interpreter starts. On the qualification machine these appeared intermittently
# for files that exist (for example ``auto.tcl``, ``init.tcl``, ``tk.tcl``), on two
# different CPython installations, inside ``_tkinter.create`` before any BIO CE
# code runs. They are environmental file-access failures, not application errors.
_TCL_LIBRARY_LOAD_ERRORS = (
    "couldn't read file",
    "Can't find a usable",
    "tcl_findLibrary",
    "invalid command name",
)


_HANDLER = "::bio_ce_test_background_error"
_last_app: list = []  # the last interpreter given a handler: any one runs the thread's events


def catch_background_errors(root: tk.Tk, errors) -> None:
    """Collect the errors Tcl reports in the background (an ``after`` or idle script, an event binding) in ``errors``
    (a list, or anything with ``append``).

    By default Tcl writes them to its own stderr channel. Under pytest that is a stale Windows handle once pytest has
    swapped file descriptor 2, and the handle number can belong to a file the test opened next: D-114 (2026-11-25)
    was such a message written into a test database. The handler is a plain Tcl command of the interpreter, not a
    widget's, so it outlives the window and still reports a callback that the closed window left behind."""
    root.tk.createcommand(_HANDLER, lambda message, _options=None: errors.append(str(message)))
    root.tk.call("interp", "bgerror", "", _HANDLER)
    _last_app[:] = [root.tk]


def run_pending_events(limit: int = 1000) -> None:
    """Run the idle and due callbacks of every Tk interpreter of this thread, also of windows already destroyed.

    Tcl's event queue belongs to the thread, so the last interpreter given a handler runs them all, even after its
    window was destroyed (``dooneevent`` needs no window). No new interpreter is made: making one reads Tcl's script
    library, which fails now and then on this PC ("couldn't read file init.tcl", see ``new_tk_root``)."""
    if not _last_app:
        return
    import _tkinter

    for _ in range(limit):
        if not _last_app[0].dooneevent(_tkinter.ALL_EVENTS | _tkinter.DONT_WAIT):
            return


def new_tk_root(attempts: int = 5) -> tk.Tk:
    """Create a Tk root, retrying only Tcl script-library load failures."""
    for attempt in range(1, attempts + 1):
        try:
            return tk.Tk()
        except tk.TclError as exc:
            if attempt == attempts or not any(marker in str(exc) for marker in _TCL_LIBRARY_LOAD_ERRORS):
                raise
            time.sleep(0.2 * attempt)
    raise AssertionError("unreachable")


__all__ = ["catch_background_errors", "new_tk_root", "run_pending_events"]
