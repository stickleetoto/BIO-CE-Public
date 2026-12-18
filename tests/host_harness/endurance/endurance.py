# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""BIO CE endurance test: "BIO CE never loses a memory", for hours. MANUAL RUN ONLY (not collected by pytest:
the file name does not start with test_); start it with run_endurance.ps1 beside this file. First run for
v1.0.0 (2026-12-04/05): 4 hours, 24 cycles, 140,861 operations, 106 server and 136 writer kills, 0 failures.

Synthetic data in ONE scratch folder under %LOCALAPPDATA%\\Temp\\bt (checked before anything starts; otherwise it
stops). Writers, each its own process: 3 MCP drivers (each starts a real stdio MCP server and talks to it over the
protocol, one connection each: codex, claude, claude_desktop) and 1 app-role process (DesktopMemoryService, the app's
service layer, no window). They store, update, move, retract, restore, go back to versions, mark wrong and search at
random. The orchestrator kills an MCP server or a whole writer at random times and starts it again.

After every cycle (all writers stopped) a NEW checker process verifies:
  1. PRAGMA integrity_check = ok for memories.sqlite3 and control.sqlite3;
  2. every write a writer was told succeeded is there: its revision (a create with its unique text), a retraction
     revision, a move's record (space_moves.move_id);
  3. each -wal stays under WAL_CAP bytes (the largest seen is reported);
  4. every memory's revisions are numbered 1..n without a gap, each points to the one before, and the memory's
     current revision is its last one.
At the end: the app's backup -> the app's restore into a new folder -> every row of memories and revisions compared.

Every cycle starts new processes from the orchestrator's unchanged environment (no nested temporary paths). Every
child installs the test sandbox first (tests/sandbox.py: redirected environment + a guard that stops the process
before it touches a real user location). The first failure stops everything; the evidence stays (databases, ledgers,
logs, seed). No product code changes; the MCP servers run with the per-hour write cap lifted inside the child only
(as tests/integration/test_night_concurrent_writers.py does).

usage (from run_endurance.ps1):
  python endurance.py orchestrate --work W --code C --seed S --minutes M --cycle-minutes K
"""

from __future__ import annotations

import argparse
import asyncio
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import random
import shutil
import sqlite3
import subprocess
import sys
import time
import traceback

WAL_CAP = 64 * 1024 * 1024
HOSTS = ("codex", "claude", "claude_desktop")
SPACES = ("Garden", "Kitchen", "Travel")
WORDS = ("green", "blue", "quiet", "early", "short", "warm", "metric", "dark", "plain", "local", "weekly", "small")
THINGS = ("tea", "tabs", "notes", "maps", "trains", "screens", "lists", "bread", "music", "plants", "fonts", "walks")
CATEGORY = "preference"
_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SERVER_SCRIPT = (
    "import sys\n"
    "from tests import sandbox\n"
    "sandbox.install()\n"
    "from bio_ce.auto_memory import AutoMemoryWriter\n"
    "AutoMemoryWriter.__init__.__kwdefaults__['max_writes_per_hour'] = 10 ** 9\n"
    "from bio_ce.cli import main\n"
    "sys.exit(main(sys.argv[1:]))\n"
)


# --------------------------------------------------------------------------------------------------- shared helpers

def now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def append_line(path: Path, record: dict) -> None:
    """One JSON line, flushed to disk before returning (a writer killed right after still has it)."""
    with open(path, "a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def read_lines(path: Path) -> tuple[list[dict], int]:
    """The ledger's records; a last line cut by a kill is counted, not read."""
    records, broken = [], 0
    if not path.is_file():
        return records, broken
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except ValueError:
            broken += 1
    return records, broken


def why(body) -> str:
    "A non-acknowledged answer in short: a refusal's status and code, or the error text."
    if isinstance(body, dict):
        return f"{body.get('status')}:{body.get('code', '')}"
    return str(body)[:160]


def stopping(work: Path) -> bool:
    return (work / "STOP").exists()


def child_env(work: Path, code: Path) -> dict:
    env = dict(os.environ)
    paths = [str(code), str(code / "src")] + [entry for entry in sys.path if entry and "site-packages" in entry]
    env["PYTHONPATH"] = os.pathsep.join(paths)
    env["BIO_CE_TEST_SANDBOX_BASE"] = str(work / "sb")
    env.pop("PYTHONHOME", None)
    return env


