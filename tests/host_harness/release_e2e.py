# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Installer end-to-end run for a release candidate on the current Windows account (synthetic data only).

Steps: install the previous release -> create data with it (memories, revisions, a retraction, a waiting review
item, a grant, settings, a user backup) -> upgrade to the candidate -> prove every byte of user data
survived -> launch checks -> installed MCP server and hook (Korean text; since v0.5 a guess is refused with
needs_user_confirmation, twice, and nothing is stored) ->
rollback: data the previous release may not understand (a project space, an inbox item as v0.4 wrote it; since v0.4.3
also a Personal memory, an import batch, and a sorting suggestion; since v0.4.4 also the new settings rows; since v0.5
the migration "To memories" with its export file), reinstall the previous release over it, prove it still serves
General without Personal and changes nothing, upgrade again and find the items ->
Claude Code and Codex registration plus hook install/remove through the real CLIs in isolated profiles
-> revoke -> backup/restore and recovery from the pre-upgrade backup -> uninstall keeping data ->
reinstall into a folder with Korean letters, spaces, and '#' -> uninstall -> full cleanup.

"Other AI tool" connections (owner 2026-12-08): one made before the upgrade keeps its token through the upgrade, the
rollbacks and the re-upgrades (only an uninstall blocks it, U1); then, with the candidate installed again, another one
works with the installed server, a silent uninstall (with its log) blocks its token and names it in the log, and after
a reinstall a token reissued on the same connection works while the old one is refused (U3).

No keyboard or mouse input is sent: GUI windows are captured (PrintWindow) and closed with WM_CLOSE.
Every installer run is silent. It refuses to start if BIO CE is installed or a BIO CE data folder exists
for this user, never touches the user's real Codex/Claude settings, and removes only what it created.
It must run outside any MSIX app container.

Usage: python release_e2e.py OUT_DIR PREVIOUS_SETUP CANDIDATE_SETUP CANDIDATE_MANIFEST
       python release_e2e.py OUT_DIR --clean-install-only CANDIDATE_SETUP CANDIDATE_MANIFEST
         (first install of the candidate on a machine without BIO CE: install, first-run notice, first
          launch, installed MCP server and hook, uninstall, cleanup)
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
import traceback

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "src"))
import install_e2e as base  # noqa: E402  (shared install/uninstall/capture helpers)
from install_e2e import APP_DIR, DATA_ROOT, DATABASE, MARKER, Run, sha256, uninstall_entry  # noqa: E402

SPECIAL_DIR = base.LOCAL / "Programs" / "BIO CE 테스트 #1 (재설치)"
CONTROL = DATA_ROOT / "data" / "control.sqlite3"
PROMPT = "배포 일정이 언제였지?"


def dump(path: Path, tables: tuple[str, ...]) -> list:
    """Every row of ``tables``; compares content without depending on SQLite file-header bytes."""
    connection = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        return [(table, connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()) for table in tables]
    finally:
        connection.close()


def snapshot(backup: Path) -> dict:
    return {
        "memories": dump(DATABASE, ("memories", "revisions")),
        "control": dump(CONTROL, ("connections", "review_queue", "audit_log")),
        "settings": (DATA_ROOT / "settings.json").read_bytes(),
        "backup_sha256": sha256(backup),
    }


def installed(directory: Path = APP_DIR) -> tuple[Path, Path]:
    return directory / "BIO-CE.exe", directory / "MCP" / "BIO-CE-MCP.exe"


V042_TABLES = ("spaces", "space_folders", "connection_spaces", "connection_settings", "inbox_usage",
               "curation_items", "app_settings", "import_batches", "curation_proposals")


def everything() -> dict:
    """Every memory row and every control row, including the tables v0.4.1 does not know."""
    connection = sqlite3.connect(f"file:{CONTROL.as_posix()}?mode=ro", uri=True)
    try:
        present = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    finally:
        connection.close()
    tables = ("connections", "review_queue") + tuple(name for name in V042_TABLES if name in present)
    return {"memories": dump(DATABASE, ("memories", "revisions")), "control": dump(CONTROL, tables)}


async def mcp_search(mcp_exe: Path, connection_id: str, token: str, arguments: dict) -> dict:
    from mcp import Client, StdioServerParameters, stdio_client
    from bio_ce.mcp_server import TOKEN_ENVIRONMENT_VARIABLE

    parameters = StdioServerParameters(command=str(mcp_exe), args=["mcp-stdio", "--db", str(DATABASE),
                                                                   "--connection", connection_id],
                                       env={**os.environ, TOKEN_ENVIRONMENT_VARIABLE: token})
    async with Client(stdio_client(parameters)) as client:
        found = await client.call_tool("bio_memory_search", arguments)
    if found.is_error:
        return {"error": str(found.content)[:300], "titles": []}
    return {"titles": [hit["title"] for hit in found.structured_content["results"]],
            "stages": [hit.get("stage") for hit in found.structured_content["results"]]}


def run_hook(mcp_exe: Path, connection_id: str, token: str, prompt: str = PROMPT) -> dict:
    completed = subprocess.run([str(mcp_exe), "hook", "user-prompt", "--host", "claude", "--db", str(DATABASE),
                                "--connection", connection_id, f"--token={token}"],
                               input=json.dumps({"prompt": prompt}, ensure_ascii=False).encode("utf-8"),
                               capture_output=True, timeout=60)
    text = completed.stdout.decode("utf-8")
    context = json.loads(text)["hookSpecificOutput"]["additionalContext"] if text.strip() else ""
    return {"exit": completed.returncode, "context": context}


