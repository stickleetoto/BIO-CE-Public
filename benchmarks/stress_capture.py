# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Long run of the collection path with kills (owner spare B, 2026-11-21). Measurement and checks, synthetic data.

    python benchmarks/stress_capture.py [--minutes 10] [--json out.json]

In a temporary folder, side by side: one "app" worker (capture candidates: submit, approve, reject, expire), two
"MCP" workers (``AutoMemoryWriter.create`` in Collect mode, the inbox), and six Stop hook workers
(``stop_decision`` + ``record_stop_timing``). Every 0.3-1.5 s one worker is killed at random (the app one now and
then) and started again. Each worker logs what it finished only after it finished. At the end:

- both databases pass ``PRAGMA integrity_check``;
- every approved candidate has exactly one memory with its source (``capture:<id>``), no memory has a candidate
  source twice, a memory written for a candidate that is still pending is counted (the crash window; approving it
  again finishes it, see test_capture_candidates);
- a decided candidate keeps no title, text or quote;
- the hook's count and timing files are whole JSON;
- every inbox write a worker logged is in the inbox.
Prints a JSON summary; exit 1 when a check fails.
"""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
import json
import os
from pathlib import Path
import random
import sqlite3
import subprocess
import sys
import tempfile
import time

WORKER = r"""
import json, os, random, sys, time
from datetime import datetime, timezone
from pathlib import Path
from bio_ce.auto_memory import AutoMemoryWriter
from bio_ce.capture.judge import NEW, USER, Judgement
from bio_ce.capture.service import CaptureError, CaptureService
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import MemoryScope
from bio_ce.host_hooks import STOP, HookRequest, record_stop_timing, stop_decision
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
mode, database, log, connection, token, seed = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4], sys.argv[5], int(sys.argv[6])
rng = random.Random(seed)
def done(line):
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")
if mode == "hook":
    request = HookRequest(STOP, "claude", database, connection, token)
    while True:
        try:
            ask = stop_decision(request, {"session_id": f"s{rng.randrange(4)}", "stop_hook_active": False},
                                env={"BIO_CE_STOP_EXTRACT": "1"})
            record_stop_timing(database, ask, 1.0)
        except Exception as exc:
            done(f"hook-error {type(exc).__name__}")
elif mode == "mcp":
    control = ControlStore(control_database_for(database))
    writer = AutoMemoryWriter(database, control, scope=MemoryScope("bio-ce-personal", "default"), connection_id=connection)
    while True:
        title = f"Note {seed}-{rng.randrange(10**9)}"
        result = writer.create(title=title, content=f"The user keeps {title} about garden planning.", category="recurring_fact",
                               confidence="high", evidence="user_stated", reason="stress")
        if result.get("status") == "created":
            done(f"inbox {result['memory_id']}")
