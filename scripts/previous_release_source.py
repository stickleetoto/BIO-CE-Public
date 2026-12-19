# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Where release qualification downloads the published releases it upgrades from (owner 2026-12-19, v1.2.0rc1).

    python scripts/previous_release_source.py --repo OWNER/NAME
        env REPOSITORY_PRIVATE           "true" only when this repository is private (github.event.repository.private)
        env PREVIOUS_RELEASE_REPOSITORY  the repository variable of the same name, or empty

Prints one line, the repository to download from, and exits 0; or refuses with exit code 2 and prints nothing.

* A public repository always uses its own releases, whatever the variable says (it is not even looked up).
* A private repository uses its own releases, unless the variable names the one approved public repository. That
  repository is fixed by its id, so a renamed or recreated repository with the same name is not it. Any other value
  is refused before anything is downloaded.
* The workflow checks every downloaded installer against its pinned SHA-256 whichever source was chosen.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping

# The public BIO CE repository (GitHub repository id, owner 2026-12-19).
APPROVED_PUBLIC_REPOSITORY_ID = 1433995372
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")


class SourceRefused(ValueError):
    pass


def choose_source(repository: str, private: str | None, requested: str | None,
                  repository_id_of: Callable[[str], int]) -> tuple[str, str]:
    """(the repository to download from, why), or SourceRefused."""
    requested = (requested or "").strip()
    if private != "true":
        return repository, "public repository: its own releases" + (
            " (PREVIOUS_RELEASE_REPOSITORY is ignored here)" if requested else "")
    if not requested:
        return repository, "private repository without PREVIOUS_RELEASE_REPOSITORY: its own releases"
    if not NAME.fullmatch(requested) or requested.split("/")[1] in (".", ".."):
        raise SourceRefused("PREVIOUS_RELEASE_REPOSITORY is not an OWNER/NAME")
    try:
        found = repository_id_of(requested)
    except Exception as error:  # any failure to look it up is a refusal, never a guess
        raise SourceRefused(f"could not look up {requested}: {type(error).__name__}") from None
    if found != APPROVED_PUBLIC_REPOSITORY_ID:
        raise SourceRefused(f"{requested} is not the approved public repository")
    return requested, "private repository: the approved public repository's releases"


def github_repository_id(name: str) -> int:
    done = subprocess.run(["gh", "api", f"repos/{name}", "--jq", ".id"], capture_output=True, text=True,
                          timeout=60, check=True)
    return int(done.stdout.strip())


def main(argv: list[str] | None = None, env: Mapping[str, str] | None = None,
         repository_id_of: Callable[[str], int] = github_repository_id) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True, help="this repository (github.repository)")
    args = parser.parse_args(argv)
    env = os.environ if env is None else env
    try:
        source, why = choose_source(args.repo, env.get("REPOSITORY_PRIVATE"), env.get("PREVIOUS_RELEASE_REPOSITORY"),
                                    repository_id_of)
    except SourceRefused as error:
        print(f"previous releases: refused: {error}", file=sys.stderr)
        return 2
    print(f"previous releases from {source} ({why})", file=sys.stderr)
    print(source)
    return 0


if __name__ == "__main__":
    sys.exit(main())
