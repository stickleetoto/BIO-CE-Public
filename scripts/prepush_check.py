# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Refuse a push unless gitleaks and the boundary scan find nothing (owner decision 2026-11-24).

Git runs this from .githooks/pre-push for every push, whatever the remote: the arguments are the remote's name and
URL, and each line on standard input is "<local ref> <local sha> <remote ref> <remote sha>". What is scanned is
every commit the push would add that no remote-tracking branch of that remote already has, plus the message of an
annotated tag:

1. gitleaks, over those commits (``gitleaks git``) and over the same diffs and messages fed through standard input
   (``gitleaks stdin``), because ``gitleaks git`` skips merge commits;
2. the boundary scan, over the added lines and the full messages, author and committer of each commit:
   * private names, by SHA-256 only, from a file outside the repository (git config ``bioce.privateHashes`` or the
     environment variable BIO_CE_PRIVATE_HASHES_FILE). The file starts with ``# bio-ce private hashes v1
     lines=N``; a line ``<sha256>`` matches a whole word or e-mail address, lower-cased; a line ``<sha256> <n>``
     matches any n characters inside a word, lower-cased (for a name that is written joined to other words);
     exactly one line ``<sha256> canary`` is the positive control: before anything else the scan must find that
     made-up public identifier in boundary_canary.txt (beside this script, else tests/fixtures/ of the checkout).
     A damaged list or a canary not found refuses the push. The names themselves are never in this repository;
   * this machine's Windows user name and profile path, and the folder above this checkout, read at run time;
   * an author or committer e-mail that is not a GitHub or Anthropic noreply address.

There is no option, argument or variable that skips a check. When gitleaks or the hash file cannot be found or
checked, the push is refused too. (Git's own ``--no-verify`` does not run any hook; that is a git feature, not part
of this script, and the project rule is never to use it.)

Exit 0 lets the push go; exit 1 refuses it and prints what was found (pattern and commit, not the matched text).
"""
from __future__ import annotations

import getpass
import hashlib
import os
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
import re
import subprocess
import sys

# gitleaks 8.30.1, gitleaks_8.30.1_windows_x64.zip, gitleaks.exe (checked against the official checksums on
# 2026-11-15). A different executable is refused.
GITLEAKS_SHA256 = "17157e2ee8b76fc8b1d8bee607a250e34b8a8023c8bc81822d4b5ee4d78fcb7c"
ZERO = "0" * 40
NOREPLY = re.compile(r"^(\d+\+)?[A-Za-z0-9-]+@users\.noreply\.github\.com$|^noreply@anthropic\.com$", re.I)
WORD = re.compile(r"[^\W_]+(?:_[^\W_]+)*", re.UNICODE)
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# Shared account names (hosted CI runners, examples) are not a personal identity.
SHARED_NAMES = {"runneradmin", "user", "admin", "administrator", "runner"}


HASH_LIST_HEADER = re.compile(r"# bio-ce private hashes v1 lines=(\d+)")
HASH_LINE = re.compile(r"([0-9a-f]{64})(?: (canary|[1-9][0-9]?))?")
CANARY_NAME = "boundary_canary.txt"


@dataclass
class Settings:
    gitleaks: Path | None
    private_hashes: Path | None
    canary_fixture: Path | None = None
    gitleaks_sha256: str = GITLEAKS_SHA256
    user_names: list[str] = field(default_factory=list)
    local_paths: list[str] = field(default_factory=list)


@dataclass
class Finding:
    check: str
    where: str

    def __str__(self) -> str:
        return f"{self.check}: {self.where}"


def git(repo: Path, *args: str, text: bool = True) -> str:
    result = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True)
    return result.stdout.decode("utf-8", errors="replace") if text else result.stdout


def git_config(repo: Path, key: str) -> str:
    result = subprocess.run(["git", "-C", str(repo), "config", "--get", key], capture_output=True, text=True)
    return result.stdout.strip()


def default_settings(repo: Path) -> Settings:
    """Where gitleaks and the hash file are on this machine, and this machine's identity."""
    gitleaks = git_config(repo, "bioce.gitleaks") or os.environ.get("BIO_CE_GITLEAKS", "")
    hashes = git_config(repo, "bioce.privateHashes") or os.environ.get("BIO_CE_PRIVATE_HASHES_FILE", "")
    names = {getpass.getuser(), os.environ.get("USERNAME", "")}
    profile = os.environ.get("USERPROFILE", "") or str(Path.home())
    if profile:
        names.add(PureWindowsPath(profile).name)
    paths = [profile] if profile else []
    root = Path(git(repo, "rev-parse", "--show-toplevel").strip()).resolve()
    # The first folder under the drive, e.g. X:\Work for X:\Work\repos\this; under the profile, the profile does it.
    inside_profile = bool(profile) and str(root).lower().startswith(str(Path(profile).resolve()).lower())
    if len(root.parts) >= 3 and not inside_profile and root.parts[1].lower() not in {"users", "home"}:
        paths.append(str(Path(*root.parts[:2])))
    beside = Path(__file__).resolve().parent / CANARY_NAME
    canary = beside if beside.is_file() else root / "tests" / "fixtures" / CANARY_NAME
    return Settings(gitleaks=Path(gitleaks) if gitleaks else None, private_hashes=Path(hashes) if hashes else None,
                    canary_fixture=canary, user_names=sorted(n for n in names if n), local_paths=paths)


