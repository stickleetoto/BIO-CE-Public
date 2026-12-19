# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Where release qualification takes the published releases it upgrades from (owner 2026-12-19, v1.2.0rc1).

A public repository always uses its own releases, whatever PREVIOUS_RELEASE_REPOSITORY says. A private repository
uses its own releases unless the variable names the one approved public repository (checked by its repository id);
any other source is refused before anything is downloaded. The pinned SHA-256 check applies either way.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import previous_release_source as policy  # noqa: E402

HERE = "owner/this-repository"
APPROVED = "owner/approved-public"
OTHER = "someone/other-repository"


class Lookup:
    """A fake repository-id lookup that records what it was asked."""

    def __init__(self, ids: dict[str, int] | None = None, error: Exception | None = None):
        self.ids = ids if ids is not None else {APPROVED: policy.APPROVED_PUBLIC_REPOSITORY_ID, OTHER: 7}
        self.error = error
        self.asked: list[str] = []

    def __call__(self, name: str) -> int:
        self.asked.append(name)
        if self.error:
            raise self.error
        return self.ids[name]


class PreviousReleaseSourceTests(unittest.TestCase):
    def choose(self, private: str, requested: str | None, lookup: Lookup | None = None) -> str:
        return policy.choose_source(HERE, private, requested, lookup or Lookup())[0]

    def test_a_public_repository_always_uses_its_own_releases(self):
        for requested in (None, "", "  ", APPROVED, OTHER, "not a name", HERE):
            with self.subTest(requested=requested):
                lookup = Lookup()
                self.assertEqual(self.choose("false", requested, lookup), HERE)
                self.assertEqual(lookup.asked, [], "a public repository looks nothing up")

    def test_only_the_exact_private_flag_counts_as_private(self):
        # github.event.repository.private renders as "true"; anything else (missing, empty, odd) is treated as public.
        for flag in ("", "false", "True", "TRUE", "1", "yes", " true"):
            with self.subTest(flag=flag):
                self.assertEqual(self.choose(flag, APPROVED), HERE)

    def test_a_private_repository_without_the_variable_uses_its_own_releases(self):
        for requested in (None, "", "   "):
            with self.subTest(requested=requested):
                lookup = Lookup()
                self.assertEqual(self.choose("true", requested, lookup), HERE)
                self.assertEqual(lookup.asked, [])

    def test_a_private_repository_may_use_the_approved_public_repository(self):
        lookup = Lookup()
        self.assertEqual(self.choose("true", APPROVED, lookup), APPROVED)
        self.assertEqual(lookup.asked, [APPROVED])

    def test_any_other_repository_is_refused(self):
        with self.assertRaises(policy.SourceRefused):
            self.choose("true", OTHER)

    def test_a_name_that_is_not_owner_slash_name_is_refused_without_a_lookup(self):
        for requested in ("approved-public", "a/b/c", "owner/name; rm -rf", "../x", "owner/", "/name", "https://x/y",
                          "-owner/name", "owner/na me"):
            with self.subTest(requested=requested):
                lookup = Lookup()
                with self.assertRaises(policy.SourceRefused):
                    self.choose("true", requested, lookup)
                self.assertEqual(lookup.asked, [])

    def test_a_failed_lookup_is_refused(self):
        for error in (RuntimeError("gh failed"), ValueError("not a number"), KeyError("missing")):
            with self.subTest(error=type(error).__name__):
                with self.assertRaises(policy.SourceRefused):
                    self.choose("true", APPROVED, Lookup(error=error))

    def test_the_approved_repository_is_a_fixed_repository_id(self):
        self.assertIsInstance(policy.APPROVED_PUBLIC_REPOSITORY_ID, int)
        self.assertGreater(policy.APPROVED_PUBLIC_REPOSITORY_ID, 0)
        # The same name with another id (a renamed or recreated repository) is not the approved one.
        with self.assertRaises(policy.SourceRefused):
            self.choose("true", APPROVED, Lookup({APPROVED: policy.APPROVED_PUBLIC_REPOSITORY_ID + 1}))

    def test_the_command_line_prints_only_the_source_and_refuses_with_exit_code_2(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout

        def run(env: dict[str, str]) -> tuple[int, str]:
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                code = policy.main(["--repo", HERE], env, Lookup())
            return code, out.getvalue()

        self.assertEqual(run({"REPOSITORY_PRIVATE": "false", "PREVIOUS_RELEASE_REPOSITORY": OTHER}), (0, HERE + "\n"))
        self.assertEqual(run({"REPOSITORY_PRIVATE": "true", "PREVIOUS_RELEASE_REPOSITORY": APPROVED}),
                         (0, APPROVED + "\n"))
        self.assertEqual(run({"REPOSITORY_PRIVATE": "true"}), (0, HERE + "\n"))
        self.assertEqual(run({"REPOSITORY_PRIVATE": "true", "PREVIOUS_RELEASE_REPOSITORY": OTHER}), (2, ""))


if __name__ == "__main__":
    unittest.main()