async def mcp_calls(mcp_exe: Path, connection_id: str, token: str) -> dict:
    from mcp import Client, StdioServerParameters, stdio_client
    from bio_ce.mcp_server import TOKEN_ENVIRONMENT_VARIABLE

    parameters = StdioServerParameters(command=str(mcp_exe), args=["mcp-stdio", "--db", str(DATABASE),
                                                                   "--connection", connection_id],
                                       env={**os.environ, TOKEN_ENVIRONMENT_VARIABLE: token})
    async with Client(stdio_client(parameters)) as client:
        found = await client.call_tool("bio_memory_search", {"query": "배포 금요일"})
        created = await client.call_tool("bio_memory_create", {
            "title": "답변 언어", "content": "사용자는 답변을 한국어로 받는 것을 선호한다.", "category": "preference",
            "confidence": "high", "evidence": "user_stated", "space": "General"})
        # Rule change, v0.5 V4b (BIO_CE_V05_MODEL.md §1.1): a guess is refused with "ask the user", every time, and
        # nothing waits anywhere (it used to wait for review once).
        proposal = {"title": "Standing desk", "content": "The user might prefer a standing desk.",
                    "category": "preference", "confidence": "medium", "evidence": "inferred", "space": "General"}
        first = await client.call_tool("bio_memory_create", proposal)
        second = await client.call_tool("bio_memory_create", proposal)
        guess = await client.call_tool("bio_memory_search", {"query": "standing desk"})
    refusals = [(result.structured_content or {}) for result in (first, second)]
    return {"search_top": found.structured_content["results"][0]["title"] if found.structured_content["results"]
            else None, "create": created.structured_content.get("status"),
            "proposal": [(r.get("status"), r.get("code")) for r in refusals],
            "guess_stored": any(hit["title"] == "Standing desk" for hit in guess.structured_content["results"])}


def calls_ok(calls: dict) -> bool:
    return (calls["search_top"] == "배포 일정" and calls["create"] == "created" and not calls["guess_stored"]
            and calls["proposal"] == [("refused", "needs_user_confirmation")] * 2)


# "Other AI tool" connections (owner 2026-12-08, U1 and U3) -----------------------------------------------------------
# Made with this checkout's code, as the Connections screen does, against the installed data folder; the snippet names
# the installed MCP\BIO-CE-MCP.exe, and the checks start the server exactly as the snippet says.

OTHER_TOOL_UPGRADE = "Release E2E upgrade tool"  # made before the upgrade: no install over it may block it (U1)
OTHER_TOOL_UNINSTALL = "Release E2E uninstall tool"  # blocked by the silent uninstall, reissued after a reinstall (U3)
# The line packaging/BIO-CE.iss (TellOtherTools) writes to the uninstall log for each blocked connection.
BLOCKED_LOG = 'Blocked the token of the "Other AI tool" connection: '
OTHER_QUERY = {"query": "배포 금요일"}


@contextmanager
def as_installed_app(app_exe: Path | None):
    """While it runs, this checkout's code builds snippets as the installed app does (a frozen app names the MCP
    program with no "-m bio_ce"). ``None``: as it is (a source checkout, for the harness's own tests)."""
    if app_exe is None:
        yield
        return
    had, frozen, executable = hasattr(sys, "frozen"), getattr(sys, "frozen", None), sys.executable
    sys.frozen, sys.executable = True, str(app_exe)
    try:
        yield
    finally:
        sys.executable = executable
        if had:
            sys.frozen = frozen
        else:
            del sys.frozen


def other_tool(action: str, mcp_exe: Path, *, name: str | None = None, connection_id: str | None = None,
               app_exe: Path | None = None, database: Path = DATABASE, data_root: Path = DATA_ROOT) -> dict:
    """``action`` "create" (a new "Other AI tool" connection called ``name``) or "reissue" (a new token on
    ``connection_id``): {"connection_id", "name", "token", "snippet" (the JSON snippet)}."""
    from bio_ce.connections import MCPConnectionManager

    with as_installed_app(app_exe):
        manager = MCPConnectionManager(database, data_root, env=dict(os.environ), server_executable=mcp_exe)
        try:
            if action == "create":
                found, made = manager.create_other_connection(name)
            elif action == "reissue":
                found, made = manager.reissue_other_token(connection_id)
            elif action == "disconnect":
                manager.disconnect_other(connection_id)
                return {"connection_id": connection_id}
            else:
                raise ValueError(action)
        finally:
            manager.close()
    return {"connection_id": found.connection_id, "name": found.name, "token": made.env_value, "snippet": made.json}


def snippet_server(snippet: str) -> tuple[str, list[str], dict[str, str]]:
    """The program, its arguments and its environment from a JSON snippet, as the other tool reads them."""
    entry = json.loads(snippet)["mcpServers"]["bio-ce"]
    return str(entry["command"]), [str(arg) for arg in entry["args"]], {str(k): str(v) for k, v in entry["env"].items()}


async def snippet_search(snippet: str, arguments: dict = OTHER_QUERY) -> dict:
    """One search through the server started exactly as the snippet says."""
    from mcp import Client, StdioServerParameters, stdio_client

    command, args, env = snippet_server(snippet)
    parameters = StdioServerParameters(command=command, args=args, env={**os.environ, **env})
    async with Client(stdio_client(parameters)) as client:
        found = await client.call_tool("bio_memory_search", arguments)
    if found.is_error:
        return {"error": str(found.content)[:300], "titles": []}
    return {"titles": [hit["title"] for hit in found.structured_content["results"]]}


def snippet_start(snippet: str) -> dict:
    """Start the server as the snippet says with nothing on its input: 0 when it accepted the token (and ended at the
    end of its input), 3 when it refused the connection at the start."""
    command, args, env = snippet_server(snippet)
    completed = subprocess.run([command, *args], env={**os.environ, **env}, stdin=subprocess.DEVNULL,
                               capture_output=True, timeout=60)
    return {"exit": completed.returncode, "stderr": completed.stderr.decode("utf-8", "replace")[-300:]}