class HashListError(ValueError):
    pass


def load_hashes(path: Path) -> tuple[set[str], dict[int, set[str]], str]:
    """(whole-word hashes, n-character hashes by n, the canary hash), or HashListError."""
    lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not lines:
        raise HashListError("the hash file is empty")
    header = HASH_LIST_HEADER.fullmatch(lines[0])
    if not header:
        raise HashListError("the first line is not '# bio-ce private hashes v1 lines=N'")
    if len(lines) - 1 != int(header.group(1)):
        raise HashListError(f"the header says {header.group(1)} lines, the file has {len(lines) - 1}")
    whole: set[str] = set()
    parts: dict[int, set[str]] = {}
    canaries = []
    for number, line in enumerate(lines[1:], start=2):
        match = HASH_LINE.fullmatch(line)
        if not match:
            raise HashListError(f"line {number} is not '<sha256>', '<sha256> <n>' or '<sha256> canary'")
        if match.group(2) == "canary":
            canaries.append(match.group(1))
        elif match.group(2):
            parts.setdefault(int(match.group(2)), set()).add(match.group(1))
        else:
            whole.add(match.group(1))
    if len(canaries) != 1:
        raise HashListError(f"the file has {len(canaries)} canary lines, not 1")
    return whole, parts, canaries[0]


def ready_hashes(settings: Settings) -> tuple[set[str], dict[int, set[str]], str | None]:
    """The lists to scan with, after the positive control; (empty, empty, why) when they may not be trusted."""
    if settings.private_hashes is None or not settings.private_hashes.is_file():
        return set(), {}, "hash file not found (git config bioce.privateHashes)"
    try:
        whole, parts, canary = load_hashes(settings.private_hashes)
    except (HashListError, UnicodeDecodeError) as error:
        return set(), {}, str(error)
    fixture = settings.canary_fixture
    if fixture is None or not fixture.is_file():
        return set(), {}, f"no {CANARY_NAME} for the positive control"
    if not private_hits(fixture.read_text(encoding="utf-8"), {canary}, {}):
        return set(), {}, "the positive control failed: the canary was not found"
    return whole, parts, None


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def private_hits(text: str, whole: set[str], parts: dict[int, set[str]]) -> bool:
    lowered = text.lower()
    for mail in set(EMAIL.findall(lowered)):
        if digest(mail) in whole:
            return True
    for word in set(WORD.findall(lowered)):
        if digest(word) in whole:
            return True
        for size, wanted in parts.items():
            for start in range(0, len(word) - size + 1):
                if digest(word[start:start + size]) in wanted:
                    return True
    return False


def identity_patterns(settings: Settings) -> dict[str, re.Pattern]:
    patterns = {}
    for number, name in enumerate(settings.user_names):
        if len(name) >= 3 and name.lower() not in SHARED_NAMES:
            patterns[f"Windows user name {number + 1}"] = re.compile(
                r"(?<![A-Za-z0-9])" + re.escape(name) + r"(?![A-Za-z0-9])", re.I)
    for number, path in enumerate(settings.local_paths):
        pieces = [re.escape(piece) for piece in re.split(r"[\\/]+", path.rstrip("\\/")) if piece]
        if len(pieces) >= 2 and PureWindowsPath(path).name.lower() not in SHARED_NAMES:
            patterns[f"local path {number + 1}"] = re.compile(r"[\\/]+".join(pieces) + r"(?![A-Za-z0-9])", re.I)
    return patterns


