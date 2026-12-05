# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Upgrade, rollback and first use of v1.1 without installing anything (manual run only; not a pytest file, no CI).

The installer end-to-end run (release_e2e.py) installs on the current Windows account; this one never does. Every user
folder points into one sandbox folder under %LOCALAPPDATA%\\Temp\\bt, and each stage is its own process:

1. ``old-setup`` with 1.0.0's own code (the v1.0.0 tag's src and tests): a data folder with memories, Claude Code and
   Codex connected by 1.0.0's ``connect()`` (registration, hooks, guidance, tool approvals; the CLIs' ``mcp add/get``
   are the test stand-in that edits the sandbox files, as in tests/integration/test_host_setup.py).
2. ``new-check`` with this checkout's code and the BUILT v1.1 MCP program: the connections are still connected, their
   cards offer the update (guidance or tool approvals out of date), the nine tools 1.0.0 approved all work through the
   built program before the update, and after "Update guidance" the two new tools are approved.
3. ``old-rollback`` with 1.0.0's code again: what v1.1 wrote opens, reads, searches and takes a new memory and a
   change; what 1.0.0 says about the connections and the v1.1 guidance file.
4. ``new-clean`` in a second sandbox: a connection without hooks (the Claude app) on a new data folder, through the
   built program: start, list, search, read, create, update, and an unknown argument refused.

usage: python upgrade_e2e.py run --sandbox <folder under %LOCALAPPDATA%\\Temp\\bt> --mcp-exe <built BIO-CE-MCP.exe>
       --out <report.json> [--tag v1.0.0]
Synthetic data only. Not covered here (needs a real install): the installer itself, upgrading the installed files,
the Start menu shortcut, starting the app from Explorer.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile

HERE = Path(__file__).resolve()
REPO = HERE.parents[2]
MARKERS = ("CLAUDECODE", "GROK_HOOK_EVENT", "DEVIN_PROJECT_DIR")
OLD_TOOLS = ("bio_memory_search", "bio_memory_read", "bio_memory_history", "bio_memory_create", "bio_memory_update",
             "bio_memory_retract", "bio_space_list", "bio_space_create", "bio_memory_move")
NEW_TOOLS = ("bio_memory_start", "bio_memory_list")
CREATE = {"category": "preference", "confidence": "high", "evidence": "user_stated", "reason": "the user said so"}


def sandbox_env(root: Path) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if key not in MARKERS and key != "PYTHONPATH"}
    for name, sub in (("LOCALAPPDATA", "local"), ("APPDATA", "roaming"), ("USERPROFILE", "home"), ("HOME", "home"),
                      ("CODEX_HOME", "codex"), ("CLAUDE_CONFIG_DIR", "claude"), ("TEMP", "temp"), ("TMP", "temp")):
        (root / sub).mkdir(parents=True, exist_ok=True)
        env[name] = str(root / sub)
    (root / "roaming" / "Claude").mkdir(parents=True, exist_ok=True)
    return env


def database_of(env: dict[str, str] | os._Environ) -> Path:
    return Path(env["LOCALAPPDATA"]) / "BIO-CE" / "data" / "memories.sqlite3"


# ---------------------------------------------------------------------------------------------------- the stages
def _manager(server_executable: str | None = None):
    from tests.integration.test_host_setup import FakeHosts  # the CLI stand-in of whichever version is on the path

    database = database_of(os.environ)
    # An upgrade keeps the installed program's path: the v1.1 stage names 1.0.0's as its own (``server_executable``).
    extra = {"server_executable": Path(server_executable)} if server_executable else {}
    return FakeHosts(database, Path(os.environ["LOCALAPPDATA"]) / "BIO-CE", env=dict(os.environ), **extra)


def _status(manager, host: str) -> dict:
    status = manager.status(host)
    return {key: getattr(status, key, None) for key in ("installed", "connected", "mode", "hooks_installed", "skill",
                                                       "approvals_outdated", "legacy", "stale")}


