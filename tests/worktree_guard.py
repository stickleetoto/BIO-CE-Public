# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The tests test this checkout's code: a structure, not a rule (owner, 2026-11-19).

Found 2026-11-19: tests in a git worktree that used the main checkout's virtual environment started MCP stdio
servers with the main checkout's bio_ce. The MCP SDK starts a server with a minimal environment (no PYTHONPATH),
so the interpreter's own editable install decided, and it pointed at the main checkout. The tests passed while
testing other code.

At the start of a run (the controller, not each xdist worker) :func:`problem` checks where ``bio_ce`` comes from:

1. in this test process, and
2. in a child started the way the MCP SDK starts a server (``sys.executable``, the SDK's default environment, a
   working folder outside the checkout).

Both must be this checkout's ``src`` folder. If not, the run stops at once (``pytest.exit``) and says how to give
the worktree its own environment (``scripts/new-worktree-venv.ps1``). Worktree tests always start as
``<worktree>\\.venv\\Scripts\\python.exe -m pytest`` (owner, 2026-11-19), never through a launcher such as
pytest.exe: a launcher names the interpreter it was made for.
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile

CHECKOUT = Path(__file__).resolve().parent.parent
PROBE = "import bio_ce, sys; sys.stdout.write(bio_ce.__file__)"


def _inside(path: str | Path, folder: Path) -> bool:
    try:
        Path(path).resolve().relative_to(folder.resolve())
    except ValueError:
        return False
    return True


def server_environment() -> dict[str, str]:
    """The environment the MCP SDK gives a stdio server it starts (its own defaults, so a change there is seen)."""
    try:
        from mcp.client.stdio import get_default_environment
    except ImportError:  # the SDK is not installed: the narrowest environment a launcher could pass
        return {key: os.environ[key] for key in ("SYSTEMROOT", "PATH") if key in os.environ}
    return get_default_environment()


def child_module_file(executable: str | None = None, env: dict[str, str] | None = None) -> str:
    """Where a child interpreter, started as the MCP SDK starts a server, imports bio_ce from."""
    with tempfile.TemporaryDirectory(prefix="bt-guard-") as outside:
        done = subprocess.run([executable or sys.executable, "-c", PROBE], cwd=outside, capture_output=True,
                              text=True, timeout=60, env=server_environment() if env is None else env)
    if done.returncode:
        return f"(no bio_ce: {done.stderr.strip().splitlines()[-1] if done.stderr.strip() else done.returncode})"
    return done.stdout.strip()


def problem(checkout: Path = CHECKOUT, *, here: str | None = None, child: str | None = None) -> str | None:
    """None when both this process and a server child import bio_ce from ``checkout``'s src; else why not."""
    src = checkout / "src" / "bio_ce"
    if here is None:
        import bio_ce

        here = bio_ce.__file__
    if child is None:
        child = child_module_file()
    wrong = [(name, found) for name, found in (("this test process", here), ("an MCP server it starts", child))
             if not _inside(found, src)]
    if not wrong:
        return None
    lines = [f"The tests would not test this checkout ({checkout}):"]
    lines += [f"  {name} imports bio_ce from {found}" for name, found in wrong]
    lines.append("Give this worktree its own environment and run the tests with it:")
    lines.append(f"  powershell -File scripts\\new-worktree-venv.ps1 -Worktree {checkout}")
    lines.append(f"  {checkout}\\.venv\\Scripts\\python.exe -m pytest ...")
    return "\n".join(lines)


__all__ = ["CHECKOUT", "child_module_file", "problem", "server_environment"]
