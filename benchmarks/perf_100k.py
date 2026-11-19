# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Baseline with 100,000 memories (day 2026-11-19, item I): search and opening the memory list. Measurement only.

    python benchmarks/perf_100k.py [--memories 100000] [--runs 5] [--json out.json]

Everything runs in a temporary folder with synthetic memories made like benchmarks/perf_10k.py (never the user's
data). Layout: General 80 %, a project space "Alpha" 15 %, Personal 5 % of the memories, plus 2,000 inbox items
and 500 retracted memories in General.

- search: ``SQLiteMemoryStore.search`` limit 10 (what ``bio_memory_search`` and the prompt hook call), 300 queries;
  ``DesktopMemoryService.search`` limit 50 (the app's search box), 100 queries.
- list open: what the memory hub reads when it opens (ui/hub/data.py): for each space the first 500 memories
  (``list`` + the engine's ``memory_view``), the inbox, the deleted list (500) and its count, then the
  suggestions and the review queue; the hub's ``counts()`` reads every state once and the shown state again.
- also: ``count``, ``memory_facts`` (the "created" sort), one prompt hook in process, a 100-line import preview,
  and opening the service with its inbox pass (what the app does at start).
"""

from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
import random
import statistics
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

from eval_dataset import queries as eval_queries  # noqa: E402
from perf_10k import SOURCE, _KO_ENDS, _KO_WORDS, synthetic  # noqa: E402

from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for  # noqa: E402
from bio_ce.desktop import DesktopMemoryService  # noqa: E402
from bio_ce.engine.community import memory_view  # noqa: E402
from bio_ce.host_hooks import HookRequest, _terms, run_hook  # noqa: E402
from bio_ce.importer import ImportPlanner, parse_text  # noqa: E402
from bio_ce.inbox import inbox_scope  # noqa: E402
from bio_ce.spaces import PERSONAL_SPACE  # noqa: E402
from bio_ce.storage.sqlite_store import SQLiteMemoryStore  # noqa: E402

PER_SPACE_LIMIT = 500  # ui/hub/data.py


def stats(values: list[float]) -> dict:
    ordered = sorted(values)

    def at(share: float) -> float:
        return round(ordered[min(len(ordered) - 1, round(share * (len(ordered) - 1)))] * 1000, 2)

    return {"n": len(values), "p50_ms": at(0.5), "p95_ms": at(0.95), "max_ms": round(ordered[-1] * 1000, 2)}


def timed(function, runs: int) -> dict:
    values = []
    for _ in range(runs):
        started = time.perf_counter()
        function()
        values.append(time.perf_counter() - started)
    return stats(values)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--memories", type=int, default=100_000)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--json")
    args = parser.parse_args()
    rng = random.Random(20261119)
    result: dict = {"memories": args.memories}
    with tempfile.TemporaryDirectory(prefix="bio-ce-perf100k-") as folder:
        database = Path(folder) / "data" / "memories.sqlite3"
        store = SQLiteMemoryStore(database)
        control = ControlStore(control_database_for(database))
        control.set_personal_enabled(True)
        general = control.spaces()[0]
        alpha = control.create_space("Alpha")
        spaces = (*control.spaces(), PERSONAL_SPACE)
        grant, token = control.create_grant("claude", mode=MODE_AUTO_MEMORY)
        rows = synthetic(args.memories, rng)
        cut_a, cut_b = int(len(rows) * 0.80), int(len(rows) * 0.95)
        started = time.perf_counter()
        for scope, part in ((general.curated, rows[:cut_a]), (alpha.curated, rows[cut_a:cut_b]),
                            (PERSONAL_SPACE.curated, rows[cut_b:])):
            for index in range(0, len(part), 2000):
                store.add_many([(scope, title[:512], content, SOURCE) for title, content in part[index:index + 2000]])
        inbox_rows = synthetic(2000, random.Random(7))
        added = store.add_many([(inbox_scope(general.curated), f"inbox {title}"[:512], content, SOURCE)
                                for title, content in inbox_rows])
        control.inbox_seen_many([revision.memory_id for revision in added], first_seen="2026-11-18T00:00:00Z")
        for revision in store.list_current(general.curated, limit=500, offset=1000):
            store.retract(general.curated, revision.memory_id, expected_revision_id=revision.revision_id,
                          source=SOURCE)
        store.checkpoint()
        result["load_seconds"] = round(time.perf_counter() - started, 1)
        result["database_mb"] = round(database.stat().st_size / 1e6, 1)
        control.close()
        store.close()

        started = time.perf_counter()
        service = DesktopMemoryService(database)
        control = ControlStore(control_database_for(database))
        service.run_inbox_expiry(control)
        result["startup_service_and_inbox_pass_ms"] = round((time.perf_counter() - started) * 1000, 1)

        texts = [(" ".join(_terms(query.text, limit=16)) if query.style == "prompt" else query.text)
                 for query in eval_queries()]
        searches = (texts * 3)[:300]
        for text in searches[:20]:
            service._store.search(general.curated, text, limit=10)
        values = []
        for text in searches:
            started = time.perf_counter()
            service._store.search(general.curated, text, limit=10)
            values.append(time.perf_counter() - started)
        result["search_store_limit10"] = stats(values)
        service.use_space(general.curated)
        values = []
        for text in searches[:100]:
            started = time.perf_counter()
            service.search(text, limit=50)
            values.append(time.perf_counter() - started)
        result["search_app_box_limit50"] = stats(values)

        def open_space(space):
            service.use_space(space.curated)
            [memory_view(revision) for revision in service.list(limit=PER_SPACE_LIMIT)]
            service.inbox()
            service.retracted_count()
            service.retracted(limit=PER_SPACE_LIMIT)

        def open_hub_all_spaces():
            for space in spaces:  # counts(): every state once ...
                open_space(space)
            service.curation(control, spaces).suggestions()
            control.reviews()
            for space in spaces:  # ... and the shown state (memories) again
                service.use_space(space.curated)
                [memory_view(revision) for revision in service.list(limit=PER_SPACE_LIMIT)]
            service.use_space(general.curated)

        open_hub_all_spaces()  # warm
        result["hub_open_all_spaces"] = timed(open_hub_all_spaces, args.runs)
        for name, space in (("general_80pct", general), ("alpha_15pct", alpha), ("personal_5pct", PERSONAL_SPACE)):
            result[f"list_first_500_{name}"] = timed(
                lambda space=space: (service.use_space(space.curated),
                                     [memory_view(r) for r in service.list(limit=PER_SPACE_LIMIT)]), args.runs)
        service.use_space(general.curated)
        result["count_general"] = timed(service.count, args.runs)
        result["memory_facts_general"] = timed(service.memory_facts, args.runs)
        result["inbox_2000_general"] = timed(service.inbox, args.runs)
        result["retracted_500_general"] = timed(lambda: service.retracted(limit=PER_SPACE_LIMIT), args.runs)

        prompts = [query.text for query in eval_queries() if query.style == "prompt"]
        values = []
        for index in range(30):
            payload = json.dumps({"prompt": prompts[index % len(prompts)], "cwd": "C:/work/bio"})
            started = time.perf_counter()
            run_hook(HookRequest("user-prompt", "claude", database, grant.connection_id, token), io.StringIO(payload),
                     io.StringIO())
            values.append(time.perf_counter() - started)
        result["hook_in_process_user_prompt"] = stats(values)

        picked = [rng.choice(rows)[1] if rng.random() < 0.3 else f"가져온 새 기억 {i}: {rng.choice(_KO_WORDS)} "
                  f"{rng.choice(_KO_WORDS)}{rng.choice(_KO_ENDS)}" for i in range(100)]
        text = "\n".join(f"[2025-0{1 + i % 9}-1{i % 10}] - {line}" for i, line in enumerate(picked))
        planner = ImportPlanner(service._store, spaces, profile=r"C:\Users\someone")
        result["import_preview_100_lines"] = timed(
            lambda: planner.preview(parse_text(text), source="chatgpt", destination=general.space_id),
            max(2, args.runs // 2))
        service.close()
        control.close()
    print(json.dumps(result, indent=1))
    if args.json:
        Path(args.json).write_text(json.dumps(result, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