def stage_old_setup() -> dict:
    import bio_ce
    from bio_ce.authorship import user_author, with_author
    from bio_ce.core.models import MemoryScope, SourceProvenance
    from bio_ce.storage.sqlite_store import SQLiteMemoryStore

    database = database_of(os.environ)
    store = SQLiteMemoryStore(database)
    source = with_author(SourceProvenance("user-entered", "bio-ce-desktop"), user_author())
    general = MemoryScope("bio-ce-personal", "default")
    made = [store.add(general, title=title, content=content, source=source).memory_id for title, content in (
        ("Tea", "The user drinks green tea in the morning."), ("Editor", "The user prefers a dark editor theme."),
        ("Backups", "The user backs up the laptop every Sunday."))]
    store.close()
    manager = _manager()
    try:
        from bio_ce import host_setup  # the app's "Connect": registration, hooks, guidance and tool approvals

        connected = {host: bool(host_setup.connect_all(manager, host, approved=True).ok)
                     for host in ("claude", "codex")}
        status = {host: _status(manager, host) for host in ("claude", "codex")}
    finally:
        manager.close()
    return {"version": bio_ce.__version__, "module": bio_ce.__file__, "memories": made, "connect": connected,
            "status": status}


def _registration(host: str) -> tuple[str, str]:
    """The connection id and token 1.0.0 registered for ``host``."""
    if host == "claude":
        entry = json.loads((Path(os.environ["CLAUDE_CONFIG_DIR"]) / ".claude.json").read_text(encoding="utf-8"))
        entry = entry["mcpServers"]["bio-ce"]
        args, token = list(entry["args"]), entry["env"]["BIO_CE_CONNECTION_TOKEN"]
    else:
        import tomllib

        entry = tomllib.loads((Path(os.environ["CODEX_HOME"]) / "config.toml").read_text(encoding="utf-8"))
        entry = entry["mcp_servers"]["bio-ce"]
        args, token = list(entry["args"]), entry["env"]["BIO_CE_CONNECTION_TOKEN"]
    return args[args.index("--connection") + 1], token


async def _session_calls(exe: str, connection_id: str, token: str, steps) -> list[dict]:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    parameters = StdioServerParameters(command=exe, args=["mcp-stdio", "--db", str(database_of(os.environ)),
                                                          "--connection", connection_id],
                                       env={**os.environ, "BIO_CE_CONNECTION_TOKEN": token})
    async with stdio_client(parameters) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            listed = await session.list_tools()
            out = [{"step": "initialize", "version": init.server_info.version,
                    "tools": sorted(tool.name for tool in listed.tools)}]

            async def call(name: str, arguments: dict) -> dict:
                result = await session.call_tool(name, arguments)
                text = " ".join(getattr(item, "text", "") for item in result.content)
                try:
                    body = json.loads(text)
                except ValueError:
                    body = {"text": text[:300]}
                out.append({"step": name, "error": bool(result.is_error), "body": body})
                return body

            await steps(call)
    return out


def stage_new_check(exe: str, old_python: str) -> dict:
    import asyncio

    import bio_ce
    from bio_ce import host_hooks

    manager = _manager(old_python)
    report: dict = {"version": bio_ce.__version__}
    try:
        report["status_before"] = {host: _status(manager, host) for host in ("claude", "codex")}
        connection_id, token = _registration("claude")

        async def nine(call):
            found = await call("bio_memory_search", {"query": "tea"})
            memory_id = found["results"][0]["memory_id"]
            read = await call("bio_memory_read", {"memory_id": memory_id})
            await call("bio_memory_history", {"memory_id": memory_id})
            made = await call("bio_memory_create", {"title": "Chess", "space": "General",
                                                    "content": "The user plays chess on Sundays.", **CREATE})
            await call("bio_memory_update", {"memory_id": memory_id, "expected_revision_id": read["revision_id"],
                                             "title": "Tea",
                                             "content": "The user drinks green tea, and oolong at night.",
                                             "change_type": "refinement", "confidence": "high",
                                             "evidence": "user_stated"})
            await call("bio_space_list", {})
            await call("bio_space_create", {"name": "Garden", "description": "The user's garden plans."})
            await call("bio_memory_move", {"memory_ids": [made["memory_id"]], "to_space": "Garden"})
            gone = await call("bio_memory_create", {"title": "Old phone", "space": "General",
                                                    "content": "The user keeps an old phone as a backup.", **CREATE})
            await call("bio_memory_retract", {"memory_id": gone["memory_id"], "expected_revision_id":
                                              gone["revision_id"], "reason": "the user wants it gone"})
        report["before_update_calls"] = asyncio.run(_session_calls(exe, connection_id, token, nine))
        report["approved_before"] = {host: sorted(host_hooks._approved_tools(
            host, host_hooks.tool_approval_path(host, manager.env))) for host in ("claude", "codex")}
        report["update"] = {host: [getattr(item, "state", None) for item in manager.install_memory_skill(
            host, approved=True) if item is not None] for host in ("claude", "codex")}
        report["status_after"] = {host: _status(manager, host) for host in ("claude", "codex")}
        report["approved_after"] = {host: sorted(host_hooks._approved_tools(
            host, host_hooks.tool_approval_path(host, manager.env))) for host in ("claude", "codex")}

        async def new_tools(call):
            await call("bio_memory_start", {})
            await call("bio_memory_list", {})
        report["after_update_calls"] = asyncio.run(_session_calls(exe, connection_id, token, new_tools))
    finally:
        manager.close()
    return report