else:
    store = SQLiteMemoryStore(database)
    control = ControlStore(control_database_for(database))
    service = CaptureService(store, control, control.spaces())
    space = control.spaces()[0]
    while True:
        text = f"The user prefers stress topic {seed}-{rng.randrange(10**9)} for planning."
        candidate = service.submit(space, title="", content=text, rule_id="R4", host="claude-code", quote=text)
        if candidate is None or candidate.status not in ("pending", "held"):
            continue
        roll = rng.random()
        try:
            if roll < 0.5:
                service.approve(candidate.candidate_id, Judgement(NEW, USER, title="Stress", content=text))
                done(f"approved {candidate.candidate_id}")
            elif roll < 0.7:
                service.reject(candidate.candidate_id)
        except CaptureError:
            pass
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--minutes", type=float, default=10.0)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)
    from bio_ce.control_store import MODE_AUTO_MEMORY, SAVE_COLLECT, ControlStore, control_database_for
    from bio_ce.storage.sqlite_store import SQLiteMemoryStore

    chance = random.Random(20261121)
    folder = Path(tempfile.mkdtemp(prefix="bio-ce-stress-"))
    database = folder / "data" / "memories.sqlite3"
    SQLiteMemoryStore(database).close()
    with ControlStore(control_database_for(database)) as control:
        grant, token = control.create_grant("claude")
        control.set_mode(grant.connection_id, MODE_AUTO_MEMORY)
        control.set_connection_settings(grant.connection_id, save_mode=SAVE_COLLECT)
    script = folder / "worker.py"
    script.write_text(WORKER, encoding="utf-8")
    log = folder / "done.log"
    log.touch()
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    roles = ["app"] + ["mcp"] * 2 + ["hook"] * 6
    seeds = iter(range(1, 10**6))

    def start(role: str) -> subprocess.Popen:
        return subprocess.Popen([sys.executable, str(script), role, str(database), str(log), grant.connection_id, token,
                                 str(next(seeds))], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)

    workers = [(role, start(role)) for role in roles]
    kills = Counter()
    deadline = time.monotonic() + args.minutes * 60
    while time.monotonic() < deadline:
        time.sleep(chance.uniform(0.3, 1.5))
        index = chance.randrange(len(workers))
        role, process = workers[index]
        if role == "app" and chance.random() < 0.7:
            continue  # the app is killed less often than the servers and hooks
        process.kill()
        process.wait(timeout=30)
        kills[role] += 1
        workers[index] = (role, start(role))
    for _role, process in workers:
        process.kill()
        process.wait(timeout=30)

    problems: list[str] = []
    for path in (database, control_database_for(database)):
        with closing(sqlite3.connect(path)) as db:
            result = db.execute("PRAGMA integrity_check").fetchone()[0]
            if result != "ok":
                problems.append(f"{path.name}: integrity {result}")
    lines = log.read_text(encoding="utf-8").splitlines()
    approved_logged = {int(line.split()[1]) for line in lines if line.startswith("approved ")}
    inbox_logged = {line.split()[1] for line in lines if line.startswith("inbox ")}
    hook_errors = Counter(line.split()[1] for line in lines if line.startswith("hook-error"))
    with closing(sqlite3.connect(control_database_for(database))) as db:
        rows = db.execute("SELECT candidate_id, status, title, content, quote FROM capture_candidates").fetchall()
    statuses = Counter(row[1] for row in rows)
    leftover_text = [row[0] for row in rows if row[1] not in ("held", "pending") and (row[2] or row[3] or row[4])]
    if leftover_text:
        problems.append(f"decided candidates with text: {leftover_text[:5]}")
    with closing(sqlite3.connect(database)) as db:
        refs = Counter(ref for (ref,) in db.execute(
            "SELECT source_ref FROM revisions WHERE source_ref LIKE 'capture:%'"))
        inbox_ids = {memory_id for (memory_id,) in db.execute(
            "SELECT memory_id FROM memories WHERE namespace LIKE '%.inbox'")}
    twice = [ref for ref, count in refs.items() if count > 1]
    if twice:
        problems.append(f"a candidate written twice: {twice[:5]}")
    approved = {row[0] for row in rows if row[1] == "approved"}
    pending = {row[0] for row in rows if row[1] in ("held", "pending")}
    missing = [cid for cid in approved if refs.get(f"capture:{cid}", 0) != 1]
    if missing:
        problems.append(f"approved without its memory: {missing[:5]}")
    not_approved = [cid for cid in approved_logged if cid not in approved]
    if not_approved:
        problems.append(f"logged approved but not approved: {not_approved[:5]}")
    crash_window = [cid for cid in pending if refs.get(f"capture:{cid}")]
    lost_inbox = sorted(inbox_logged - inbox_ids)
    if lost_inbox:
        problems.append(f"logged inbox writes missing: {lost_inbox[:5]}")
    for path in (database.parent / "runtime" / "extract").glob("*.json"):
        try:
            json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            problems.append(f"half-written {path.name}")
    summary = {"minutes": args.minutes, "kills": dict(kills), "candidates": dict(statuses),
               "approved_logged": len(approved_logged), "inbox_logged": len(inbox_logged),
               "memories_from_candidates": sum(refs.values()), "pending_with_memory_crash_window": len(crash_window),
               "hook_errors": dict(hook_errors), "problems": problems, "folder": folder.name}
    print(json.dumps(summary, indent=2))
    if args.json:
        args.json.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