def python() -> str:
    # The base interpreter, not the venv's launcher: a kill then reaches the process itself.
    return getattr(sys, "_base_executable", sys.executable)


def install_sandbox() -> None:
    from tests import sandbox  # noqa: PLC0415 - must run before any BIO CE module is imported

    sandbox.install()


# ---------------------------------------------------------------------------------------- Windows process helpers

class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]


def process_table() -> dict[int, tuple[int, str]]:
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)
    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(entry)
    table = {}
    ok = k32.Process32FirstW(snap, ctypes.byref(entry))
    while ok:
        table[entry.th32ProcessID] = (entry.th32ParentProcessID, entry.szExeFile)
        ok = k32.Process32NextW(snap, ctypes.byref(entry))
    k32.CloseHandle(wintypes.HANDLE(snap))
    return table


def descendants(pid: int) -> list[int]:
    table = process_table()
    found, frontier = [], [pid]
    while frontier:
        parent = frontier.pop()
        for child, (ppid, _exe) in table.items():
            if ppid == parent and child not in found and child != pid:
                found.append(child)
                frontier.append(child)
    return found


def kill(pid: int) -> bool:
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    handle = k32.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
    if not handle:
        return False
    try:
        return bool(k32.TerminateProcess(wintypes.HANDLE(handle), 9))
    finally:
        k32.CloseHandle(wintypes.HANDLE(handle))


def kill_tree(pid: int) -> None:
    for child in reversed(descendants(pid)):
        kill(child)
    kill(pid)


# ------------------------------------------------------------------------------------------------------------ setup

def do_setup(work: Path) -> None:
    install_sandbox()
    from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
    from bio_ce.core.models import MemoryScope, SourceProvenance
    from bio_ce.storage.sqlite_store import SQLiteMemoryStore

    database = work / "data" / "memories.sqlite3"
    store = SQLiteMemoryStore(database)
    general = MemoryScope("bio-ce-personal", "default")
    seeds = []
    for number in range(20):
        revision = store.add(general, title=f"Seed note {number}",
                             content=f"A synthetic seed note number {number} written by the user.",
                             source=SourceProvenance("user-entered", "endurance-seed"))
        seeds.append(revision.memory_id)
    store.close()
    control = ControlStore(control_database_for(database))
    grants = {}
    for host in HOSTS:
        grant, token = control.create_grant(host)
        control.set_mode(grant.connection_id, MODE_AUTO_MEMORY)
        grants[host] = {"connection_id": grant.connection_id, "token": token}
    control.close()
    (work / "grants.json").write_text(json.dumps(grants), encoding="utf-8")
    (work / "seed_memories.json").write_text(json.dumps(seeds), encoding="utf-8")


# ------------------------------------------------------------------------------------------------------- MCP driver