def stage_old_rollback() -> dict:
    import asyncio

    import bio_ce
    from bio_ce.mcp_server import create_mcp_server

    manager = _manager()
    try:
        status = {host: _status(manager, host) for host in ("claude", "codex")}
    finally:
        manager.close()
    connection_id, token = _registration("claude")
    server, close = create_mcp_server(database_of(os.environ), connection_id=connection_id, token=token)
    out = []

    async def call(name, arguments):
        result = await server.call_tool(name, arguments)
        content = getattr(result, "content", None) or (result[0] if isinstance(result, tuple) else result)
        body = json.loads(" ".join(getattr(item, "text", "") for item in content))
        out.append({"step": name, "body": body})
        return body

    async def steps():
        found = await call("bio_memory_search", {"query": "tea"})
        memory_id = found["results"][0]["memory_id"]
        read = await call("bio_memory_read", {"memory_id": memory_id})
        await call("bio_memory_search", {"query": "chess", "space": "Garden"})
        await call("bio_memory_create", {"title": "Written by 1.0.0 after the rollback", "space": "General",
                                         "content": "The user walks the dog at seven.", **CREATE})
        await call("bio_memory_update", {"memory_id": memory_id, "expected_revision_id": read["revision_id"],
                                         "title": "Tea",
                                         "content": "The user drinks green tea; oolong only on Fridays.",
                                         "change_type": "refinement", "confidence": "high", "evidence": "user_stated"})
    try:
        asyncio.run(steps())
    finally:
        close()
    return {"version": bio_ce.__version__, "status": status, "calls": out}


def stage_new_clean(exe: str) -> dict:
    import asyncio

    from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
    from bio_ce.storage.sqlite_store import SQLiteMemoryStore

    database = database_of(os.environ)
    SQLiteMemoryStore(database).close()
    with ControlStore(control_database_for(database)) as control:
        grant, token = control.create_grant("claude_desktop")
        control.set_mode(grant.connection_id, MODE_AUTO_MEMORY)

    async def scenario(call):
        await call("bio_memory_start", {})
        await call("bio_memory_list", {})
        await call("bio_memory_search", {"query": "coffee"})
        made = await call("bio_memory_create", {"title": "Coffee", "space": "General",
                                                "content": "The user drinks coffee with oat milk.", **CREATE})
        found = await call("bio_memory_search", {"query": "coffee"})
        read = await call("bio_memory_read", {"memory_id": found["results"][0]["memory_id"]})
        await call("bio_memory_update", {"memory_id": made["memory_id"], "expected_revision_id": read["revision_id"],
                                         "title": "Coffee",
                                         "content": "The user drinks coffee with oat milk, no sugar.",
                                         "change_type": "refinement", "confidence": "high", "evidence": "user_stated"})
        await call("bio_memory_list", {"days": 1})
        await call("bio_memory_search", {"query": "coffee", "spcae": "General"})
    return {"calls": asyncio.run(_session_calls(exe, grant.connection_id, token, scenario))}


# ---------------------------------------------------------------------------------------------------- the checks
def _calls(calls: list[dict]) -> dict[str, list[dict]]:
    by: dict[str, list[dict]] = {}
    for item in calls:
        by.setdefault(item["step"], []).append(item)
    return by