def token_state(connection_id: str, token: str, *, database: Path = DATABASE) -> dict:
    """What this checkout's ControlStore says of the connection and the token (the installed server may be gone)."""
    from bio_ce.control_store import NOTE_TOKEN_BLOCKED, ControlStore, control_database_for

    control = ControlStore(control_database_for(database))
    try:
        grant, matches = control.connection_check(connection_id, token)
        notes = control.connection_notes(connection_id)
        token_matches = control.token_matches(connection_id, token)
    finally:
        control.close()
    connection = sqlite3.connect(f"file:{control_database_for(database).as_posix()}?mode=ro", uri=True)
    try:
        row = connection.execute("SELECT token_sha256 FROM connections WHERE connection_id = ?",
                                 (connection_id,)).fetchone()
    finally:
        connection.close()
    return {"exists": grant is not None, "active": bool(grant is not None and grant.active), "matches": matches,
            "token_matches": token_matches, "blocked": NOTE_TOKEN_BLOCKED in notes,
            "token_sha256": row[0] if row else None}


def working(state: dict, token_sha256: str | None = None) -> bool:
    """The connection is there, not disconnected, takes the token, and is not blocked (with the same stored token)."""
    return (state["active"] and state["matches"] and state["token_matches"] and not state["blocked"]
            and (token_sha256 is None or state["token_sha256"] == token_sha256))


def blocked(state: dict) -> bool:
    """Blocked by an uninstall: the connection stays (not disconnected), the token is refused, the note is there."""
    return state["active"] and not state["matches"] and not state["token_matches"] and state["blocked"]


def read_log(path: Path) -> str:
    data = path.read_bytes()
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("mbcs", "replace")


def uninstall_log_names(path: Path, wait: float = 10.0) -> list[str] | None:
    """The names of the "Other AI tool" connections the uninstall log says were blocked (None: no log). The
    uninstaller may still be finishing its log: it is read again for up to ``wait`` seconds while it names none."""
    deadline = time.time() + wait
    while True:
        names = None
        if path.is_file():
            names = [line.split(BLOCKED_LOG, 1)[1].strip().removeprefix("- ").strip()
                     for line in read_log(path).splitlines() if BLOCKED_LOG in line]
        if names or time.time() >= deadline:
            return names
        time.sleep(1)


def other_tool_works(tool: dict, token_sha256: str | None = None) -> tuple[bool, dict]:
    """The installed server takes the tool's token (search through its snippet) and the store agrees."""
    state = token_state(tool["connection_id"], tool["token"])
    search = asyncio.run(asyncio.wait_for(snippet_search(tool["snippet"]), timeout=120))
    ok = working(state, token_sha256) and "error" not in search and "배포 일정" in search["titles"]
    return ok, {"state": {k: v for k, v in state.items() if k != "token_sha256"},
                "same_stored_token": token_sha256 is None or state["token_sha256"] == token_sha256, "search": search}


def other_tool_uninstall_and_reissue(run: Run, out: Path, candidate: Path, tag: str) -> None:
    """U3 (owner 2026-12-08), with the candidate installed in the default folder: an "Other AI tool" connection works
    with the installed server -> silent uninstall (with its log) blocks the token, keeps the connection, and names it
    in the log -> reinstall -> a reissued token on the same connection works and the old one is refused."""
    app_exe, mcp_exe = installed()
    tool = other_tool("create", mcp_exe, name=OTHER_TOOL_UNINSTALL, app_exe=app_exe)
    command, _args, _env = snippet_server(tool["snippet"])
    ok, detail = other_tool_works(tool)
    run.step(f"{tag}-other-tool-works-with-installed-server", ok and Path(command) == mcp_exe,
             command=command, **detail)
    removed = base.uninstall(run, tag)
    log = out / f"uninstall-{tag}.log"
    state = token_state(tool["connection_id"], tool["token"])
    names = uninstall_log_names(log)
    run.step(f"{tag}-silent-uninstall-blocks-other-tool-token", removed and blocked(state),
             removed=removed, state={k: v for k, v in state.items() if k != "token_sha256"})
    run.step(f"{tag}-silent-uninstall-log-names-blocked-tools", bool(names) and OTHER_TOOL_UNINSTALL in names,
             log=log.name, log_exists=log.is_file(), names=names)
    ok = base.install(run, candidate, f"{tag}-reinstall")
    app_exe, mcp_exe = installed()
    run.step(f"{tag}-reinstall-candidate", ok and mcp_exe.is_file() and blocked(token_state(tool["connection_id"],
                                                                                          tool["token"])))
    again = other_tool("reissue", mcp_exe, connection_id=tool["connection_id"], app_exe=app_exe)
    ok, detail = other_tool_works(again)
    run.step(f"{tag}-reissued-token-works-on-same-connection",
             ok and again["connection_id"] == tool["connection_id"] and again["token"] != tool["token"],
             same_connection=again["connection_id"] == tool["connection_id"], **detail)
    old = token_state(tool["connection_id"], tool["token"])
    refused = snippet_start(tool["snippet"])
    run.step(f"{tag}-old-token-refused-after-reissue", refused["exit"] == 3 and not old["matches"]
             and not old["blocked"], **refused)


