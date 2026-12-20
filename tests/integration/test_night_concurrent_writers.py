# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Concurrent writers on one data folder: the app's service layer and two stdio MCP servers (night item 7).

One app writer (``DesktopMemoryService`` in its own process, no window) adds, edits and retracts memories while two
MCP server processes, each driven over the real stdio protocol (``initialize``, then ``tools/call`` with
``bio_memory_create``, ``bio_memory_update`` and ``bio_memory_retract``), write to the same ``memories.sqlite3`` and
``control.sqlite3``. Every write carries a unique marker and every outcome is logged. Afterwards:

- every write that reported success is in the database (a created or updated revision with its marker), or in the
  review queue it was routed to (an MCP retraction request), or retracted (an app delete);
- every write that was not stored returned an explicit error or a non-storing status to its caller;
- zero silent drops; ``PRAGMA integrity_check`` is ``ok`` for both database files.

The MCP connections use the default saving mode (curated) with Auto memory on, so a user-stated, high-confidence
create or refinement is stored directly and a retraction takes effect immediately unless a brake applies.

Auto memory allows 30 changes per connection per hour (``MAX_WRITES_PER_HOUR``). The contention runs lift that limit
inside the server child process only (a test-side patch of the writer's default, no product change), so hundreds of
writes per writer reach the database; ``test_rate_limit_is_an_explicit_error_under_contention`` runs the unpatched
server and checks the limit is reported, not dropped.

Default levels: 50 and 200 writes per writer. ``BIO_CE_NIGHT_CONCURRENCY`` (for example ``500`` or ``500,1000``)
adds bigger runs. ``BIO_CE_NIGHT_SUMMARY`` (a file path) receives a JSON summary per level.
Synthetic data in a temporary folder only.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from contextlib import closing
import json
import os
from pathlib import Path
import random
import sqlite3
import string
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid

from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryNotFoundError, MemoryScope
from bio_ce.mcp_server import TOKEN_ENVIRONMENT_VARIABLE
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

GENERAL = MemoryScope("bio-ce-personal", "default")  # the MCP default space and the desktop service's scope
_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# The base interpreter with this environment's packages (as in test_mcp_server_lifetime): no venv stub process
# between the test and the child, so a kill reaches the child itself.
PYTHON = getattr(sys, "_base_executable", sys.executable)
PYTHONPATH = os.pathsep.join(entry for entry in sys.path if entry)
REPO = Path(__file__).resolve().parents[2]
CALL_TIMEOUT = 90.0
LOCK_WORDS = ("locked", "busy", "storage is unavailable")

# The child processes install the test sandbox themselves (a fresh redirected environment and the guard against
# real user locations) before any BIO CE module is imported; the data folder is always passed explicitly.
_SERVER_UNLIMITED = (
    "import sys\n"
    "from tests import sandbox\n"
    "sandbox.install()\n"
    "from bio_ce.auto_memory import AutoMemoryWriter\n"
    "AutoMemoryWriter.__init__.__kwdefaults__['max_writes_per_hour'] = 10 ** 9\n"
    "from bio_ce.cli import main\n"
    "sys.exit(main(sys.argv[1:]))\n"
)
_SERVER_REAL = (
    "import sys\n"
    "from tests import sandbox\n"
    "sandbox.install()\n"
    "from bio_ce.cli import main\n"
    "sys.exit(main(sys.argv[1:]))\n"
)
_APP_WRITER = (
    "import sys\n"
    "from tests import sandbox\n"
    "sandbox.install()\n"
    "from tests.integration.test_night_concurrent_writers import app_writer_main\n"
    "sys.exit(app_writer_main(sys.argv[1:]))\n"
)


def _words(rng: random.Random, count: int = 8) -> str:
    """Random letter words: two memories never look alike to the duplicate check."""
    return " ".join("".join(rng.choice(string.ascii_lowercase) for _ in range(rng.randint(5, 9)))
                    for _ in range(count))


def _marker(tag: str, index: int) -> str:
    return f"nk{tag}{index:05d}x{uuid.uuid4().hex[:10]}"  # letters and digits only: one FTS token


def _choose(rng: random.Random, pool_size: int) -> str:
    roll = rng.random()
    if pool_size == 0 or roll < 0.6:
        return "create"
    return "update" if roll < 0.85 else "retract"


# App writer (child process) ---------------------------------------------------------------------------------------

def app_writer_main(argv: list[str]) -> int:
    """Adds, edits and retracts memories through ``DesktopMemoryService``; one JSON line per write."""
    database, count, seed, go_file, log_file, pace = (Path(argv[0]), int(argv[1]), int(argv[2]), Path(argv[3]),
                                                      Path(argv[4]), float(argv[5]))
    from bio_ce.desktop import DesktopMemoryService

    rng = random.Random(seed)
    service = DesktopMemoryService(database)  # opening the store writes (PRAGMA user_version): before any hold
    go_file.with_name(go_file.name + ".app-ready").write_text("ready", encoding="utf-8")
    pool: list = []  # current revisions this writer made
    deadline = time.monotonic() + 120
    while not go_file.exists():
        if time.monotonic() > deadline:
            return 4
        time.sleep(0.005)
    with log_file.open("w", encoding="utf-8") as log:
        for index in range(count):
            op = _choose(rng, len(pool))
            marker = _marker("a", index)
            entry = {"writer": "app", "index": index, "op": op, "marker": marker, "t": time.time()}
            start = time.perf_counter()
            try:
                if op == "create":
                    revision = service.add(title=f"App note {marker}", content=f"{marker} {_words(rng)}",
                                           source_ref="night-concurrency")
                    pool.append(revision)
                elif op == "update":
                    slot = rng.randrange(len(pool))
                    revision = service.revise(pool[slot], title=f"App edit {marker}",
                                              content=f"{marker} {_words(rng)}", source_ref="night-concurrency")
                    pool[slot] = revision
                else:
                    current = pool.pop(rng.randrange(len(pool)))
                    revision = service.retract(current)
                entry.update(ok=True, status={"create": "created", "update": "updated", "retract": "retracted"}[op],
                             memory_id=revision.memory_id, revision_id=revision.revision_id)
            except Exception as exc:  # noqa: BLE001 - every outcome is logged, never swallowed
                entry.update(ok=False, error=f"{type(exc).__name__}: {exc}")
            entry["ms"] = (time.perf_counter() - start) * 1000
            log.write(json.dumps(entry) + "\n")
            log.flush()
            if pace:
                time.sleep(rng.uniform(0, 2 * pace))
    service.close()
    return 0


# MCP writer (client in the test process, server in a child process) -----------------------------------------------

async def _mcp_writer(tag: str, params, count: int, seed: int, errlog, ready: asyncio.Event,
                      go: asyncio.Event, operations: tuple[str, ...] | None = None) -> list[dict]:
    from mcp import Client, stdio_client

    rng = random.Random(seed)
    log: list[dict] = []
    pool: list[list[str]] = []  # [memory_id, revision_id] this writer created and may still change
    async with Client(stdio_client(params, errlog=errlog)) as client:
        ready.set()
        await go.wait()
        for index in range(count):
            op = _choose(rng, len(pool)) if operations is None else operations[index]
            marker = _marker(tag, index)
            entry: dict = {"writer": f"mcp-{tag}", "index": index, "op": op, "marker": marker, "t": time.time()}
            if op == "create":
                tool = "bio_memory_create"
                arguments = {"title": f"Host note {marker}", "content": f"{marker} {_words(rng)}",
                             "category": "preference", "confidence": "high", "evidence": "user_stated",
                             "reason": "night concurrency test",
                             "space": "General"}  # rule change, v0.5 V4b (M10): create names its space
            elif op == "update":
                slot = rng.randrange(len(pool))
                entry["memory_id"] = pool[slot][0]
                tool = "bio_memory_update"
                arguments = {"memory_id": pool[slot][0], "expected_revision_id": pool[slot][1],
                             "title": f"Host edit {marker}", "content": f"{marker} {_words(rng)}",
                             "change_type": "refinement", "confidence": "high", "evidence": "user_stated",
                             "reason": "night concurrency test"}
            else:
                slot = rng.randrange(len(pool))
                memory_id, revision_id = pool.pop(slot)
                entry["memory_id"] = memory_id
                tool = "bio_memory_retract"
                arguments = {"memory_id": memory_id, "expected_revision_id": revision_id,
                             "reason": f"night concurrency test {marker}"}
            start = time.perf_counter()
            try:
                result = await asyncio.wait_for(client.call_tool(tool, arguments), timeout=CALL_TIMEOUT)
            except Exception as exc:  # noqa: BLE001 - a transport failure is an explicit error too
                entry.update(ok=False, error=f"transport {type(exc).__name__}: {exc}")
            else:
                if result.is_error:
                    entry.update(ok=False, error=" ".join(getattr(part, "text", str(part))
                                                          for part in result.content))
                else:
                    data = result.structured_content or {}
                    status = data.get("status")
                    # Rule change, v0.5 V1 (owner 2026-11-24): an MCP retraction happens at once ("retracted");
                    # a brake refusal ("refused") is an explicit answer that changes nothing.
                    entry.update(ok=status in ("created", "updated", "queued_for_review", "retracted"), status=status,
                                 code=data.get("code"),
                                 memory_id=data.get("memory_id", entry.get("memory_id")),
                                 revision_id=data.get("revision_id"), review_id=data.get("review_id"),
                                 reasons=data.get("reasons"))
                    if status == "created":
                        pool.append([data["memory_id"], data["revision_id"]])
                    elif status == "updated":
                        pool[slot][1] = data["revision_id"]
            entry["ms"] = (time.perf_counter() - start) * 1000
            log.append(entry)
    return log


# Checks ------------------------------------------------------------------------------------------------------------

def _revisions(store: SQLiteMemoryStore, memory_id: str):
    try:
        return store.history(GENERAL, memory_id)
    except MemoryNotFoundError:
        try:
            return store.retracted_history(GENERAL, memory_id)
        except (MemoryNotFoundError, ValueError):
            return ()


def _percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(fraction * (len(ordered) - 1))))]


