# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The workflows on the public repository (owner 2026-11-24, W2 and W3).

Nothing starts from someone else's pull request; evidence is kept 7 days and the development installer 3 days;
artifact names say which build they hold; nothing is left from the retired private CI mirror.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


def triggers(text: str) -> list[str]:
    """The event names directly under `on:` (two-space indent)."""
    block = re.search(r"^on:\n((?:  .*\n|\n)+)", text, re.M)
    return re.findall(r"^  ([a-z_]+):", block.group(1), re.M) if block else []


def uploads(text: str) -> list[dict[str, str]]:
    found = []
    for step in re.split(r"\n      - ", text):
        if "actions/upload-artifact@" in step:
            name = re.search(r"\n\s+name: (.+)", step).group(1).strip()
            days = re.search(r"\n\s+retention-days: (\d+)", step)
            paths = re.search(r"\n\s+path: (\|\n(?:\s{12}.+\n?)+|.+)", step).group(1)
            found.append({"name": name, "days": days.group(1) if days else "", "path": paths})
    return found


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.ci = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
        self.rq = (WORKFLOWS / "release-qualification.yml").read_text(encoding="utf-8")

    def test_no_pull_request_starts_a_run(self):
        for name, text in (("ci", self.ci), ("release-qualification", self.rq)):
            with self.subTest(workflow=name):
                events = triggers(text)
                self.assertTrue(events, "no `on:` block found")
                for event in ("pull_request", "pull_request_target", "workflow_run", "issue_comment",
                              "pull_request_review", "pull_request_review_comment"):
                    self.assertNotIn(event, events)
        self.assertEqual(triggers(self.rq), ["workflow_dispatch"])

    def test_push_runs_only_for_the_project_branches_and_version_tags(self):
        self.assertEqual(triggers(self.ci), ["push", "workflow_dispatch"])
        push = re.search(r"^  push:\n((?:    .*\n)+)", self.ci, re.M).group(1)
        self.assertRegex(push, r"branches: \[main, 'dev/\*\*', 'release/\*\*'\]")
        self.assertRegex(push, r"tags: \['v\*'\]")

    def test_artifacts_are_kept_briefly_and_named_for_their_build(self):
        ci = uploads(self.ci)
        self.assertEqual([(a["name"], a["days"]) for a in ci],
                         [("windows-pytest-logs-${{ github.sha }}-${{ github.run_id }}", "7")])
        rq = {a["name"]: a for a in uploads(self.rq)}
        evidence = rq.pop("bio-ce-release-qualification-${{ env.BIO_VERSION }}-${{ github.run_id }}")
        self.assertEqual(evidence["days"], "7")
        self.assertNotIn("dist/", evidence["path"])
        installer = rq.pop("bio-ce-installer-${{ env.BIO_VERSION }}-${{ github.run_id }}")
        self.assertEqual(installer["days"], "3")
        self.assertIn("dist/", installer["path"])
        self.assertEqual(rq, {}, "no other artifact")

    def test_windows_job_limits_and_failure_propagation(self):
        for text, limit, command in (
            (self.ci, "60", "exit $testExitCode"),
            (self.rq, "90", "exit $code"),
        ):
            self.assertEqual(re.findall(r"^    timeout-minutes: (\d+)$", text, re.M), [limit])
            self.assertIn(command, text)
            self.assertIn("contents: read", text)
            self.assertNotIn("continue-on-error:", text)

    def test_hosted_ipc_checks_are_explicit_and_keep_the_whole_suite(self):
        for text in (self.ci, self.rq):
            self.assertEqual(text.count("-m pytest -p tests.windows_ci -q -rs --junitxml"), 1)
            self.assertIn("ordinary Windows evidence required separately", text)
            self.assertNotIn("BIO_IPC_RECEIPT", text)
            self.assertNotIn("--deselect", text)
            self.assertNotIn("--ignore", text)
            self.assertNotIn("--continue-on-collection-errors", text)

    def test_a_candidate_upgrades_from_and_rolls_back_to_the_v110_and_v100_release_installers(self):
        # Owner 2026-12-06: real install checks run here (a clean runner), from the published v1.0.0 installer,
        # pinned to the SHA-256 the v1.0.0 release qualification built (run 47490295081). Owner 2026-12-08, after the
        # v1.1.0 release: also from v1.1.0 (run 47759444230), each release its own upgrade/rollback run. Owner
        # 2026-12-17, v1.1.1 release (run 49973529965): also from v1.1.1 in v1.2.
        self.assertEqual(re.findall(r'^        default: "([^"]+)"$', self.rq, re.M),
                         ["v1.2.0,v1.1.2,v1.1.1,v1.1.0,v1.0.0"])
        self.assertEqual(re.findall(r"^\s*'v1\.2\.0' = '([a-f0-9]{64})'$", self.upgrade_step(), re.M),
                         ["24eb98f89baa88260734cb885ae4a968349ced800da45e5d67425a6dbb143d16"])
        self.assertIn("'v1.0.0' = '4c5d207418ca8f036b551e56ffc4b03160cd0ced2888ecbf47c0f93f45117635'", self.rq)
        self.assertIn("'v1.1.0' = 'e6827658d873fd6645d40a623faab5d108c575b8bc556628a1f481974eaca378'", self.rq)
        self.assertIn("'v1.1.1' = '63dbe35efa868267603404b295587809746c40acc38768ebc6d8da787bbaaef4'", self.rq)
        self.assertIn("'v1.1.2' = '252b94af0bc781ac0baefe5d6e47259c3d71979852227a8fa374b30508cf885b'", self.rq)
        self.assertIn("foreach ($release in $releases)", self.rq)
        self.assertIn("release_e2e.py $out $setup", self.rq)  # install, upgrade, roll back
        self.assertIn('$out = "qualification\\release-e2e-$release"', self.rq)

    def test_nothing_is_left_from_the_private_mirror(self):
        self.assertNotIn("stickleetoto/", self.rq)
        self.assertNotIn("mirror", self.rq.lower())
        self.assertNotIn("mirror", self.ci.lower())
        self.assertIn("--repo $env:REPOSITORY", self.rq)
        self.assertIn("REPOSITORY: ${{ github.repository }}", self.rq)

    def upgrade_step(self) -> str:
        return next(step for step in re.split(r"\n      - ", self.rq) if step.startswith("name: Installer upgrade"))

    def test_previous_releases_come_only_from_the_source_policy(self):
        # Owner 2026-12-19 (v1.2.0rc1): the source of previous releases is chosen by
        # scripts/previous_release_source.py (a public repository: always its own; a private one: its own or the one
        # approved public repository). The variable reaches the script as data, never spliced into the script.
        step = self.upgrade_step()
        self.assertIn("PREVIOUS_RELEASE_REPOSITORY: ${{ vars.PREVIOUS_RELEASE_REPOSITORY }}", step)
        self.assertIn("REPOSITORY_PRIVATE: ${{ github.event.repository.private }}", step)
        self.assertEqual(self.rq.count("${{ vars."), 1, "the variable is read in one place only")
        run = step.split("\n        run: |\n", 1)[1]
        self.assertNotIn("${{", run, "no expression is spliced into the script")
        choose = run.index(r"scripts\previous_release_source.py --repo $env:REPOSITORY")
        download = run.index("gh release download $release --repo $source ")
        self.assertLess(choose, download)
        self.assertEqual(run.count("gh release download"), 1, "one download, from the chosen source only")
        self.assertIn("if ($LASTEXITCODE) { exit $LASTEXITCODE }", run[choose:download])

    def test_the_pinned_sha256_check_still_applies_to_every_previous_release(self):
        run = self.upgrade_step().split("\n        run: |\n", 1)[1]
        pinned_check = run.index("if (-not $pinned.ContainsKey($release)) { throw")
        download = run.index("gh release download")
        hash_check = run.index("if ($actual -ne $sums[0] -or $actual -ne $pinned[$release]) {")
        e2e = run.index("release_e2e.py $out $setup")
        self.assertLess(pinned_check, download)
        self.assertLess(download, hash_check)
        self.assertLess(hash_check, e2e)


if __name__ == "__main__":
    unittest.main()