def checks(report: dict) -> list[tuple[str, bool, str]]:
    found: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: object = "") -> None:
        found.append((name, bool(ok), str(detail)[:300]))
    old = report["old_setup"]
    check("1.0.0 code ran the setup", old["version"] == "1.0.0", old["version"])
    new = report["new_check"]
    for host in ("claude", "codex"):
        before = new["status_before"][host]
        check(f"{host}: still connected after the upgrade", before["connected"] is True, before)
        check(f"{host}: the card offers the update", before["skill"] == "outdated" or before["approvals_outdated"],
              before)
        check(f"{host}: 1.0.0 approved the nine tools", set(OLD_TOOLS) <= set(new["approved_before"][host]),
              new["approved_before"][host])
        after = new["status_after"][host]
        check(f"{host}: after the update, nothing is out of date",
              after["skill"] == "current" and not after["approvals_outdated"], after)
        check(f"{host}: after the update, the new tools are approved",
              set(NEW_TOOLS) <= set(new["approved_after"][host]), new["approved_after"][host])
    calls = _calls(new["before_update_calls"])
    init = calls["initialize"][0]
    check("the built program is v1.1 and lists the new tools", set(NEW_TOOLS) <= set(init["tools"]), init)
    for tool in OLD_TOOLS:
        items = calls.get(tool, [])
        bad = [item for item in items if item["error"] or item["body"].get("status") == "refused"]
        check(f"before the update: {tool} works through the built program", items and not bad, bad or items[:1])
    after_calls = _calls(new["after_update_calls"])
    for tool in NEW_TOOLS:
        items = after_calls.get(tool, [])
        check(f"after the update: {tool} works", items and not any(item["error"] for item in items), items[:1])
    rollback = report["old_rollback"]
    by = _calls(rollback["calls"])
    check("rollback: 1.0.0 code", rollback["version"] == "1.0.0", rollback["version"])
    check("rollback: 1.0.0 reads what v1.1 changed", "oolong at night" in json.dumps(by["bio_memory_read"][0]["body"]),
          by["bio_memory_read"][0]["body"].get("content"))
    check("rollback: 1.0.0 finds the memory v1.1 moved", by["bio_memory_search"][1]["body"].get("results"),
          by["bio_memory_search"][1]["body"])
    check("rollback: 1.0.0 creates", by["bio_memory_create"][0]["body"].get("status") == "created",
          by["bio_memory_create"][0]["body"])
    check("rollback: 1.0.0 changes a memory v1.1 changed",
          by["bio_memory_update"][0]["body"].get("status") == "updated",
          by["bio_memory_update"][0]["body"])
    for host in ("claude", "codex"):
        check(f"rollback: {host} still connected in 1.0.0", rollback["status"][host]["connected"] is True,
              rollback["status"][host])
    clean = _calls(report["new_clean"]["calls"])
    for tool in ("bio_memory_start", "bio_memory_list", "bio_memory_create", "bio_memory_read", "bio_memory_update"):
        items = clean.get(tool, [])
        check(f"clean, no hooks: {tool}", items and not any(item["error"] for item in items), items[:1])
    check("clean, no hooks: the start tool gives today and a guide",
          "today" in clean["bio_memory_start"][0]["body"] and clean["bio_memory_start"][0]["body"].get("guide"),
          list(clean["bio_memory_start"][0]["body"]))
    check("clean, no hooks: the update was saved", clean["bio_memory_update"][0]["body"].get("status") == "updated",
          clean["bio_memory_update"][0]["body"])
    check("clean, no hooks: an unknown argument is refused", clean["bio_memory_search"][-1]["error"],
          clean["bio_memory_search"][-1])
    return found


# ---------------------------------------------------------------------------------------------------- the runner
STAGED = "BIO_CE_E2E_"  # the stage's own user folders travel under these names (see main)


def run_stage(stage: str, env: dict[str, str], paths: list[Path], extra: list[str], out: Path,
              python: Path | None = None) -> dict:
    # The user folders keep their real values here, so the stage's test sandbox guards the real ones; the stage then
    # points them at this run's folders.
    stage_env = {key: value for key, value in os.environ.items() if key not in MARKERS}
    stage_env.update({STAGED + key: env[key] for key in ("LOCALAPPDATA", "APPDATA", "USERPROFILE", "HOME", "TEMP",
                                                          "TMP", "CODEX_HOME", "CLAUDE_CONFIG_DIR")})
    stage_env["PYTHONPATH"] = os.pathsep.join(str(path) for path in paths)
    done = subprocess.run([str(python or sys.executable), str(HERE), "stage", stage, "--json", str(out), *extra],
                          env=stage_env,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900,
                          cwd=env["TEMP"])
    (out.with_suffix(".log")).write_text(done.stdout + "\n--- stderr ---\n" + done.stderr, encoding="utf-8")
    if done.returncode or not out.exists():
        raise RuntimeError(f"stage {stage} failed ({done.returncode}): {done.stderr[-4000:]}")
    return json.loads(out.read_text(encoding="utf-8"))