class McpDriver:
    def __init__(self, work: Path, code: Path, host: str, seed: int, cycle: int) -> None:
        self.work, self.code, self.host, self.cycle = work, code, host, cycle
        self.rng = random.Random(seed)
        self.ledger = work / "ledger" / f"{host}.jsonl"
        grants = json.loads((work / "grants.json").read_text(encoding="utf-8"))
        self.connection_id, self.token = grants[host]["connection_id"], grants[host]["token"]
        self.database = work / "data" / "memories.sqlite3"
        self.mine: dict[str, str] = {}  # memory_id -> space it was last seen in (by this writer)
        for record in read_lines(self.ledger)[0]:
            if record.get("ack") and record.get("op") in ("create", "move"):
                self.mine[record["memory_id"]] = record.get("space") or "General"
        self.counter = 0

    def note(self, **record) -> None:
        # Owner 2026-12-18: each line carries how long the tool call before it took ("ms"), for the latency summary.
        timed = {"ms": self.last_ms} if getattr(self, "last_ms", None) is not None else {}
        self.last_ms = None
        append_line(self.ledger, {"at": now(), "cycle": self.cycle, "writer": self.host, **record, **timed})

    async def call(self, client, tool: str, **arguments) -> tuple[bool, object]:
        started = time.perf_counter()
        try:
            result = await asyncio.wait_for(client.call_tool(tool, arguments), timeout=90)
        finally:
            self.last_ms = round((time.perf_counter() - started) * 1000, 1)
        texts = [getattr(item, "text", "") for item in (result.content or [])]
        text = texts[0] if texts else ""
        try:
            body = json.loads(text)
        except ValueError:
            body = text
        return (not result.is_error), body

    async def one(self, client) -> None:
        self.counter += 1
        n, rng = self.counter, self.rng
        pick = rng.random()
        if pick < 0.03:
            name = rng.choice(SPACES)
            ok, body = await self.call(client, "bio_space_create", name=name,
                                       description=f"Synthetic {name.lower()} notes for the endurance run.")
            self.note(op="space_create", ack=ok and isinstance(body, dict) and body.get("status") == "created",
                      status=why(body), space=name)
            return
        if pick < 0.38 or not self.mine:
            space = rng.choice(("General",) + SPACES)
            unique = f"task number {n} by process {os.getpid()} in round {self.cycle} of {self.host}"
            ok, body = await self.call(
                client, "bio_memory_create", title=f"{self.host} note {self.cycle}-{n}",
                content=f"The user said they prefer {rng.choice(WORDS)} {rng.choice(THINGS)} for {unique}.",
                category=CATEGORY, confidence="high", evidence="user_stated", space=space)
            status = body.get("status") if isinstance(body, dict) else None
            if ok and status == "created":
                self.mine[body["memory_id"]] = body.get("space", space) if isinstance(body.get("space"), str) else space
                self.note(op="create", ack=True, memory_id=body["memory_id"], revision_id=body["revision_id"],
                          text=unique, space=space)
            else:
                self.note(op="create", ack=False, status=why(body), space=space)
            return
        memory_id = rng.choice(list(self.mine))
        space = self.mine[memory_id]
        if pick < 0.58:
            ok, body = await self.call(client, "bio_memory_read", memory_id=memory_id, space=space)
            if not (ok and isinstance(body, dict) and body.get("revision_id")):
                self.note(op="read", ack=False, memory_id=memory_id, status=str(body)[:160])
                return
            unique = f"change {n} by process {os.getpid()} in round {self.cycle} of {self.host}"
            ok, body2 = await self.call(
                client, "bio_memory_update", memory_id=memory_id, expected_revision_id=body["revision_id"],
                title=body.get("title") or "note", content=f"The user now prefers {rng.choice(WORDS)} "
                f"{rng.choice(THINGS)}, {unique}.", change_type="refinement", confidence="high",
                evidence="user_stated", space=space)
            status = body2.get("status") if isinstance(body2, dict) else None
            if ok and status == "updated":
                self.note(op="update", ack=True, memory_id=memory_id, revision_id=body2["revision_id"], text=unique)
            else:
                self.note(op="update", ack=False, memory_id=memory_id, status=why(body2))
            return
        if pick < 0.63:
            ok, body = await self.call(client, "bio_memory_read", memory_id=memory_id, space=space)
            if not (ok and isinstance(body, dict) and body.get("revision_id")):
                self.note(op="read", ack=False, memory_id=memory_id, status=str(body)[:160])
                return
            ok, body2 = await self.call(client, "bio_memory_retract", memory_id=memory_id,
                                        expected_revision_id=body["revision_id"], reason="The user asked.",
                                        space=space)
            status = body2.get("status") if isinstance(body2, dict) else None
            if ok and status == "retracted":
                self.mine.pop(memory_id, None)
                self.note(op="retract", ack=True, memory_id=memory_id, revision_id=body2["revision_id"])
            else:
                self.note(op="retract", ack=False, memory_id=memory_id, status=why(body2))
            return
        if pick < 0.75:
            ids = rng.sample(list(k for k, v in self.mine.items() if v == space), k=1)
            target = rng.choice([name for name in ("General",) + SPACES if name != space])
            ok, body = await self.call(client, "bio_memory_move", memory_ids=ids, to_space=target, space=space)
            moved = body.get("moved", []) if ok and isinstance(body, dict) else []
            for item in moved:
                self.mine[item["memory_id"]] = target
                self.note(op="move", ack=True, memory_id=item["memory_id"], move_id=item["move_id"], space=target)
            if not moved:
                self.note(op="move", ack=False, memory_id=ids[0], status=str(body)[:160])
            return
        if pick < 0.95:
            ok, body = await self.call(client, "bio_memory_search", query=f"{rng.choice(WORDS)} {rng.choice(THINGS)}",
                                       limit=10, space=rng.choice(("General",) + SPACES))
            self.note(op="search", ack=ok, status=None if ok else str(body)[:160])
            return
        ok, body = await self.call(client, rng.choice(("bio_memory_pending", "bio_space_list")))
        self.note(op="list", ack=ok, status=None if ok else str(body)[:160])

    async def run(self) -> None:
        from mcp import Client, StdioServerParameters, stdio_client

        env = child_env(self.work, self.code)
        env["BIO_CE_CONNECTION_TOKEN"] = self.token
        params = StdioServerParameters(command=python(), args=["-c", SERVER_SCRIPT, "mcp-stdio", "--db",
                                                               str(self.database), "--connection",
                                                               self.connection_id], env=env)
        errlog = open(self.work / "logs" / f"server-{self.host}.err", "a", encoding="utf-8")
        while not stopping(self.work):
            try:
                async with Client(stdio_client(params, errlog=errlog)) as client:
                    self.note(op="server_start", ack=True)
                    while not stopping(self.work):
                        try:
                            await self.one(client)
                        except (asyncio.TimeoutError, TimeoutError):
                            self.note(op="timeout", ack=False)
                        await asyncio.sleep(self.rng.uniform(0.02, 0.3))
            except BaseException as exc:  # noqa: BLE001 - the server was killed or the connection broke
                if isinstance(exc, KeyboardInterrupt):
                    raise
                self.note(op="server_lost", ack=False, status=f"{type(exc).__name__}: {str(exc)[:200]}")
                await asyncio.sleep(0.5)