def commits_to_push(repo: Path, remote: str, updates: list[tuple[str, str, str, str]]) -> tuple[list[str], list[str]]:
    """The commits no remote-tracking branch of the remote has yet, and the annotated tags pushed."""
    commits: list[str] = []
    tags: list[str] = []
    for _local_ref, local_sha, _remote_ref, _remote_sha in updates:
        if local_sha == ZERO:  # a deletion adds nothing
            continue
        if git(repo, "cat-file", "-t", local_sha).strip() == "tag":
            tags.append(local_sha)
        listed = git(repo, "rev-list", local_sha, "--not", f"--remotes={remote}").split()
        commits.extend(sha for sha in listed if sha not in commits)
    return commits, tags


def commit_text(repo: Path, sha: str) -> tuple[str, str, list[str]]:
    """(added lines, message with author and committer, the two e-mails)"""
    meta = git(repo, "show", "-s", "--format=%an <%ae>%n%cn <%ce>%n%B", sha)
    emails = git(repo, "show", "-s", "--format=%ae%n%ce", sha).split()
    diff = git(repo, "show", "--format=", "--unified=0", "--no-color", "--no-ext-diff", "--diff-merges=first-parent",
               sha)
    added = "\n".join(line[1:] for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++"))
    return added, meta, emails


def run_gitleaks(settings: Settings, repo: Path, remote: str, heads: list[str], text: str) -> list[Finding]:
    exe = settings.gitleaks
    if exe is None or not exe.is_file():
        return [Finding("gitleaks", "not found (git config bioce.gitleaks); nothing may be pushed without it")]
    actual = hashlib.sha256(exe.read_bytes()).hexdigest()
    if actual != settings.gitleaks_sha256:
        return [Finding("gitleaks", f"{exe.name} is not the pinned gitleaks (SHA-256 {actual[:12]}…)")]
    command = [sys.executable, str(exe)] if exe.suffix.lower() == ".py" else [str(exe)]
    found = []
    for head in heads:
        result = subprocess.run([*command, "git", "--no-banner", "--redact", "--exit-code", "1",
                                 f"--log-opts={head} --not --remotes={remote}", str(repo)],
                                capture_output=True, text=True, errors="replace")
        if result.returncode != 0:
            found.append(Finding("gitleaks", f"commits up to {head[:12]} (exit {result.returncode})"))
    result = subprocess.run([*command, "stdin", "--no-banner", "--redact", "--exit-code", "1"], input=text,
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        found.append(Finding("gitleaks", f"diffs and messages, merges included (exit {result.returncode})"))
    return found


def check(repo: Path, remote: str, updates: list[tuple[str, str, str, str]], settings: Settings) -> list[Finding]:
    found: list[Finding] = []
    whole, parts, problem = ready_hashes(settings)
    if problem:
        found.append(Finding("private names", problem))
    commits, tags = commits_to_push(repo, remote, updates)
    patterns = identity_patterns(settings)
    everything = []
    for sha in commits:
        added, meta, emails = commit_text(repo, sha)
        everything.extend([meta, added])
        for label, text in (("added lines", added), ("message", meta)):
            if private_hits(text, whole, parts):
                found.append(Finding("private name", f"{label} of {sha[:12]}"))
            for name, pattern in patterns.items():
                if pattern.search(text):
                    found.append(Finding(name, f"{label} of {sha[:12]}"))
        for email in emails:
            if not NOREPLY.match(email):
                found.append(Finding("e-mail not noreply", f"author or committer of {sha[:12]}"))
    for sha in tags:
        message = git(repo, "cat-file", "tag", sha)
        everything.append(message)
        if private_hits(message, whole, parts) or any(p.search(message) for p in patterns.values()):
            found.append(Finding("boundary", f"tag message {sha[:12]}"))
    heads = [local for _l, local, _r, _s in updates if local != ZERO]
    if commits or tags:
        found.extend(run_gitleaks(settings, repo, remote, heads, "\n".join(everything)))
    elif settings.gitleaks is None or not settings.gitleaks.is_file():
        found.extend(run_gitleaks(settings, repo, remote, [], ""))
    return found


def parse_updates(text: str) -> list[tuple[str, str, str, str]]:
    updates = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) == 4:
            updates.append((fields[0], fields[1], fields[2], fields[3]))
    return updates


def main(argv: list[str]) -> int:
    remote = argv[1] if len(argv) > 1 else "origin"
    repo = Path.cwd()
    updates = parse_updates(sys.stdin.read())
    try:
        found = check(repo, remote, updates, default_settings(repo))
    except (OSError, subprocess.CalledProcessError) as error:
        found = [Finding("pre-push check", f"could not run: {error}")]
    if found:
        print("pre-push: refused. Nothing was pushed.", file=sys.stderr)
        for item in found:
            print(f"  - {item}", file=sys.stderr)
        return 1
    print(f"pre-push: gitleaks and the boundary scan found nothing ({len(updates)} ref(s)).", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