def _hold_write_lock(path: Path, seconds: float) -> threading.Thread:
    """Take the write lock on ``path`` now; a thread releases it after ``seconds``."""
    connection = sqlite3.connect(str(path), timeout=30, isolation_level=None, check_same_thread=False)
    connection.execute("BEGIN IMMEDIATE")

    def release() -> None:
        time.sleep(seconds)
        connection.execute("ROLLBACK")
        connection.close()

    thread = threading.Thread(target=release, name="night-lock-holder", daemon=True)
    thread.start()
    return thread


def _integrity(path: Path) -> str:
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=30)) as connection:
        return ";".join(str(row[0]) for row in connection.execute("PRAGMA integrity_check").fetchall())


class ConcurrentWritersTests(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory(prefix="bio-ce-night-cw-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.database = self.root / "data" / "memories.sqlite3"
        store = SQLiteMemoryStore(self.database)  # creates the data folder and the schema
        store.close()
        self.control_path = control_database_for(self.database)
        control = ControlStore(self.control_path)
        try:
            self.connections = []
            for host in ("codex", "claude"):
                grant, token = control.create_grant(host)
                control.set_mode(grant.connection_id, MODE_AUTO_MEMORY)
                self.connections.append((grant.connection_id, token))
        finally:
            control.close()
        self.processes: list[subprocess.Popen] = []
        self.addCleanup(self._stop_processes)

    def _stop_processes(self) -> None:
        for process in self.processes:  # only processes this test started
            if process.poll() is None:
                process.kill()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass

    def _server_params(self, connection_id: str, token: str, code: str):
        from mcp import StdioServerParameters

        env = dict(os.environ, PYTHONPATH=PYTHONPATH)
        env[TOKEN_ENVIRONMENT_VARIABLE] = token
        return StdioServerParameters(
            command=PYTHON,
            args=["-c", code, "mcp-stdio", "--db", str(self.database), "--connection", connection_id],
            env=env, cwd=str(REPO))

    def _start_app_writer(self, count: int, seed: int, go_file: Path, log_file: Path, pace: float):
        env = dict(os.environ, PYTHONPATH=PYTHONPATH)
        env.pop(TOKEN_ENVIRONMENT_VARIABLE, None)
        process = subprocess.Popen(
            [PYTHON, "-c", _APP_WRITER, str(self.database), str(count), str(seed), str(go_file), str(log_file),
             str(pace)],
            cwd=str(REPO), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=_FLAGS)
        self.processes.append(process)
        return process

    def _run(self, count: int, *, server_code: str = _SERVER_UNLIMITED, app_pace: float = 0.02,
             hold: tuple[Path, float] | None = None, mcp_operations: tuple[str, ...] | None = None) -> dict:
        """``hold``: a fifth connection takes the write lock on that file (BEGIN IMMEDIATE) just before the writers
        start and keeps it for that many seconds, longer than ``busy_timeout``."""
        go_file = self.root / "go"
        holder: list[threading.Thread] = []
        app_log = self.root / "app-writer.jsonl"
        seed = random.SystemRandom().randrange(1 << 30)
        app = self._start_app_writer(count, seed, go_file, app_log, app_pace)
        errlogs = [tempfile.TemporaryFile(mode="w+t", encoding="utf-8") for _ in self.connections]

        async def scenario():
            ready = [asyncio.Event() for _ in self.connections]
            go = asyncio.Event()
            tasks = [asyncio.create_task(_mcp_writer(tag, self._server_params(cid, token, server_code), count,
                                                     seed + 1 + number, errlog, ready[number], go, mcp_operations))
                     for number, (tag, (cid, token), errlog) in enumerate(zip("cd", self.connections, errlogs))]
            await asyncio.wait_for(asyncio.gather(*(event.wait() for event in ready)), timeout=60)
            app_ready = go_file.with_name(go_file.name + ".app-ready")
            deadline = time.monotonic() + 60
            while not app_ready.exists() and app.poll() is None and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            if hold is not None:
                holder.append(_hold_write_lock(*hold))
            go_file.write_text("go", encoding="utf-8")
            go.set()
            return await asyncio.gather(*tasks)

        started = time.monotonic()
        try:
            mcp_logs = asyncio.run(scenario())
            try:
                _out, err = app.communicate(timeout=300)
            except subprocess.TimeoutExpired:
                app.kill()
                _out, err = app.communicate()
            elapsed = time.monotonic() - started
            server_stderr = []
            for errlog in errlogs:
                errlog.seek(0)
                server_stderr.append(errlog.read()[-2000:])
        finally:
            for errlog in errlogs:
                errlog.close()
            for thread in holder:
                thread.join(timeout=60)
        self.assertEqual(app.returncode, 0, err.decode("utf-8", "replace")[-2000:])
        app_entries = [json.loads(line) for line in app_log.read_text(encoding="utf-8").splitlines() if line]
        self.assertEqual(len(app_entries), count)
        for log in mcp_logs:
            self.assertEqual(len(log), count)
        return self._verify(count, app_entries, mcp_logs, elapsed, server_stderr)

    def _verify(self, count: int, app_entries: list[dict], mcp_logs: list[list[dict]], elapsed: float,
                server_stderr: list[str]) -> dict:
        everything = app_entries + [entry for log in mcp_logs for entry in log]
        store = SQLiteMemoryStore(self.database, read_only=True)
        control = ControlStore(self.control_path)
        try:
            settings = {
                "memories_busy_timeout_ms": int(store._connection.execute("PRAGMA busy_timeout").fetchone()[0]),
                "control_busy_timeout_ms": int(control._connection.execute("PRAGMA busy_timeout").fetchone()[0])}
            with closing(sqlite3.connect(f"{self.database.as_uri()}?mode=ro", uri=True)) as raw:
                settings["memories_journal_mode"] = raw.execute("PRAGMA journal_mode").fetchone()[0]
            with closing(sqlite3.connect(f"{self.control_path.as_uri()}?mode=ro", uri=True)) as raw:
                settings["control_journal_mode"] = raw.execute("PRAGMA journal_mode").fetchone()[0]
            # Every marker that reached the database, by revision content.
            with closing(sqlite3.connect(f"{self.database.as_uri()}?mode=ro", uri=True)) as raw:
                stored_text = "\n".join(str(row[0]) for row in raw.execute(
                    "SELECT COALESCE(title, '') || ' ' || COALESCE(content, '') FROM revisions").fetchall())
            reviews = {item.review_id: item for item in control.reviews(status=None, limit=100000)}
            silent: list[dict] = []
            error_but_stored: list[dict] = []
            for entry in everything:
                marker = entry["marker"]
                if not entry.get("ok"):
                    if entry["op"] in ("create", "update") and marker in stored_text:
                        error_but_stored.append(entry)
                    continue
                status = entry.get("status")
                if status in ("created", "updated"):
                    found = [revision for revision in _revisions(store, entry["memory_id"])
                             if revision.revision_id == entry["revision_id"] and marker in (revision.content or "")]
                    if not found:
                        silent.append(entry)
                elif status == "queued_for_review":
                    item = reviews.get(entry.get("review_id"))
                    if item is None or item.kind != "retract" or item.memory_id != entry["memory_id"] \
                            or item.status != "pending":
                        silent.append(entry)
                elif status == "retracted":
                    try:
                        store.read(GENERAL, entry["memory_id"])
                        silent.append(entry)  # still current: the delete did not hold
                    except MemoryNotFoundError:
                        history = _revisions(store, entry["memory_id"])
                        if not history or history[-1].revision_id != entry["revision_id"]:
                            silent.append(entry)
                else:
                    silent.append(entry)
            # The search index finds every successful MCP or app create that is still current.
            unsearchable = []
            for entry in everything:
                if entry.get("status") != "created":
                    continue
                try:
                    current = store.read(GENERAL, entry["memory_id"])
                except MemoryNotFoundError:
                    continue
                if current.revision_id != entry["revision_id"]:
                    continue
                hits = store.search(GENERAL, entry["marker"], limit=5)
                if entry["memory_id"] not in {hit.memory_id for hit in hits}:
                    unsearchable.append(entry)
        finally:
            store.close()
            control.close()
        integrity = {"memories": _integrity(self.database), "control": _integrity(self.control_path)}

        summary: dict = {"writes_per_writer": count, "elapsed_s": round(elapsed, 1), "settings": settings,
                         "integrity": integrity, "silent_drops": len(silent), "error_but_stored": len(error_but_stored),
                         "unsearchable_creates": len(unsearchable), "writers": {}}
        for name, entries in [("app", app_entries)] + [(log[0]["writer"], log) for log in mcp_logs]:
            latencies = [entry["ms"] for entry in entries]
            errors = Counter(entry["error"][:160] for entry in entries if "error" in entry)
            summary["writers"][name] = {
                "ops": dict(Counter(entry["op"] for entry in entries)),
                "successes": sum(1 for entry in entries if entry.get("ok")),
                "statuses": dict(Counter(entry.get("status") for entry in entries if "status" in entry)),
                "refusals": [(e["index"], e["code"]) for e in entries if e.get("status") == "refused"],
                "explicit_errors": dict(errors),
                "lock_errors": sum(n for text, n in errors.items() if any(w in text.lower() for w in LOCK_WORDS)),
                "max_ms": round(max(latencies), 1), "p95_ms": round(_percentile(latencies, 0.95), 1),
                "median_ms": round(_percentile(latencies, 0.5), 1),
                "window": [round(min(e["t"] for e in entries), 3), round(max(e["t"] for e in entries), 3)],
            }
        windows = [writer["window"] for writer in summary["writers"].values()]
        summary["overlap_s"] = round(min(w[1] for w in windows) - max(w[0] for w in windows), 2)
        summary["silent_examples"] = silent[:5]
        summary["error_but_stored_examples"] = error_but_stored[:5]
        summary["server_stderr_tail"] = [text[-1500:] for text in server_stderr]
        target = os.environ.get("BIO_CE_NIGHT_SUMMARY")
        if target:
            with open(target, "a", encoding="utf-8") as stream:
                stream.write(json.dumps({"test": self.id(), **summary}) + "\n")

        self.assertEqual(integrity, {"memories": "ok", "control": "ok"})
        self.assertEqual(settings["memories_journal_mode"], "wal")
        self.assertEqual(settings["control_journal_mode"], "wal")
        self.assertGreater(settings["memories_busy_timeout_ms"], 0)
        self.assertEqual(silent, [], "a write reported success but is not stored where it was routed")
        self.assertEqual(unsearchable, [], "a stored memory is missing from the search index")
        self.assertGreater(summary["overlap_s"], 0, "the writers did not run at the same time")
        return summary

    def _check_contention(self, count: int) -> dict:
        summary = self._run(count)
        for name, writer in summary["writers"].items():
            # Each writer actually wrote: most writes succeed at these levels.
            self.assertGreater(writer["successes"], count // 2, (name, writer))
        return summary

    def test_50_writes_per_writer(self):
        self._check_contention(50)

    def test_200_writes_per_writer(self):
        self._check_contention(200)

    def test_bigger_runs_from_the_environment(self):
        levels = [int(part) for part in os.environ.get("BIO_CE_NIGHT_CONCURRENCY", "").split(",") if part.strip()]
        if not levels:
            self.skipTest("set BIO_CE_NIGHT_CONCURRENCY (for example 500) for a bigger run")
        for level in levels:
            with self.subTest(level=level):
                self.setUp_again()
                self._check_contention(level)

    def setUp_again(self) -> None:
        """A fresh data folder for the next level in the same test."""
        self._stop_processes()
        self.setUp()

    def _check_held_lock(self, path: Path, seconds: float = 11.0) -> dict:
        summary = self._run(20, hold=(path, seconds))
        lock_errors = sum(writer["lock_errors"] for writer in summary["writers"].values())
        # Writers that waited past busy_timeout got an explicit error; nothing was reported stored and then lost
        # (checked in _verify). The ones that waited less went through.
        self.assertGreater(lock_errors, 0, summary["writers"])
        for name, writer in summary["writers"].items():
            self.assertGreater(writer["max_ms"], 4000, (name, writer))  # it waited for the lock
            self.assertGreater(writer["successes"], 0, (name, writer))
        return summary

    def test_a_write_lock_held_past_busy_timeout_on_the_memories_file_gives_explicit_errors(self):
        self._check_held_lock(self.database)

    def test_a_write_lock_held_past_busy_timeout_on_the_control_file_gives_explicit_errors(self):
        summary = self._run(20, hold=(self.control_path, 11.0))
        mcp_lock_errors = sum(summary["writers"][name]["lock_errors"] for name in ("mcp-c", "mcp-d"))
        self.assertGreater(mcp_lock_errors, 0, summary["writers"])
        # The app writer does not need the control file for add, edit and retract of memories without kept
        # originals, so it is not held up.
        self.assertEqual(summary["writers"]["app"]["successes"], 20, summary["writers"]["app"])

    # NIGHT 2026-11-19 FALSE ERROR REPRO: not a data loss (the memory is kept), the opposite: bio_memory_create
    # answers "Memory storage is unavailable; nothing was changed." although the memory was stored. AutoMemoryWriter
    # commits the memory (store.add) before it writes the audit entry (control.record); when control.sqlite3 stays
    # write-locked longer than busy_timeout (5 s), the audit write fails, the server turns the sqlite3 error into
    # that message, and the stored memory has no audit entry. Steps: Auto memory on (curated), another connection
    # holds BEGIN IMMEDIATE on control.sqlite3 for 7 s, one create over stdio. Expected by this test: an error means
    # the marker is not in memories.sqlite3. Not fixed here (tests only); see the night report.
    # DAY 2026-11-19 item A: fixed. The writer takes the control write lock (ControlStore.held_write) before the
    # memories write, so this now passes; expectedFailure removed.
    def test_an_error_that_says_nothing_was_changed_means_nothing_was_stored(self):
        from mcp import Client, stdio_client

        connection_id, token = self.connections[0]
        params = self._server_params(connection_id, token, _SERVER_REAL)
        marker = _marker("f", 0)
        errlog = tempfile.TemporaryFile(mode="w+t", encoding="utf-8")
        self.addCleanup(errlog.close)
        holder: list[threading.Thread] = []

        async def scenario():
            async with Client(stdio_client(params, errlog=errlog)) as client:
                await client.call_tool("bio_memory_search", {"query": "anything"})
                holder.append(_hold_write_lock(self.control_path, 7.0))
                return await asyncio.wait_for(client.call_tool("bio_memory_create", {
                    "title": f"Host note {marker}", "content": f"{marker} {_words(random.Random(7))}",
                    "category": "preference", "confidence": "high", "evidence": "user_stated",
                    "space": "General"}), timeout=CALL_TIMEOUT)  # rule change, V4b (M10)

        result = asyncio.run(scenario())
        for thread in holder:
            thread.join(timeout=30)
        self.assertTrue(result.is_error, result)
        self.assertIn("nothing was changed", " ".join(getattr(part, "text", "") for part in result.content))
        with closing(sqlite3.connect(f"{self.database.as_uri()}?mode=ro", uri=True)) as raw:
            stored = raw.execute("SELECT COUNT(*) FROM revisions WHERE content LIKE ?", (f"{marker}%",)).fetchone()[0]
        self.assertEqual(stored, 0, "the error said nothing was changed, but the memory was stored")

    def test_rate_limit_is_an_explicit_error_under_contention(self):
        """Each connection may change 30 memories and must see a rate refusal for every subsequent write."""
        # More than three retractions would engage a different brake before the hourly cap.
        first = ("create", "create", "update", "retract") * 3 + ("create", "update") * 9
        requests = first + ("create", "update") * 5
        count = len(requests)
        summary = self._run(count, server_code=_SERVER_REAL, mcp_operations=requests)
        self.assertEqual(summary["error_but_stored"], 0, summary)
        for name in ("mcp-c", "mcp-d"):
            writer = summary["writers"][name]
            # mcp 2.x shows the AI only "Error executing tool <name>" for an unexpected exception and logs the rest
            # on the server's stderr: put that in the message (2026-12-03: one such error, cause not visible).
            seen = {"writer": writer, "server_stderr_tail": summary.get("server_stderr_tail")}
            self.assertEqual(writer["successes"], 30, seen)
            self.assertEqual(writer["statuses"].get("refused", 0), count - 30, seen)
            self.assertEqual(writer["refusals"], [(i, "rate_limited") for i in range(30, 40)], seen)
            self.assertEqual(writer["explicit_errors"], {}, seen)
        self.assertEqual(summary["writers"]["app"]["successes"], count, summary["writers"]["app"])

    def test_retraction_brake_can_prevent_reaching_the_hourly_limit(self):
        """With 14 retractions in 40 attempts only 29 changes are possible, even without contention."""
        requests = ("create", "retract") * 14 + ("create",) * 8 + ("update",) * 4
        summary = self._run(len(requests), server_code=_SERVER_REAL, mcp_operations=requests)
        self.assertEqual(summary["error_but_stored"], 0, summary)
        for name in ("mcp-c", "mcp-d"):
            writer = summary["writers"][name]
            self.assertEqual(writer["successes"], 29, writer)
            self.assertEqual(writer["statuses"], {"created": 22, "updated": 4, "retracted": 3, "refused": 11})
            self.assertEqual(writer["refusals"], [(i, "brake") for i in range(7, 28, 2)], writer)
            self.assertEqual(writer["explicit_errors"], {}, writer)
        self.assertEqual(summary["writers"]["app"]["successes"], len(requests), summary["writers"]["app"])


if __name__ == "__main__":
    unittest.main()