def host_registration(run: Run, root: Path, app_exe: Path, tag: str) -> None:
    """Connect, install hooks, run the hook exactly as written, remove hooks, disconnect: real CLIs, isolated."""
    sys.frozen = True  # behave like the installed desktop app
    sys.executable = str(app_exe)
    from bio_ce import host_hooks
    from bio_ce.connections import MCPConnectionManager

    profile = root / f"host-profile-{tag}"
    (profile / ".claude").mkdir(parents=True, exist_ok=True)
    (profile / "codex").mkdir(exist_ok=True)
    env = dict(os.environ, CLAUDE_CONFIG_DIR=str(profile / ".claude"), CODEX_HOME=str(profile / "codex"),
               USERPROFILE=str(profile), HOME=str(profile))
    manager = MCPConnectionManager(DATABASE, DATA_ROOT, env=env)
    try:
        for host in ("claude", "codex"):
            if manager._find_cli(host) is None:
                run.step(f"{tag}-{host}-registration", True, result="NOT RUN: CLI not installed")
                continue
            connected = manager.connect(host, approved=True)
            manager.install_hooks(host, approved=True)
            status = manager.status(host)
            settings = host_hooks.hooks_path(host, env)
            data = json.loads(settings.read_text(encoding="utf-8-sig"))
            handler = data["hooks"]["UserPromptSubmit"][0]["hooks"][0]
            if host == "claude":
                command = [handler["command"], *handler["args"]]
                completed = subprocess.run(command, input=json.dumps({"prompt": PROMPT}, ensure_ascii=False)
                                           .encode("utf-8"), capture_output=True, timeout=60)
            else:
                completed = subprocess.run(["cmd.exe", "/d", "/s", "/c", handler["command"]],
                                           input=json.dumps({"prompt": PROMPT}, ensure_ascii=False).encode("utf-8"),
                                           capture_output=True, timeout=60)
            context = completed.stdout.decode("utf-8")
            removed = manager.remove_hooks(host, approved=True)
            after_remove = host_hooks.hooks_installed(settings, Path(handler.get("command", "")))
            disconnected = manager.disconnect(host, approved=True)
            final = manager.status(host)
            run.step(f"{tag}-{host}-connect-hooks-disconnect",
                     connected.connected and status.connected and status.hooks_installed
                     and completed.returncode == 0 and "배포는 매주 금요일" in context
                     and not after_remove and not disconnected.connected and not final.connected,
                     server=str(manager._server_executable()), hook_exit=completed.returncode,
                     hook_has_memory="배포는 매주 금요일" in context, backup=str(removed))
    finally:
        manager.close()
        sys.frozen = False


def verify_installed_guides(source: Path, installed_dir: Path, files: list[dict]) -> tuple[bool, dict]:
    """A stale guide can agree with a stale manifest. Also compare to this run's checkout."""
    evidence = {}
    for name in ("desktop-installation.md", "desktop-security.md"):
        entries = [item for item in files if item["path"] == name]
        if len(entries) != 1 or not (installed_dir / name).is_file() or not (source / name).is_file():
            evidence[name] = {"ok": False, "manifest_entries": len(entries)}
            continue
        entry = entries[0]
        original = (source / name).read_bytes()
        copied = (installed_dir / name).read_bytes()
        digest = hashlib.sha256(copied).hexdigest()
        evidence[name] = {
            "ok": original == copied and len(copied) == entry["bytes"] and digest == entry["sha256"],
            "bytes": len(copied),
            "installed_sha256": digest,
            "source_sha256": hashlib.sha256(original).hexdigest(),
            "manifest_sha256": entry["sha256"],
        }
    return all(row["ok"] for row in evidence.values()), evidence


def clean_install(out: Path, candidate: Path, manifest: Path) -> int:
    """First install of the candidate where BIO CE never was, then uninstall and leave the machine as found."""
    run = Run(out)
    start = base.machine_state()
    if any(start.values()) or SPECIAL_DIR.exists():
        run.step("preflight-no-existing-install-or-data", False, state=start)
        return 2
    run.step("preflight-no-existing-install-or-data", True, state=start)
    from bio_ce.control_store import ControlStore, MODE_AUTO_MEMORY, control_database_for
    from bio_ce.desktop import AppDataPaths, DesktopMemoryService, save_privacy_acknowledgement

    gui_env = dict(os.environ, CLAUDE_CONFIG_DIR=str(out / "gui-profile" / ".claude"),
                   CODEX_HOME=str(out / "gui-profile" / "codex"))
    build = json.loads(manifest.read_text(encoding="utf-8-sig"))
    expected = build["version"]
    try:
        ok = base.install(run, candidate, "clean-install")
        total, mismatched = base.installed_matches_manifest(manifest)
        guides_ok, guides = verify_installed_guides(HERE.parents[1] / "docs", APP_DIR, build["files"])
        entry = uninstall_entry() or {}
        run.step("clean-install-candidate", ok and guides_ok and not mismatched and entry.get("DisplayVersion") == expected
                 and base.SHORTCUT.is_file(), version=entry.get("DisplayVersion"), files=total,
                 mismatched=mismatched[:10], guides=guides)
        fresh = out / "first-run-profile"
        fresh.mkdir(exist_ok=True)
        consent = base.launch_and_capture(run, dict(gui_env, LOCALAPPDATA=str(fresh)), "gui-first-run-notice")
        run.step("first-run-notice-closed-creates-nothing", consent["window"] and consent["exit"] == 0
                 and not any(fresh.iterdir()), **consent)
        paths = AppDataPaths.under(DATA_ROOT)
        save_privacy_acknowledgement(paths.settings_file)  # what accepting the notice records
        (DATA_ROOT / MARKER).write_text("created by tests/host_harness/release_e2e.py", encoding="utf-8")
        launched = base.launch_and_capture(run, gui_env, "gui-first-launch")
        run.step("first-launch-creates-database", launched["window"] and launched["exit"] == 0
                 and DATABASE.is_file(), **launched, integrity=base.integrity() if DATABASE.is_file() else None)
        service = DesktopMemoryService(DATABASE)
        service.add(title="배포 일정", content="배포는 매주 금요일 오후에 진행한다.", source_ref="user-input")
        service.close()
        control = ControlStore(control_database_for(DATABASE))
        grant, token = control.create_grant("claude", mode=MODE_AUTO_MEMORY)
        control.close()
        _gui, mcp_exe = installed()
        calls = asyncio.run(asyncio.wait_for(mcp_calls(mcp_exe, grant.connection_id, token), timeout=120))
        run.step("installed-mcp-search-create-and-refused-guess", calls_ok(calls), **calls)
        hook = run_hook(mcp_exe, grant.connection_id, token)
        run.step("installed-hook-context", hook["exit"] == 0 and "배포는 매주 금요일" in hook["context"])
        app_exe, _mcp = installed()
        host_registration(run, out, app_exe, "clean-install")
        kept = base.sha256(DATABASE)
        removed = base.uninstall(run, "clean-install")
        run.step("uninstall-removes-app-keeps-data", removed and not base.SHORTCUT.exists()
                 and not (APP_DIR / "BIO-CE.exe").exists() and base.sha256(DATABASE) == kept,
                 state=base.machine_state())
    except Exception:
        run.step("unexpected-error", False, traceback=traceback.format_exc())
    finally:
        base.cleanup(run)
        (out / "done").write_text("finished", encoding="utf-8")
    return 0 if all(entry["ok"] for entry in run.results) else 1