def run(sandbox: Path, exe: Path, report_path: Path, tag: str) -> int:
    base = (Path(os.environ["LOCALAPPDATA"]) / "Temp" / "bt").resolve()
    sandbox = sandbox.resolve()
    if not sandbox.is_relative_to(base) or sandbox == base:
        raise SystemExit(f"STOP: the sandbox must be a new folder under {base}")
    if sandbox.exists() and any(sandbox.iterdir()):
        raise SystemExit("STOP: the sandbox folder is not empty")
    old_root = sandbox / "v100"
    old_root.mkdir(parents=True)
    archive = sandbox / "v100.tar"
    subprocess.run(["git", "-C", str(REPO), "archive", "--format=tar", "-o", str(archive), tag, "src", "tests"],
                   check=True, timeout=120)
    with tarfile.open(archive) as bundle:
        bundle.extractall(old_root, filter="data")
    # 1.0.0's own interpreter: an MCP server a stage starts gets the SDK's minimal environment (no PYTHONPATH), so
    # only the interpreter's own link decides which bio_ce it runs (tests/worktree_guard.py). This venv links 1.0.0.
    made = subprocess.run(["pwsh", "-NoProfile", "-File", str(REPO / "scripts" / "new-worktree-venv.ps1"),
                           "-Worktree", str(old_root), "-From", str(REPO)], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=1200)
    old_python = old_root / ".venv" / "Scripts" / "python.exe"
    if made.returncode or not old_python.exists():
        raise SystemExit(f"STOP: no venv for {tag}: {made.stdout[-1500:]} {made.stderr[-1500:]}")
    old_paths, new_paths = [old_root / "src", old_root], [REPO / "src", REPO]
    upgrade_env, clean_env = sandbox_env(sandbox / "upgrade"), sandbox_env(sandbox / "clean")
    report: dict = {"tag": tag, "mcp_exe": str(exe), "old_python": str(old_python)}
    try:
        report["old_setup"] = run_stage("old-setup", upgrade_env, old_paths, [], sandbox / "1-old-setup.json",
                                        python=old_python)
        report["new_check"] = run_stage("new-check", upgrade_env, new_paths,
                                        ["--mcp-exe", str(exe), "--old-python", str(old_python)],
                                        sandbox / "2-new-check.json")
        report["old_rollback"] = run_stage("old-rollback", upgrade_env, old_paths, [], sandbox / "3-old-rollback.json",
                                           python=old_python)
        report["new_clean"] = run_stage("new-clean", clean_env, new_paths, ["--mcp-exe", str(exe)],
                                        sandbox / "4-new-clean.json")
        results = checks(report)
    except Exception as exc:  # noqa: BLE001 - the report says where it stopped; the sandbox stays for evidence
        report["stopped"] = str(exc)
        results = [("all stages ran", False, str(exc)[:300])]
    report["checks"] = [{"check": name, "ok": ok, "detail": detail} for name, ok, detail in results]
    report_path.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    failed = [name for name, ok, _detail in results if not ok]
    for name, ok, detail in results:
        print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  -- {detail}"))
    print(f"{len(results) - len(failed)} passed, {len(failed)} failed")
    return 1 if failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("mode", choices=("run", "stage"))
    parser.add_argument("stage", nargs="?", choices=("old-setup", "new-check", "old-rollback", "new-clean"))
    parser.add_argument("--sandbox", type=Path)
    parser.add_argument("--mcp-exe", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--tag", default="v1.0.0")
    parser.add_argument("--old-python", type=Path)
    options = parser.parse_args()
    if options.mode == "run":
        return run(options.sandbox, options.mcp_exe, options.out, options.tag)
    sys.path[:0] = [path for path in os.environ.get("PYTHONPATH", "").split(os.pathsep) if path]
    from tests import sandbox as test_sandbox

    # The test sandbox's guard stops the stage before it touches a real user location. install() also points the
    # user folders at a new folder of its own; they go back to this run's sandbox folders (all under Temp\bt).
    staged = {key: os.environ[STAGED + key] for key in test_sandbox.REDIRECTED if STAGED + key in os.environ}
    test_sandbox.install()  # it takes the user folders as they are now (the real ones) as the places to guard
    os.environ.update(staged)
    import tempfile

    tempfile.tempdir = None
    result = {"old-setup": stage_old_setup, "old-rollback": stage_old_rollback,
              "new-check": lambda: stage_new_check(str(options.mcp_exe), str(options.old_python)),
              "new-clean": lambda: stage_new_clean(str(options.mcp_exe))}[options.stage]()
    options.json.write_text(json.dumps(result, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