# Owner 2026-12-18: the write calls whose time the summary reports (each ledger line carries its call's "ms").
WRITE_OPS = frozenset({"create", "update", "retract", "move", "space_create", "revert", "app_retract", "restore",
                       "flag", "clear_flag"})


def latency_summary(values: list[float]) -> dict:
    """Median, p95, maximum and how many took over one second (ms), for the summary."""
    if not values:
        return {"n": 0}
    ordered = sorted(values)
    return {"n": len(ordered), "median": ordered[len(ordered) // 2] if len(ordered) % 2 else
            round((ordered[len(ordered) // 2 - 1] + ordered[len(ordered) // 2]) / 2, 1),
            "p95": ordered[max(0, round(0.95 * len(ordered)) - 1)], "max": ordered[-1],
            "over_1s": sum(1 for value in ordered if value > 1000)}


def do_mcp(args) -> None:
    install_sandbox()
    asyncio.run(McpDriver(Path(args.work), Path(args.code), args.host, args.seed, args.cycle).run())


# ------------------------------------------------------------------------------------------------------- app driver

def do_app(args) -> None:
    install_sandbox()
    from bio_ce.control_store import ControlStore, control_database_for
    from bio_ce.core.models import MemoryNotFoundError
    from bio_ce.desktop import DesktopMemoryService

    work = Path(args.work)
    rng = random.Random(args.seed)
    ledger = work / "ledger" / "app.jsonl"
    database = work / "data" / "memories.sqlite3"

    last = {"ms": None}

    def note(**record) -> None:
        timed = {"ms": last["ms"]} if last["ms"] is not None else {}
        last["ms"] = None
        append_line(ledger, {"at": now(), "cycle": args.cycle, "writer": "app", **record, **timed})

    def timed(call, *call_args, **call_kwargs):
        """Owner 2026-12-18: how long one service call took, for the latency summary."""
        started = time.perf_counter()
        try:
            return call(*call_args, **call_kwargs)
        finally:
            last["ms"] = round((time.perf_counter() - started) * 1000, 1)

    service = DesktopMemoryService(database)
    control = ControlStore(control_database_for(database))
    retracted: list[str] = []
    try:
        while not stopping(work):
            pick = rng.random()
            try:
                if pick < 0.35:
                    found = timed(service.search, f"{rng.choice(WORDS)} {rng.choice(THINGS)}", limit=20)
                    note(op="search", ack=True, hits=len(found))
                elif pick < 0.5:
                    total = service.count()
                    rows = service.list(limit=50, offset=rng.randrange(0, max(1, total)))
                    note(op="list", ack=True, rows=len(rows))
                else:
                    rows = service.list(limit=50, offset=rng.randrange(0, max(1, service.count())))
                    if not rows:
                        note(op="idle", ack=True)
                    elif pick < 0.7:
                        current = rng.choice(rows)
                        history = service.history(current.memory_id)
                        older = [r for r in history if r.revision_id != current.revision_id
                                 and r.kind.value != "retraction"]
                        if older:
                            target = rng.choice(older)
                            revision = timed(service.revert_to, current.memory_id,
                                             expected_revision_id=current.revision_id,
                                             target_revision_id=target.revision_id)
                            note(op="revert", ack=True, memory_id=current.memory_id,
                                 revision_id=revision.revision_id)
                        else:
                            service.read(current.memory_id)
                            note(op="read", ack=True)
                    elif pick < 0.8:
                        current = rng.choice(rows)
                        revision = timed(service.retract, current, control=control)
                        retracted.append(current.memory_id)
                        note(op="app_retract", ack=True, memory_id=current.memory_id,
                             revision_id=revision.revision_id)
                    elif pick < 0.9 and retracted:
                        memory_id = retracted.pop(rng.randrange(len(retracted)))
                        revision = timed(service.restore_retracted, memory_id)
                        note(op="restore", ack=True, memory_id=memory_id, revision_id=revision.revision_id)
                    else:
                        current = rng.choice(rows)
                        if service.flag_of(control, current.memory_id):
                            timed(service.clear_flag, control, current.memory_id)
                            note(op="clear_flag", ack=True, memory_id=current.memory_id)
                        else:
                            timed(service.flag_wrong, control, current.memory_id)
                            note(op="flag", ack=True, memory_id=current.memory_id)
            except MemoryNotFoundError:
                note(op="not_found", ack=False)
            except Exception as exc:  # noqa: BLE001 - an explicit error to the caller; counted
                note(op="error", ack=False, status=f"{type(exc).__name__}: {str(exc)[:200]}")
            time.sleep(rng.uniform(0.02, 0.3))
    finally:
        service.close()
        control.close()


# ---------------------------------------------------------------------------------------------------------- checker

def connect_ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=30)


def do_check(args) -> None:
    install_sandbox()
    work = Path(args.work)
    database = work / "data" / "memories.sqlite3"
    control_path = work / "data" / "control.sqlite3"
    problems: list[str] = []
    report: dict = {"cycle": args.cycle, "at": now()}
    for path in (database, control_path):
        wal = Path(f"{path}-wal")
        size = wal.stat().st_size if wal.exists() else 0
        report[f"wal_{path.stem}"] = size
        if size > WAL_CAP:
            problems.append(f"{wal.name} is {size} bytes (cap {WAL_CAP})")
        with connect_ro(path) as connection:
            result = [row[0] for row in connection.execute("PRAGMA integrity_check")]
        report[f"integrity_{path.stem}"] = result[:3]
        if result != ["ok"]:
            problems.append(f"integrity_check {path.name}: {result[:5]}")
    acked, broken, ops = [], 0, {}
    for ledger in sorted((work / "ledger").glob("*.jsonl")):
        records, cut = read_lines(ledger)
        broken += cut
        for record in records:
            key = (record.get("op"), bool(record.get("ack")))
            ops[f"{key[0]}:{'ok' if key[1] else 'no'}"] = ops.get(f"{key[0]}:{'ok' if key[1] else 'no'}", 0) + 1
            if record.get("ack") and record.get("revision_id") or record.get("ack") and record.get("move_id"):
                acked.append(record)
    report["ledger_cut_lines"] = broken
    report["ops"] = ops
    with connect_ro(database) as connection:
        revisions = {row[0]: row[1:] for row in connection.execute(
            "SELECT revision_id, memory_id, kind, content, revision_number, previous_revision_id FROM revisions")}
        current = dict(connection.execute("SELECT memory_id, current_revision_id FROM memories"))
    with connect_ro(control_path) as connection:
        moves = {row[0]: row[1] for row in connection.execute("SELECT move_id, memory_id FROM space_moves")}
    missing = []
    for record in acked:
        if record.get("move_id"):
            if moves.get(record["move_id"]) != record["memory_id"]:
                missing.append(record)
            continue
        found = revisions.get(record["revision_id"])
        if found is None or found[0] != record["memory_id"]:
            missing.append(record)
        elif record["op"] in ("create", "update") and record.get("text") not in (found[2] or ""):
            missing.append({**record, "why": "text differs"})
        elif record["op"] in ("retract", "app_retract") and found[1] != "retraction":
            missing.append({**record, "why": "not a retraction"})
    report["acked_checked"] = len(acked)
    if missing:
        problems.append(f"{len(missing)} acknowledged writes not found; first: {missing[:3]}")
    by_memory: dict[str, list] = {}
    for revision_id, (memory_id, _kind, _content, number, previous) in revisions.items():
        by_memory.setdefault(memory_id, []).append((number, revision_id, previous))
    gaps = []
    for memory_id, items in by_memory.items():
        items.sort()
        numbers = [number for number, _rid, _prev in items]
        if numbers != list(range(1, len(items) + 1)):
            gaps.append((memory_id, "numbers", numbers[:10]))
            continue
        for index, (_number, revision_id, previous) in enumerate(items):
            want = items[index - 1][1] if index else None
            if previous != want:
                gaps.append((memory_id, "previous", revision_id))
                break
        if current.get(memory_id) != items[-1][1]:
            gaps.append((memory_id, "current", current.get(memory_id)))
    missing_rows = set(current) - set(by_memory)
    report["memories"] = len(current)
    report["revisions"] = len(revisions)
    if gaps or missing_rows:
        problems.append(f"revision chain problems: {gaps[:5]} memories without revisions: {list(missing_rows)[:5]}")
    report["problems"] = problems
    append_line(work / "checks.jsonl", report)
    print(json.dumps(report, ensure_ascii=False))
    sys.exit(1 if problems else 0)


def do_final(args) -> None:
    install_sandbox()
    from bio_ce.desktop import DesktopMemoryService

    work = Path(args.work)
    database = work / "data" / "memories.sqlite3"
    final = work / "final"
    final.mkdir(exist_ok=True)
    service = DesktopMemoryService(database)
    backup = service.create_backup(final / "backup.sqlite3")
    service.close()
    restored_db = final / "restored" / "data" / "memories.sqlite3"
    target = DesktopMemoryService(restored_db)
    outcome = target.restore_backup(backup)
    target.close()
    tables = ("memories", "revisions")
    differences = {}
    counts = {}
    for table in tables:
        order = "memory_id" if table == "memories" else "revision_id"
        with connect_ro(database) as a, connect_ro(restored_db) as b:
            left = a.execute(f"SELECT * FROM {table} ORDER BY {order}").fetchall()  # noqa: S608 - fixed names
            right = b.execute(f"SELECT * FROM {table} ORDER BY {order}").fetchall()  # noqa: S608
        counts[table] = (len(left), len(right))
        if left != right:
            differences[table] = sum(1 for x, y in zip(left, right) if x != y) + abs(len(left) - len(right))
    with connect_ro(restored_db) as connection:
        integrity = [row[0] for row in connection.execute("PRAGMA integrity_check")]
    report = {"at": now(), "backup": str(backup), "counts": counts, "differences": differences,
              "restored_integrity": integrity[:3], "pair": outcome.get("pair")}
    append_line(work / "final.jsonl", report)
    print(json.dumps(report, ensure_ascii=False))
    sys.exit(1 if differences or integrity != ["ok"] else 0)


# ----------------------------------------------------------------------------------------------------- orchestrator

class Orchestrator:
    def __init__(self, args) -> None:
        self.work, self.code = Path(args.work).resolve(), Path(args.code).resolve()
        self.seed, self.minutes, self.cycle_minutes = args.seed, args.minutes, args.cycle_minutes
        self.rng = random.Random(self.seed)
        self.log = self.work / "logs" / "orchestrator.log"
        self.stats = {"cycles": 0, "server_kills": 0, "writer_kills": 0, "checks": 0, "check_failures": 0,
                      "writer_exits": 0}

    def say(self, text: str) -> None:
        line = f"{now()} {text}"
        print(line, flush=True)
        with open(self.log, "a", encoding="utf-8") as stream:
            stream.write(line + "\n")

    def run_child(self, *words: str, timeout: float = 900) -> subprocess.CompletedProcess:
        return subprocess.run([python(), str(Path(__file__).resolve()), *words, "--work", str(self.work),
                               "--code", str(self.code)], env=child_env(self.work, self.code), capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=timeout, creationflags=_FLAGS,
                              cwd=str(self.work))

    def start_writer(self, role: str, cycle: int, restart: int) -> subprocess.Popen:
        seed = self.seed * 100_000 + cycle * 100 + restart * len(HOSTS) + (HOSTS + ("app",)).index(role)
        words = (["mcp", "--host", role] if role != "app" else ["app"]) + ["--seed", str(seed), "--cycle", str(cycle)]
        out = open(self.work / "logs" / f"writer-{role}.log", "a", encoding="utf-8")
        process = subprocess.Popen([python(), str(Path(__file__).resolve()), *words, "--work", str(self.work),
                                    "--code", str(self.code)], env=child_env(self.work, self.code), stdout=out,
                                   stderr=subprocess.STDOUT, creationflags=_FLAGS, cwd=str(self.work))
        self.say(f"cycle {cycle}: start {role} pid {process.pid} seed {seed}")
        return process

    def preserve(self, reason: str) -> None:
        evidence = self.work / "evidence"
        evidence.mkdir(exist_ok=True)
        for name in ("memories.sqlite3", "memories.sqlite3-wal", "memories.sqlite3-shm", "control.sqlite3",
                     "control.sqlite3-wal", "control.sqlite3-shm"):
            source = self.work / "data" / name
            if source.exists():
                shutil.copy2(source, evidence / name)
        (evidence / "REASON.txt").write_text(f"{now()} seed {self.seed}\n{reason}\n", encoding="utf-8")
        self.say(f"EVIDENCE kept in {evidence}")

    def run(self) -> int:
        deadline = time.time() + self.minutes * 60
        self.say(f"start: work {self.work} code {self.code} seed {self.seed} minutes {self.minutes} "
                 f"cycle {self.cycle_minutes}")
        done = self.run_child("setup")
        if done.returncode != 0:
            self.say(f"SETUP FAILED: {done.stdout[-2000:]} {done.stderr[-2000:]}")
            return 2
        cycle = 0
        while time.time() < deadline - 60:
            cycle += 1
            self.stats["cycles"] = cycle
            (self.work / "STOP").unlink(missing_ok=True)
            restarts = {role: 0 for role in HOSTS + ("app",)}
            writers = {role: self.start_writer(role, cycle, 0) for role in HOSTS + ("app",)}
            cycle_end = min(deadline, time.time() + self.cycle_minutes * 60)
            next_kill = time.time() + self.rng.uniform(20, 90)
            while time.time() < cycle_end:
                time.sleep(1)
                if shutil.disk_usage(self.work).free < 2 * 1024 ** 3:  # owner: stop under 2 GB free
                    self.say(f"cycle {cycle}: C: under 2 GB free; stopping (not a test failure)")
                    deadline = cycle_end = time.time()
                    break
                for role, process in list(writers.items()):
                    if process.poll() is not None:
                        self.stats["writer_exits"] += 1
                        self.say(f"cycle {cycle}: {role} ended by itself (exit {process.returncode}); restarting")
                        restarts[role] += 1
                        writers[role] = self.start_writer(role, cycle, restarts[role])
                if time.time() >= next_kill:
                    next_kill = time.time() + self.rng.uniform(20, 90)
                    role = self.rng.choice(HOSTS + ("app",))
                    process = writers[role]
                    if role != "app" and self.rng.random() < 0.6:
                        table = process_table()
                        servers = [pid for pid in descendants(process.pid)
                                   if table.get(pid, (0, ""))[1].lower().startswith("python")]
                        if servers:
                            victim = self.rng.choice(servers)
                            kill(victim)
                            self.stats["server_kills"] += 1
                            self.say(f"cycle {cycle}: KILL server pid {victim} of {role}")
                            continue
                    kill_tree(process.pid)
                    process.wait(timeout=30)
                    self.stats["writer_kills"] += 1
                    self.say(f"cycle {cycle}: KILL writer {role} pid {process.pid} (with its server)")
                    restarts[role] += 1
                    writers[role] = self.start_writer(role, cycle, restarts[role])
            (self.work / "STOP").write_text("stop", encoding="utf-8")
            for role, process in writers.items():
                try:
                    process.wait(timeout=180)
                except subprocess.TimeoutExpired:
                    self.say(f"cycle {cycle}: {role} did not stop in 180 s; killed")
                    kill_tree(process.pid)
            for role, process in writers.items():  # nothing of this cycle stays running
                for child in descendants(process.pid):
                    kill(child)
            check = self.run_child("check", "--cycle", str(cycle))
            self.stats["checks"] += 1
            self.say(f"cycle {cycle}: check exit {check.returncode} {check.stdout.strip()[-1500:]}")
            if check.returncode != 0:
                self.stats["check_failures"] += 1
                self.say(f"CHECK FAILED in cycle {cycle}; stopping. stderr: {check.stderr[-2000:]}")
                self.preserve(f"check failed in cycle {cycle}: {check.stdout[-3000:]} {check.stderr[-2000:]}")
                self.write_summary("FAILED")
                return 1
        final = self.run_child("final")
        self.say(f"final: exit {final.returncode} {final.stdout.strip()[-1500:]} {final.stderr[-1500:]}")
        if final.returncode != 0:
            self.preserve(f"final backup/restore compare failed: {final.stdout[-3000:]} {final.stderr[-2000:]}")
            self.write_summary("FAILED")
            return 1
        self.write_summary("PASSED")
        return 0

    def write_summary(self, verdict: str) -> None:
        ops: dict[str, int] = {}
        cut = 0
        latencies: dict[str, list[float]] = {}
        for ledger in sorted((self.work / "ledger").glob("*.jsonl")):
            records, broken = read_lines(ledger)
            cut += broken
            for record in records:
                key = f"{record.get('op')}:{'ok' if record.get('ack') else 'no'}"
                ops[key] = ops.get(key, 0) + 1
                if isinstance(record.get("ms"), (int, float)) and record.get("op") in WRITE_OPS:
                    latencies.setdefault(str(record["op"]), []).append(float(record["ms"]))
        latencies["all writes"] = [value for values in list(latencies.values()) for value in values]
        summary = {"verdict": verdict, "seed": self.seed, "minutes": self.minutes, **self.stats, "ops": ops,
                   "ledger_cut_lines": cut, "write_latency_ms": {op: latency_summary(values)
                                                                 for op, values in sorted(latencies.items())},
                   "finished": now()}
        (self.work / "SUMMARY.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
        self.say(f"SUMMARY {json.dumps(summary, ensure_ascii=False)}")


def do_orchestrate(args) -> int:
    work = Path(args.work).resolve()
    real_local = os.environ.get("BIO_CE_REAL_LOCALAPPDATA", "")
    allowed = Path(real_local, "Temp", "bt").resolve() if real_local else None
    if allowed is None or not str(work).lower().startswith(str(allowed).lower() + os.sep):
        print(f"STOP: the work folder {work} is not under {allowed}", flush=True)
        return 20
    if (work / "data").exists():
        print(f"STOP: {work / 'data'} exists already (a new run needs a new folder)", flush=True)
        return 21
    for name in ("data", "ledger", "logs", "sb"):
        (work / name).mkdir(parents=True, exist_ok=True)
    try:
        return Orchestrator(args).run()
    except Exception:  # noqa: BLE001 - written down; the evidence stays
        traceback.print_exc()
        return 3


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("orchestrate", "setup", "mcp", "app", "check", "final"))
    parser.add_argument("--work", required=True)
    parser.add_argument("--code", required=True)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--cycle", type=int, default=0)
    parser.add_argument("--host", choices=HOSTS)
    parser.add_argument("--minutes", type=float, default=240)
    parser.add_argument("--cycle-minutes", type=float, default=10)
    args = parser.parse_args()
    if args.mode == "orchestrate":
        return do_orchestrate(args)
    if args.mode == "setup":
        do_setup(Path(args.work))
        return 0
    {"mcp": do_mcp, "app": do_app, "check": do_check, "final": do_final}[args.mode](args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