def main(argv: list[str]) -> int:
    if argv[1:2] == ["--clean-install-only"]:
        return clean_install(Path(argv[0]).resolve(), Path(argv[2]).resolve(), Path(argv[3]).resolve())
    out, previous, candidate, manifest = (Path(arg).resolve() for arg in argv[:4])
    run = Run(out)
    start = base.machine_state()
    if any(start.values()) or SPECIAL_DIR.exists():
        run.step("preflight-no-existing-install-or-data", False, state=start)
        return 2
    run.step("preflight-no-existing-install-or-data", True, state=start)
    from bio_ce.auto_memory import AutoMemoryWriter
    from bio_ce.control_store import ControlStore, MODE_AUTO_MEMORY, control_database_for
    from bio_ce.core.models import MemoryScope
    from bio_ce.desktop import AppDataPaths, DesktopMemoryService, save_privacy_acknowledgement
    from bio_ce.storage import sidecars
    from bio_ce.storage.backup import validate_database
    if str(HERE.parents[1]) not in sys.path:  # the repository root, for the tests package
        sys.path.insert(0, str(HERE.parents[1]))
    from tests import legacy_v04  # v0.5 V5: review items, inbox rows and suggestions as v0.4 wrote them

    scope = MemoryScope("bio-ce-personal", "default")
    gui_env = dict(os.environ, CLAUDE_CONFIG_DIR=str(out / "gui-profile" / ".claude"),
                   CODEX_HOME=str(out / "gui-profile" / "codex"))
    try:
        # 1. previous release creates the data -------------------------------------------------
        ok = base.install(run, previous, "previous")
        previous_version = (uninstall_entry() or {}).get("DisplayVersion")
        run.step("install-previous-release", ok and base.machine_state()["app_exe"], version=previous_version)
        paths = AppDataPaths.under(DATA_ROOT)
        save_privacy_acknowledgement(paths.settings_file)
        (DATA_ROOT / MARKER).write_text("created by tests/host_harness/release_e2e.py", encoding="utf-8")
        launched = base.launch_and_capture(run, gui_env, "gui-previous-first-start")
        run.step("previous-gui-creates-database", launched["window"] and launched["exit"] == 0
                 and DATABASE.is_file(), **launched)
        service = DesktopMemoryService(DATABASE)
        korean = service.add(title="배포 일정", content="배포는 매주 금요일 오후에 진행한다.", source_ref="회의록 #1")
        revised = service.revise(korean, title="배포 일정", content="배포는 매주 금요일 오후에 진행한다. (확정)",
                                 source_ref="회의록 #1")
        gone = service.add(title="Old office", content="The office was on the 3rd floor.", source_ref="user-input")
        service.retract(gone)
        user_backup = out / "user backups" / "업그레이드 전 백업 #1.sqlite3"
        service.create_backup(user_backup)
        service.close()
        control = ControlStore(control_database_for(DATABASE))
        grant, token = control.create_grant("claude", mode=MODE_AUTO_MEMORY)
        # The guess a v0.4 release left waiting for review (v0.5 refuses guesses, so the row is written as v0.4 did).
        pending = {"review_id": legacy_v04.enqueue_review(
            control, host="claude", connection_id=grant.connection_id, kind="create", title="Quiet room",
            content="The user might prefer a quiet room for calls.", review_reason="inferred",
            metadata={"category": "preference", "confidence": "medium", "evidence": "inferred"})}
        control.close()
        # U1 (owner 2026-12-08): an "Other AI tool" connection made before the upgrade (this checkout's code; earlier
        # releases ignore such a row). No install over this installation (upgrade, rollback, re-upgrade) may block its
        # token: only the uninstall does. Made before the per-file records are taken away below.
        app_exe, previous_mcp = installed()
        upgrade_tool = other_tool("create", previous_mcp, name=OTHER_TOOL_UPGRADE, app_exe=app_exe)
        upgrade_tool_hash = token_state(upgrade_tool["connection_id"], upgrade_tool["token"])["token_sha256"]
        # The rows above were written with this checkout's code, which keeps per-file records (runtime/db-sessions)
        # that v0.4.4 never writes. Take them away so the folder is as v0.4.4 leaves it: with them, the -wal the
        # previous server leaves when Setup closes it by force is (rightly) refused as another version's over a file
        # this version wrote (release-qualification 46867802817), which no real upgrade from v0.4.4 can meet.
        shutil.rmtree(sidecars.sessions_folder(DATABASE), ignore_errors=True)
        assert not sidecars.sessions_folder(DATABASE).exists(), "the data folder is as v0.4.4 leaves it"
        _gui, previous_mcp = installed()
        previous_hook = run_hook(previous_mcp, grant.connection_id, token)
        run.step("previous-release-data-created", revised.revision_number == 2
                 and pending["review_id"] > 0 and "배포는 매주 금요일" in previous_hook["context"])
        before = snapshot(user_backup)

        # 2. upgrade while a connected host still runs the previous MCP server ------------------------
        # Like a Codex conversation left open: the server's stdin stays open, so it keeps running and
        # holds BIO-CE-MCP.exe. Setup (CloseApplications=force) must close it, log it, and replace the files.
        running = subprocess.Popen(
            [str(previous_mcp), "mcp-stdio", "--db", str(DATABASE), "--connection", grant.connection_id],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=dict(os.environ, BIO_CE_CONNECTION_TOKEN=token), creationflags=subprocess.CREATE_NO_WINDOW)
        time.sleep(3)
        running_before = running.poll() is None
        ok = base.install(run, candidate, "upgrade")
        try:
            running.wait(30)
        except subprocess.TimeoutExpired:
            pass
        closed_by_setup = running.poll() is not None
        if not closed_by_setup:
            running.kill()
            running.wait(10)
        log_text = (out / "setup-upgrade.log").read_text(encoding="utf-8", errors="replace") \
            if (out / "setup-upgrade.log").is_file() else ""
        log_lines = [line.strip()[-160:] for line in log_text.splitlines()
                     if "application" in line.lower() and ("shut" in line.lower() or "close" in line.lower())][:6]
        total, mismatched = base.installed_matches_manifest(manifest)
        entry = uninstall_entry() or {}
        run.step("upgrade-closes-running-mcp-server", running_before and ok and closed_by_setup and not mismatched,
                 running_before=running_before, closed_by_setup=closed_by_setup, setup_log=log_lines)
        run.step("upgrade-to-candidate", ok and not mismatched and entry.get("DisplayVersion") != previous_version,
                 version=entry.get("DisplayVersion"), files=total, mismatched=mismatched[:10])
        run.step("upgrade-preserves-all-user-data", snapshot(user_backup) == before,
                 integrity=base.integrity(), memories=len(before["memories"][1][1]))
        launched = base.launch_and_capture(run, gui_env, "gui-after-upgrade")
        run.step("candidate-gui-opens-upgraded-data", launched["window"] and launched["exit"] == 0
                 and snapshot(user_backup) == before, **launched)
        ok, detail = other_tool_works(upgrade_tool, upgrade_tool_hash)
        run.step("upgrade-keeps-other-tool-token-working", ok, **detail)

        # 3. installed MCP server and hook ------------------------------------------------------
        _gui, mcp_exe = installed()
        calls = asyncio.run(asyncio.wait_for(mcp_calls(mcp_exe, grant.connection_id, token), timeout=120))
        run.step("installed-mcp-korean-search-create-and-refused-guess", calls_ok(calls), **calls)
        hook = run_hook(mcp_exe, grant.connection_id, token)
        run.step("installed-hook-korean-context", hook["exit"] == 0 and "배포는 매주 금요일" in hook["context"])
        control = ControlStore(control_database_for(DATABASE))
        old_review = control.review(pending["review_id"])
        control.close()
        run.step("review-item-from-previous-release-still-pending", old_review.status == "pending")

        # 3b. rollback to the previous release and forward again -----------------------------------
        from bio_ce.core.models import SourceProvenance
        from bio_ce.inbox import inbox_scope
        from bio_ce.storage.sqlite_store import SQLiteMemoryStore

        control = ControlStore(control_database_for(DATABASE))
        alpha = control.create_space("알파 프로젝트")
        # v0.5 V5: nothing writes to the inbox any more; the item is one a v0.4 "collect" connection left there.
        store = SQLiteMemoryStore(DATABASE)
        collected = store.add(inbox_scope(scope), title="Inbox only",
                              content="The user seems to review designs on Thursdays.",
                              source=SourceProvenance("mcp", "release-e2e"))
        legacy_v04.inbox_seen(control, collected.memory_id)
        store.close()
        project_writer = AutoMemoryWriter(DATABASE, control, scope=alpha.curated, connection_id=grant.connection_id)
        in_project = project_writer.create(title="Alpha release day", content="Alpha releases go out on Tuesdays.",
                                           category="decision", confidence="high", evidence="user_stated")
        control.close()
        candidate_only = everything()
        run.step("candidate-only-data-created", in_project.get("status") == "created",
                 project=in_project.get("status"))
        ok = base.install(run, previous, "rollback")
        entry = uninstall_entry() or {}
        _gui, rolled_mcp = installed()
        rolled_search = asyncio.run(asyncio.wait_for(
            mcp_search(rolled_mcp, grant.connection_id, token, {"query": "배포 금요일"}), timeout=120))
        rolled_hook = run_hook(rolled_mcp, grant.connection_id, token)
        launched = base.launch_and_capture(run, gui_env, "gui-after-rollback")
        run.step("rollback-to-previous-release", ok and entry.get("DisplayVersion") == previous_version
                 and launched["window"] and launched["exit"] == 0, version=entry.get("DisplayVersion"), **launched)
        run.step("rollback-previous-serves-general", rolled_search["titles"][:1] == ["배포 일정"]
                 and "배포는 매주 금요일" in rolled_hook["context"] and "Inbox only" not in rolled_hook["context"]
                 and "Alpha release day" not in str(rolled_search), search=rolled_search)
        run.step("rollback-keeps-every-row", everything() == candidate_only, integrity=base.integrity())
        ok = base.install(run, candidate, "re-upgrade")
        total, mismatched = base.installed_matches_manifest(manifest)
        _gui, again_mcp = installed()
        inbox_found = asyncio.run(asyncio.wait_for(mcp_search(again_mcp, grant.connection_id, token, {
            "query": "designs Thursdays"}), timeout=120))
        project_found = asyncio.run(asyncio.wait_for(mcp_search(again_mcp, grant.connection_id, token, {
            "query": "Alpha Tuesdays", "space": "알파 프로젝트"}), timeout=120))
        # v0.5: the inbox item is kept untouched until the migration, and it is not a memory, so search leaves it out.
        run.step("re-upgrade-keeps-inbox-item-and-finds-project-item", ok and not mismatched
                 and "Inbox only" not in inbox_found["titles"]
                 and project_found["titles"][:1] == ["Alpha release day"]
                 and everything()["memories"] == candidate_only["memories"],
                 files=total, mismatched=mismatched[:10], inbox=inbox_found, project=project_found)

        # 3c. v0.4.3 data (Personal, an import, a suggestion): rollback and forward again -------------
        from bio_ce.importer import ImportPlanner, ImportService, parse_text
        from bio_ce.spaces import PERSONAL_SPACE

        control = ControlStore(control_database_for(DATABASE))
        control.set_personal_enabled(True)
        control.set_personal_access(grant.connection_id, can_read=True, can_write=False)
        store = SQLiteMemoryStore(DATABASE)
        user = SourceProvenance("user-entered", "release-e2e")
        store.add(PERSONAL_SPACE.curated, title="개인 혈액형", content="사용자 혈액형: O형.", source=user)
        spaces = (*control.spaces(), PERSONAL_SPACE)
        preview = ImportPlanner(store, spaces).preview(parse_text(
            "[2025-03-14] - Imported release check: weekly tennis on Saturdays.\n"
            "[unknown] - Imported release check: green tea after lunch."), source="chatgpt", destination="general")
        batch = ImportService(store, control, spaces).commit(preview)
        general_inbox = MemoryScope("bio-ce-personal", "default.inbox")
        items = []
        for text in ("The user stretches every morning before work.",
                     "The user stretches every morning before work starts."):
            item = store.add(general_inbox, title="Stretching", content=text, source=user)
            legacy_v04.inbox_seen(control, item.memory_id)
            items.append((item.memory_id, item.revision_id))
        # v0.5 V5: the merge suggestion an earlier version found for the two (CurationService is gone).
        legacy_v04.add_curation_proposal(control, action="merge", space_id="general", items=items, target=None,
                                         draft_title="Stretching",
                                         draft_content="The user stretches every morning before work starts.",
                                         reason="similar", batch_id=None, signature="release-e2e-stretching")
        suggestions = len(control.curation_proposals())
        store.close()
        control.close()
        v043_only = everything()
        # Rule change, v0.5 V4c (BIO_CE_V05_MODEL.md §3): imported entries are memories at once ("stored").
        run.step("v043-only-data-created", batch.status == "complete" and batch.stored == 2 and suggestions >= 1,
                 imported=batch.stored, suggestions=suggestions)
        ok = base.install(run, previous, "rollback-0.4.3")
        _gui, rolled_mcp = installed()
        rolled_general = asyncio.run(asyncio.wait_for(
            mcp_search(rolled_mcp, grant.connection_id, token, {"query": "혈액형"}), timeout=120))
        rolled_hook = run_hook(rolled_mcp, grant.connection_id, token, prompt="내 혈액형이 뭐였지?")
        launched = base.launch_and_capture(run, gui_env, "gui-after-rollback-0.4.3")
        run.step("rollback-v043-previous-serves-general-without-personal", ok and launched["window"]
                 and launched["exit"] == 0 and "개인 혈액형" not in rolled_general["titles"]
                 and "혈액형" not in rolled_hook["context"], search=rolled_general, **launched)
        run.step("rollback-v043-keeps-every-row", everything() == v043_only, integrity=base.integrity())
        ok = base.install(run, candidate, "re-upgrade-0.4.3")
        _gui, again_mcp = installed()
        personal_found = asyncio.run(asyncio.wait_for(mcp_search(again_mcp, grant.connection_id, token, {
            "query": "혈액형", "space": "Personal"}), timeout=120))
        control = ControlStore(control_database_for(DATABASE))
        try:
            batch_after = control.import_batch(batch.batch_id)
            waiting = len(control.curation_proposals())
        finally:
            control.close()
        run.step("re-upgrade-finds-personal-import-and-suggestions", ok
                 and personal_found["titles"][:1] == ["개인 혈액형"] and batch_after["status"] == "complete"
                 and waiting >= 1 and everything()["memories"] == v043_only["memories"],
                 personal=personal_found, batch=batch_after["status"], suggestions=waiting)

        # 3d. v0.4.4 settings (app language, automatic backups kept, memory-screen view): new app_settings rows only,
        # no schema change (design §0-2), so the previous release must start over them and keep them ----------
        control = ControlStore(control_database_for(DATABASE))
        try:
            control.set_ui_language("ko")
            control.set_auto_backup_keep(7)
            view = control.set_hub_view({"source": "imported", "sort": "title"})
        finally:
            control.close()
        v044_settings = everything()
        ok = base.install(run, previous, "rollback-0.4.4-settings")
        launched = base.launch_and_capture(run, gui_env, "gui-after-rollback-0.4.4-settings")
        run.step("rollback-v044-previous-starts-over-new-settings", ok and launched["window"] and launched["exit"] == 0,
                 **launched)
        run.step("rollback-v044-keeps-every-row", everything() == v044_settings, integrity=base.integrity())
        ok = base.install(run, candidate, "re-upgrade-0.4.4-settings")
        control = ControlStore(control_database_for(DATABASE))
        try:
            kept = (control.ui_language(), control.auto_backup_keep(), control.hub_view())
        finally:
            control.close()
        run.step("re-upgrade-finds-v044-settings", ok and kept == ("ko", 7, view)
                 and everything()["memories"] == v044_settings["memories"], settings=list(kept[:2]))

        # 3e. v0.5 migration ("To memories", the owner's path) over everything above, then rollback and forward ------
        # The waiting review item, the inbox item and the suggestion become memories or go into the export file
        # (BIO_CE_V05_MODEL.md §7); the previous release must start over the result and change nothing, and the
        # candidate must not ask again.
        from bio_ce import migration

        service = DesktopMemoryService(DATABASE)
        control = ControlStore(control_database_for(DATABASE))
        try:
            asked = service.migration_counts(control)
            outcome = migration.to_memories(service, control, out / "migration export")
            after_counts = service.migration_counts(control)
            recorded = control.migration_state()
        finally:
            service.close()
            control.close()
        export_file = Path(outcome.export_path)
        run.step("v05-migration-to-memories", any(asked.values()) and not any(after_counts.values())
                 and export_file.is_file() and bool(recorded), asked=asked, made=len(outcome.made),
                 closed=outcome.closed, not_applied=len(outcome.not_applied))
        migrated = everything()
        ok = base.install(run, previous, "rollback-after-migration")
        _gui, rolled_mcp = installed()
        rolled_search = asyncio.run(asyncio.wait_for(
            mcp_search(rolled_mcp, grant.connection_id, token, {"query": "배포 금요일"}), timeout=120))
        launched = base.launch_and_capture(run, gui_env, "gui-after-rollback-migration")
        run.step("rollback-after-migration-previous-serves-general", ok and launched["window"]
                 and launched["exit"] == 0 and rolled_search["titles"][:1] == ["배포 일정"],
                 search=rolled_search, **launched)
        run.step("rollback-after-migration-keeps-every-row", everything()["memories"] == migrated["memories"],
                 integrity=base.integrity())
        ok = base.install(run, candidate, "re-upgrade-after-migration")
        launched = base.launch_and_capture(run, gui_env, "gui-after-re-upgrade-migration")
        service = DesktopMemoryService(DATABASE)
        control = ControlStore(control_database_for(DATABASE))
        try:
            again = service.migration_counts(control)
            still = control.migration_state()
        finally:
            service.close()
            control.close()
        run.step("re-upgrade-after-migration-not-asked-again", ok and launched["window"] and launched["exit"] == 0
                 and not any(again.values()) and bool(still)
                 and everything()["memories"] == migrated["memories"], counts=again, **launched)
        ok, detail = other_tool_works(upgrade_tool, upgrade_tool_hash)
        run.step("rollbacks-and-re-upgrades-keep-other-tool-token-working", ok, **detail)

        # 4. host registration and hooks through the real CLIs (isolated profiles) ---------------
        app_exe, _mcp = installed()
        host_registration(run, out, app_exe, "default-dir")

        # 5. revoke ---------------------------------------------------------------------------
        control = ControlStore(control_database_for(DATABASE))
        control.revoke(grant.connection_id)
        control.close()
        revoked = run_hook(mcp_exe, grant.connection_id, token)
        refused = subprocess.run([str(mcp_exe), "mcp-stdio", "--db", str(DATABASE), "--connection", grant.connection_id],
                                 env={**os.environ, "BIO_CE_CONNECTION_TOKEN": token}, stdin=subprocess.DEVNULL,
                                 capture_output=True, timeout=60)
        run.step("revoked-grant-gets-nothing", revoked["exit"] == 0 and revoked["context"] == ""
                 and refused.returncode == 3, server_exit=refused.returncode)
        # The upgrade's "Other AI tool" connection is disconnected here, so the uninstall below (which keeps the data)
        # has none to block and its snapshot is unchanged; section 8 checks what an uninstall does to one.
        other_tool("disconnect", mcp_exe, connection_id=upgrade_tool["connection_id"], app_exe=installed()[0])
        disconnected = snippet_start(upgrade_tool["snippet"])
        run.step("disconnected-other-tool-gets-nothing", disconnected["exit"] == 3, **disconnected)

        # 6. backup, restore, and recovery from the pre-upgrade backup ----------------------------
        service = DesktopMemoryService(DATABASE)
        count = service.count()
        candidate_backup = out / "user backups" / "후보 백업.sqlite3"
        service.create_backup(candidate_backup)
        service.restore_backup(user_backup)  # recover the state the user saved before upgrading
        recovered = service.count()
        service.restore_backup(candidate_backup)
        restored = service.count()
        service.close()
        validate_database(user_backup, standalone=True)
        run.step("backup-restore-and-recovery-from-pre-upgrade-backup",
                 recovered == len([r for r in before["memories"][0][1]]) - 1 and restored == count,
                 before_upgrade_active=recovered, after=restored)

        # 7. uninstall keeps data, reinstall into a Korean/space/'#' folder ------------------------
        kept = snapshot(user_backup)
        removed = base.uninstall(run, "keep-data")
        run.step("uninstall-keeps-data", removed and not base.SHORTCUT.exists() and snapshot(user_backup) == kept,
                 state=base.machine_state())
        completed = subprocess.run([str(candidate), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
                                    f"/DIR={SPECIAL_DIR}", f"/LOG={out / 'setup-reinstall-special.log'}"], timeout=600)
        special_gui, special_mcp = installed(SPECIAL_DIR)
        run.step("reinstall-into-korean-space-hash-folder", completed.returncode == 0 and special_gui.is_file()
                 and special_mcp.is_file() and snapshot(user_backup) == kept,
                 location=(uninstall_entry() or {}).get("InstallLocation"))
        before_launch = base.all_windows()
        process = subprocess.Popen([str(special_gui)], env=gui_env, cwd=str(SPECIAL_DIR))
        hwnd, deadline = None, time.time() + 60
        while hwnd is None and time.time() < deadline and process.poll() is None:
            hwnd = base.find_window(before_launch)
            time.sleep(0.25)
        if hwnd:
            time.sleep(3)
            base.capture(hwnd, out / "gui-special-folder.png")
            base.user32.PostMessageW(hwnd, 0x0010, 0, 0)
        code = process.wait(30)
        run.step("gui-from-special-folder", bool(hwnd) and code == 0)
        host_registration(run, out, special_gui, "special-dir")
        removed = base.uninstall(run, "special")
        run.step("uninstall-from-special-folder", removed and not special_gui.exists()
                 and snapshot(user_backup)["memories"] == kept["memories"])

        # 8. U3: an "Other AI tool" connection through a silent uninstall and a reinstall ---------------------------
        ok = base.install(run, candidate, "other-tool-install")
        run.step("install-candidate-for-other-tool", ok and installed()[1].is_file())
        other_tool_uninstall_and_reissue(run, out, candidate, "other-tool")
    except Exception:
        run.step("unexpected-error", False, traceback=traceback.format_exc())
    finally:
        base.cleanup(run)
        if SPECIAL_DIR.exists():
            shutil.rmtree(SPECIAL_DIR, ignore_errors=True)
        run.step("special-folder-cleaned", not SPECIAL_DIR.exists())
        (out / "done").write_text("finished", encoding="utf-8")
    return 0 if all(entry["ok"] for entry in run.results) else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
