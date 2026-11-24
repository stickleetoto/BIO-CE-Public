# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Every push is refused when gitleaks or the boundary scan finds something, or cannot run (owner 2026-11-24)."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import prepush_check as hook  # noqa: E402

# A stand-in for gitleaks: "stdin" fails on the marker below, "git" fails when a commit in the range adds it.
FAKE_GITLEAKS = '''
import subprocess, sys
MARK = "FAKE" + "-SECRET-7731"
if sys.argv[1] == "stdin":
    sys.exit(1 if MARK in sys.stdin.read() else 0)
opts = [a for a in sys.argv if a.startswith("--log-opts=")][0][len("--log-opts="):].split()
log = subprocess.run(["git", "-C", sys.argv[-1], "log", "-p", *opts], capture_output=True, text=True).stdout
sys.exit(1 if MARK in log else 0)
'''
SECRET = "FAKE" + "-SECRET-7731"
CANARY = "bioce_boundary_canary_q7x2"
CANARY_FIXTURE = ROOT / "tests" / "fixtures" / "boundary_canary.txt"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def hash_list(*lines: str, count: int | None = None) -> str:
    header = f"# bio-ce private hashes v1 lines={len(lines) if count is None else count}"
    return "\n".join([header, *lines]) + "\n"


class Repo:
    """A clone with a bare 'origin' beside it, both in a scratch folder."""

    def __init__(self, base: Path):
        self.remote = base / "remote.git"
        self.path = base / "work"
        subprocess.run(["git", "init", "-q", "--bare", str(self.remote)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.path)], check=True)
        self.git("config", "user.name", "tester")
        self.git("config", "user.email", "1+tester@users.noreply.github.com")
        self.git("config", "core.hooksPath", str(base / "no-hooks"))
        self.git("remote", "add", "origin", str(self.remote))
        self.commit("start.txt", "hello\n", "start")
        self.git("push", "-q", "origin", "main")

    def git(self, *args: str) -> str:
        return subprocess.run(["git", "-C", str(self.path), *args], capture_output=True, text=True, check=True,
                              encoding="utf-8").stdout.strip()

    def commit(self, name: str, text: str, message: str, email: str | None = None) -> str:
        (self.path / name).write_text(text, encoding="utf-8")
        self.git("add", name)
        extra = ["-c", f"user.email={email}"] if email else []
        subprocess.run(["git", "-C", str(self.path), *extra, "commit", "-q", "-m", message], check=True,
                       capture_output=True)
        return self.git("rev-parse", "HEAD")

    def updates(self, ref: str = "refs/heads/main") -> list[tuple[str, str, str, str]]:
        head = self.git("rev-parse", ref)
        return [(ref, head, ref, hook.ZERO)]


class PrePushTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="bio-ce-prepush-"))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.repo = Repo(self.base)
        self.fake = self.base / "fake_gitleaks.py"
        self.fake.write_text(FAKE_GITLEAKS, encoding="utf-8")
        # Rule change 2026-11-24 (W1 positive control): the list has a header with its line count and one canary.
        self.hashes = self.base / "hashes.txt"
        self.hashes.write_text(hash_list(f"{sha(CANARY)} canary", sha("zorblax"), f"{sha('qwvz')} 4",
                                         f"{sha('흑룡')} 2", sha("someone.private@mail.test")), encoding="utf-8")

    def settings(self, **change) -> hook.Settings:
        values = dict(gitleaks=self.fake, private_hashes=self.hashes, canary_fixture=CANARY_FIXTURE,
                      gitleaks_sha256=hashlib.sha256(self.fake.read_bytes()).hexdigest(),
                      user_names=["tester9"], local_paths=[r"Q:\Projects-Of-Tester"])
        values.update(change)
        return hook.Settings(**values)

    def check(self, **change) -> list[str]:
        return [str(item) for item in hook.check(self.repo.path, "origin", self.repo.updates(),
                                                 self.settings(**change))]

    def test_a_clean_push_passes(self):
        self.repo.commit("a.txt", "plain words\n", "add plain words")
        self.assertEqual(self.check(), [])

    def test_a_private_word_is_refused_without_printing_it(self):
        self.repo.commit("a.txt", "the zorblax module\n", "add a module")
        found = self.check()
        self.assertTrue(any("private name: added lines" in item for item in found), found)
        self.assertNotIn("zorblax", " ".join(found))

    def test_a_name_joined_to_other_words_is_refused(self):
        for name, text in (("b.txt", "class MyQwvzApp:\n"), ("c.txt", "흑룡은 이름이다\n")):
            with self.subTest(name=name):
                self.repo.git("reset", "-q", "--hard", "origin/main")
                self.repo.commit(name, text, "add a file")
                self.assertTrue(any("private name" in item for item in self.check()))

    def test_a_private_word_in_the_message_or_a_private_address_is_refused(self):
        self.repo.commit("a.txt", "fine\n", "rename to Zorblax")
        self.assertTrue(any("private name: message" in item for item in self.check()))
        self.repo.git("reset", "-q", "--hard", "origin/main")
        self.repo.commit("a.txt", "write to someone.private@mail.test\n", "contact")
        self.assertTrue(any("private name: added lines" in item for item in self.check()))

    def test_the_user_name_and_a_local_path_are_refused(self):
        self.repo.commit("a.txt", "log in as Tester9 today\n", "notes")
        self.assertTrue(any(item.startswith("Windows user name") for item in self.check()))
        for text in ("see Q:\\Projects-Of-Tester\\x.txt\n", "see q:/projects-of-tester/x.txt\n"):
            with self.subTest(text=text):
                self.repo.git("reset", "-q", "--hard", "origin/main")
                self.repo.commit("a.txt", text, "notes")
                self.assertTrue(any(item.startswith("local path") for item in self.check()))

    def test_an_address_that_is_not_noreply_is_refused(self):
        self.repo.commit("a.txt", "fine\n", "fine", email="person@mail.test")
        self.assertTrue(any(item.startswith("e-mail not noreply") for item in self.check()))
        self.repo.git("reset", "-q", "--hard", "origin/main")
        self.repo.commit("a.txt", "fine\n", "fine", email="noreply@anthropic.com")
        self.assertEqual(self.check(), [])

    def test_a_gitleaks_finding_is_refused(self):
        self.repo.commit("a.txt", f"key = {SECRET}\n", "add config")
        found = self.check()
        self.assertTrue(any(item.startswith("gitleaks: commits") for item in found), found)
        self.assertTrue(any(item.startswith("gitleaks: diffs") for item in found), found)

    def test_a_secret_only_in_a_merge_is_refused(self):
        # gitleaks git skips merge commits; the text of a merge goes through gitleaks stdin as well.
        self.repo.git("checkout", "-q", "-b", "side")
        self.repo.commit("side.txt", "side\n", "side")
        self.repo.git("checkout", "-q", "main")
        self.repo.commit("main.txt", "main\n", "main")
        self.repo.git("merge", "-q", "--no-commit", "side")
        (self.repo.path / "merge.txt").write_text(f"{SECRET}\n", encoding="utf-8")
        self.repo.git("add", "merge.txt")
        self.repo.git("commit", "-q", "-m", "merge side")
        found = self.check()
        self.assertTrue(any(item.startswith("gitleaks: diffs") for item in found), found)

    def test_commits_the_remote_has_are_not_scanned_again(self):
        self.repo.commit("a.txt", "the zorblax module\n", "old")
        self.repo.git("push", "-q", "origin", "main")
        self.repo.commit("b.txt", "plain\n", "new")
        self.assertEqual(self.check(), [])

    def test_an_annotated_tag_message_is_scanned(self):
        self.repo.git("tag", "-a", "v9", "-m", "the zorblax release")
        tag = self.repo.git("rev-parse", "refs/tags/v9")
        found = hook.check(self.repo.path, "origin", [("refs/tags/v9", tag, "refs/tags/v9", hook.ZERO)],
                           self.settings())
        self.assertTrue(any("tag message" in str(item) for item in found), found)

    def test_nothing_runs_without_gitleaks_or_the_hash_file(self):
        self.repo.commit("a.txt", "plain\n", "plain")
        cases = {
            "gitleaks missing": dict(gitleaks=self.base / "missing.exe"),
            "gitleaks not configured": dict(gitleaks=None),
            "gitleaks not the pinned one": dict(gitleaks_sha256="0" * 64),
            "hash file missing": dict(private_hashes=self.base / "missing.txt"),
            "hash file not configured": dict(private_hashes=None),
        }
        for label, change in cases.items():
            with self.subTest(case=label):
                self.assertNotEqual(self.check(**change), [])
        empty = self.base / "empty.txt"
        empty.write_text("not a hash\n", encoding="utf-8")
        self.assertNotEqual(self.check(private_hashes=empty), [])

    def test_a_damaged_list_or_a_canary_not_found_refuses(self):
        # W1 positive control (owner 2026-11-24): the check proves on every run that it finds the canary.
        self.repo.commit("a.txt", "plain\n", "plain")
        lists = {
            "empty": "",
            "no header": f"{sha(CANARY)} canary\n{sha('zorblax')}\n",
            "fewer lines than the header": hash_list(f"{sha(CANARY)} canary", sha("zorblax"), count=3),
            "malformed line": hash_list(f"{sha(CANARY)} canary", "zorblax"),
            "no canary": hash_list(sha("zorblax")),
            "a canary that matches nothing": hash_list(f"{sha('other')} canary", sha("zorblax")),
        }
        for label, text in lists.items():
            with self.subTest(case=label):
                path = self.base / "bad.txt"
                path.write_text(text, encoding="utf-8")
                found = self.check(private_hashes=path)
                self.assertTrue(any(item.startswith("private names") for item in found), found)
        no_fixture = self.check(canary_fixture=self.base / "missing.txt")
        self.assertTrue(any(item.startswith("private names") for item in no_fixture), no_fixture)
        without = self.base / "plain.txt"
        without.write_text("nothing to find\n", encoding="utf-8")
        self.assertNotEqual(self.check(canary_fixture=without), [])

    def test_the_canary_itself_is_not_a_finding(self):
        self.repo.commit("canary.txt", CANARY_FIXTURE.read_text(encoding="utf-8"), "add the positive control")
        self.assertEqual(self.check(), [])

    def test_the_hook_refuses_a_real_push_and_has_no_way_around(self):
        # Through git itself, with the repository's hook: the stand-in gitleaks is not the pinned executable, so
        # the push is refused whatever is in the environment or on the command line.
        # Installed as scripts/install_prepush.ps1 does: both files in one folder outside the checkout.
        hooks = self.base / "hooks"
        hooks.mkdir()
        hook_text = (ROOT / ".githooks" / "pre-push").read_text(encoding="utf-8")
        self.assertNotIn("\r", hook_text)
        (hooks / "pre-push").write_text(hook_text, encoding="utf-8", newline="\n")
        shutil.copy(ROOT / "scripts" / "prepush_check.py", hooks / "prepush_check.py")
        shutil.copy(CANARY_FIXTURE, hooks / "boundary_canary.txt")
        self.repo.git("config", "core.hooksPath", hooks.as_posix())
        self.repo.git("config", "bioce.gitleaks", str(self.fake))
        self.repo.git("config", "bioce.privateHashes", str(self.hashes))
        self.repo.commit("a.txt", "plain\n", "plain")
        before = subprocess.run(["git", "-C", str(self.repo.remote), "rev-parse", "main"], capture_output=True,
                                text=True).stdout
        env = dict(os.environ, BIO_CE_SKIP_PREPUSH="1", SKIP="prepush", PREPUSH_SKIP="1")
        pushed = subprocess.run(["git", "-C", str(self.repo.path), "push", "origin", "main"], capture_output=True,
                                text=True, env=env)
        self.assertNotEqual(pushed.returncode, 0)
        self.assertIn("pre-push: refused", pushed.stderr)
        self.assertIn("not the pinned gitleaks", pushed.stderr)
        after = subprocess.run(["git", "-C", str(self.repo.remote), "rev-parse", "main"], capture_output=True,
                               text=True).stdout
        self.assertEqual(before, after)

    def test_the_script_reads_no_option(self):
        source = (ROOT / "scripts" / "prepush_check.py").read_text(encoding="utf-8")
        for word in ("argparse", "getopt", "SKIP", "--force", "--allow"):
            self.assertNotIn(word, source)

    @unittest.skipUnless(os.environ.get("BIO_CE_GITLEAKS") and shutil.which("pwsh"),
                         "the real gitleaks or PowerShell 7 is not here")
    def test_install_puts_the_hook_outside_every_checkout(self):
        for folder in ("scripts", ".githooks"):
            shutil.copytree(ROOT / folder, self.repo.path / folder,
                            ignore=shutil.ignore_patterns("__pycache__"))
        (self.repo.path / "tests" / "fixtures").mkdir(parents=True)
        shutil.copy(CANARY_FIXTURE, self.repo.path / "tests" / "fixtures" / "boundary_canary.txt")
        install =self.repo.path / "scripts" / "install_prepush.ps1"
        real = os.environ["BIO_CE_GITLEAKS"]

        def run(target: Path, gitleaks: str) -> subprocess.CompletedProcess:
            return subprocess.run(["pwsh", "-NoProfile", "-File", str(install), "-Target", str(target),
                                   "-Gitleaks", gitleaks, "-PrivateHashes", str(self.hashes)],
                                  capture_output=True, text=True)

        self.assertNotEqual(run(self.repo.path / "inside", real).returncode, 0)
        self.assertNotEqual(run(self.base / "installed", str(self.fake)).returncode, 0)
        self.assertEqual(self.repo.git("config", "--get", "core.hooksPath"), str(self.base / "no-hooks"))
        done = run(self.base / "installed", real)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.repo.git("config", "--get", "core.hooksPath"), (self.base / "installed").as_posix())
        self.assertNotIn(b"\r", (self.base / "installed" / "pre-push").read_bytes())
        self.assertTrue((self.base / "installed" / "prepush_check.py").is_file())
        self.assertEqual((self.base / "installed" / "boundary_canary.txt").read_bytes(), CANARY_FIXTURE.read_bytes())

    @unittest.skipUnless(os.environ.get("BIO_CE_GITLEAKS"), "the real gitleaks is not configured here")
    def test_with_the_real_gitleaks(self):
        real = Path(os.environ["BIO_CE_GITLEAKS"])
        self.repo.commit("a.txt", "plain words\n", "plain")
        self.assertEqual(self.check(gitleaks=real, gitleaks_sha256=hook.GITLEAKS_SHA256), [])
        key = "AKIA" + "QYLPMN5HHHFPZAM2"
        self.repo.commit("b.txt", f'aws_access_key_id = "{key}"\n', "config")
        found = self.check(gitleaks=real, gitleaks_sha256=hook.GITLEAKS_SHA256)
        self.assertTrue(any(item.startswith("gitleaks") for item in found), found)


if __name__ == "__main__":
    unittest.main()
