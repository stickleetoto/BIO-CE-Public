# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""tests/worktree_guard.py: a run that would test another checkout's code stops (owner, 2026-11-19)."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import unittest

from tests import worktree_guard
from tests.worktree_guard import CHECKOUT


def main_checkout() -> Path:
    common = subprocess.run(["git", "-C", str(CHECKOUT), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                            capture_output=True, text=True, timeout=30)
    return Path(common.stdout.strip()).parent if common.returncode == 0 else CHECKOUT


class WorktreeGuardTests(unittest.TestCase):
    def test_this_run_tests_this_checkout_also_in_a_server_it_starts(self):
        self.assertIsNone(worktree_guard.problem())
        self.assertTrue(worktree_guard.child_module_file().startswith(str(CHECKOUT / "src" / "bio_ce")))

    def test_code_from_another_checkout_is_named(self):
        other = str(CHECKOUT.parent / "another-checkout" / "src" / "bio_ce" / "__init__.py")
        here = str(CHECKOUT / "src" / "bio_ce" / "__init__.py")
        why = worktree_guard.problem(here=here, child=other)
        self.assertIsNotNone(why)
        self.assertIn("an MCP server it starts imports bio_ce from", why)
        self.assertNotIn("this test process imports", why)  # only what is wrong
        self.assertIn("new-worktree-venv.ps1", why)
        self.assertIsNone(worktree_guard.problem(here=here, child=here))  # positive control

    def test_a_name_that_only_starts_the_same_is_another_folder(self):
        here = str(CHECKOUT / "src" / "bio_ce" / "__init__.py")
        lookalike = str(CHECKOUT.parent / (CHECKOUT.name + "-old") / "src" / "bio_ce" / "__init__.py")
        self.assertIsNotNone(worktree_guard.problem(here=here, child=lookalike))

    def test_the_server_environment_drops_pythonpath(self):
        # Why the guard starts a child: PYTHONPATH (what a sandboxed runner may set) does not reach the server.
        self.assertNotIn("PYTHONPATH", worktree_guard.server_environment())

    def test_the_main_checkouts_interpreter_from_a_worktree_is_caught(self):
        """The 2026-11-19 case itself: a worktree run with the main checkout's interpreter."""
        main = main_checkout()
        python = main / ".venv" / "Scripts" / "python.exe"
        if main.resolve() == CHECKOUT.resolve() or not python.exists():
            self.skipTest("only in a worktree beside a main checkout with its own .venv")
        found = worktree_guard.child_module_file(str(python))
        self.assertIsNotNone(worktree_guard.problem(here=str(CHECKOUT / "src" / "bio_ce" / "x.py"), child=found))
        self.assertNotEqual(Path(sys.executable).resolve(), python.resolve(), "this run uses its own interpreter")


if __name__ == "__main__":
    unittest.main()
