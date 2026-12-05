# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""bio_memory_list on 100,000 synthetic memories (manual run only; no CI job, not a pytest file).

v1.1 B: the list orders memories by the day their text last changed, worked out from the revisions' metadata in one
query. This builds a synthetic data folder in a scratch folder (100,000 memories in five spaces; 20,000 later text
changes; 2,000 undos back to the first text; some moves between spaces), then times the list tool through the MCP
server. The target is under one second; a slower result is reported, not fixed by a new index (that needs approval).

    python -I tests\\host_harness\\list_perf\\list_perf.py --out list-perf.json [--memories 100000]

Run it with this checkout's Python (.venv\\Scripts\\python.exe). It takes about five minutes to build the data.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import random
import shutil
import sys
import tempfile
import time
from unittest import mock

from bio_ce.authorship import ai_author, revert_author, with_author
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.mcp_server import create_mcp_server
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

GENERAL = MemoryScope("bio-ce-personal", "default")


def build(database: Path, memories: int, seed: int = 7) -> tuple[dict, ControlStore]:
    SQLiteMemoryStore(database).close()
    control = ControlStore(control_database_for(database))
    scopes = [GENERAL] + [control.create_space(f"Space {n}").curated for n in range(1, 5)]
    store = SQLiteMemoryStore(database)
    clock = {"t": datetime.now(timezone.utc) - timedelta(seconds=300 * (memories * 13 // 10 + 10))}

    def tick() -> str:
        clock["t"] += timedelta(seconds=300)
        return clock["t"].isoformat().replace("+00:00", "Z")

    def ai(kind: str = "fact") -> SourceProvenance:
        return with_author(SourceProvenance("ai-auto-memory", "codex", {"kind": kind}), ai_author("codex", "conn_x"))

    rng = random.Random(seed)
    started = time.perf_counter()
    added = []
    where: dict[str, MemoryScope] = {}
    with mock.patch("bio_ce.storage.sqlite_store.utc_now", side_effect=tick):
        for chunk in range(0, memories, 1000):
            entries = []
            for n in range(chunk, min(memories, chunk + 1000)):
                scope = scopes[rng.randrange(len(scopes))]
                entries.append((scope, f"Fact {n}", f"Synthetic fact {n} about topic {rng.randrange(9999)}.", ai()))
            for revision in store.add_many(entries):
                added.append(revision)
                where[revision.memory_id] = revision.scope
        changed = rng.sample(added, memories // 5)
        for revision in changed:
            store.revise(where[revision.memory_id], revision.memory_id, expected_revision_id=revision.revision_id,
                         title=revision.title, content=revision.content + " Changed.", recorded_at=tick(), source=ai())
        for revision in rng.sample(added, memories // 50):
            scope = where[revision.memory_id]
            current = store.read(scope, revision.memory_id)
            store.revise(scope, revision.memory_id, expected_revision_id=current.revision_id, title=revision.title,
                         content=revision.content, recorded_at=tick(),
                         source=with_author(SourceProvenance("user-undo", "bio-ce-desktop",
                                                             {"undo_of": current.revision_id}),
                                            revert_author(revision.revision_id)))
        movable = [r.memory_id for r in rng.sample(added, memories // 30) if where[r.memory_id] == scopes[1]]
        moved = store.move(scopes[1], scopes[2], movable)
    store.close()
    return {"memories": memories, "text_changes": memories // 5, "undos": memories // 50, "moved": moved,
            "build_seconds": round(time.perf_counter() - started, 1)}, control


def call(server, arguments: dict) -> tuple[float, dict]:
    async def go():
        return await server.call_tool("bio_memory_list", arguments)
    started = time.perf_counter()
    result = asyncio.run(go())
    seconds = time.perf_counter() - started
    content = getattr(result, "content", None) or (result[0] if isinstance(result, tuple) else result)
    return seconds, json.loads(" ".join(getattr(item, "text", "") for item in content))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True)
    parser.add_argument("--memories", type=int, default=100_000)
    options = parser.parse_args()
    folder = Path(tempfile.mkdtemp(prefix="bio-ce-list-perf-"))
    try:
        database = folder / "BIO-CE" / "data" / "memories.sqlite3"
        database.parent.mkdir(parents=True)
        made, control = build(database, options.memories)
        grant, token = control.create_grant("codex")
        control.close()
        server, close = create_mcp_server(database, connection_id=grant.connection_id, token=token)
        timings = {}
        try:
            for label, arguments in (("one space", {"space": "Space 1"}),
                                     ("every space", {}),
                                     ("every space, last 7 days", {"days": 7}),
                                     ("every space, 100 per page", {"limit": 100})):
                runs = []
                for _ in range(3):
                    seconds, answer = call(server, arguments)
                    runs.append(round(seconds, 3))
                timings[label] = {"seconds": runs, "best": min(runs), "total": answer["total"],
                                  "items": len(answer["items"])}
        finally:
            close()
        report = {"data": made, "timings": timings, "target_seconds": 1.0,
                  "over_target": [label for label, value in timings.items() if value["best"] > 1.0]}
        Path(options.out).write_text(json.dumps(report, indent=1), encoding="utf-8")
        print(json.dumps(report, indent=1))
        return 0
    finally:
        shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
