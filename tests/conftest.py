# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Shared pytest settings.

- First of all, the test sandbox (tests/sandbox.py): the user's folders point into a temporary folder and a guard
  stops the run before a test touches a real user location, also when pytest is run directly (owner, 2026-11-17).
- The tests test this checkout's code: a run stops at once if bio_ce, in the tests or in an MCP server they start,
  comes from another checkout (tests/worktree_guard.py, owner 2026-11-19).
- Every test runs under a time limit (tests/time_limit.py).
- A Tcl background error (a failed after/idle script or event binding) fails the test whose window it came from,
  instead of going to Tcl's stderr (tests/tcl_errors.py, D-114 2026-11-25).
- The app's text language is English unless a test chooses Korean itself (the developer PC runs Korean Windows;
  the CI runner English), so text checks don't depend on the PC (v0.4.4).
"""

from tests import sandbox

sandbox.install()  # before anything else, and before any BIO CE module is imported

import os  # noqa: E402

import pytest  # noqa: E402

os.environ.setdefault("BIO_CE_UI_LANGUAGE", "en")

pytest_plugins = ("tests.time_limit", "tests.bundles", "tests.offscreen", "tests.tcl_errors")


@pytest.fixture(scope="session", autouse=True)
def _sandbox_is_in_place():
    sandbox.verify()  # stops the run if BIO CE's data folder would resolve to a real one
    yield


def pytest_sessionstart(session) -> None:
    """The tests test this checkout's code, also in the MCP servers they start (tests/worktree_guard.py)."""
    if os.environ.get("PYTEST_XDIST_WORKER"):
        return  # the controller checked once for every worker (same interpreter, same environment)
    from tests import worktree_guard

    why = worktree_guard.problem()
    if why:
        pytest.exit(why, returncode=4)


def pytest_unconfigure(config) -> None:
    sandbox.remove()
