# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Import preview time with 10,000 memories and a 1,000-line file (day 2026-11-19, item C).

    python benchmarks/import_preview_batch.py [--memories 10000] [--lines 1000] [--runs 3]
        [--template DIR] [--dump states.json] [--profile] [--json out.json]

Synthetic data only, in a temporary folder (or a template folder given with --template, built once and copied for
each run, so "before" and "after" measure the same file). The memories and the import lines are made the same way
as benchmarks/perf_10k.py: 30 % of the lines repeat a stored memory, the rest are new Korean lines.

``--dump`` writes every line's result (state, matched memory, reasons): two versions must give the same file.
Uses only interfaces that v0.4.4 already had, so it runs on the code before the change too.
"""

from __future__ import annotations

import argparse
import cProfile
import io
import json
from pathlib import Path
import pstats
import random
import shutil
import statistics
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

from perf_10k import SOURCE, _KO_ENDS, _KO_WORDS, synthetic  # noqa: E402

from bio_ce.control_store import ControlStore, control_database_for  # noqa: E402
from bio_ce.importer import ImportPlanner, parse_text  # noqa: E402
from bio_ce.storage.sqlite_store import SQLiteMemoryStore  # noqa: E402


def build(folder: Path, count: int) -> list[str]:
    """A data folder with ``count`` memories in General; returns their texts (for the repeated lines)."""
    database = folder / "data" / "memories.sqlite3"
    store = SQLiteMemoryStore(database)
    control = ControlStore(control_database_for(database))
    general = control.spaces()[0]
    rows = synthetic(count, random.Random(20261119))
    store.add_many([(general.curated, title[:512], content, SOURCE) for title, content in rows])
    store.checkpoint()
    control.checkpoint()
    store.close()
    control.close()
    (folder / "texts.json").write_text(json.dumps([content for _title, content in rows], ensure_ascii=False),
                                       encoding="utf-8")
    return [content for _title, content in rows]


def import_text(texts: list[str], lines: int) -> str:
    rng = random.Random(1119)
    picked = [rng.choice(texts) if rng.random() < 0.3 else f"가져온 새 기억 {i}: {rng.choice(_KO_WORDS)} "
              f"{rng.choice(_KO_WORDS)}{rng.choice(_KO_ENDS)}" for i in range(lines)]
    return "\n".join(f"[2025-0{1 + i % 9}-1{i % 10}] - {line}" for i, line in enumerate(picked))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--memories", type=int, default=10_000)
    parser.add_argument("--lines", type=int, default=1_000)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--template")
    parser.add_argument("--dump")
    parser.add_argument("--profile", action="store_true")
    parser.add_argument("--json")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="bio-ce-preview-") as scratch:
        template = Path(args.template) if args.template else Path(scratch) / "template"
        if not (template / "texts.json").is_file():
            started = time.perf_counter()
            build(template, args.memories)
            print(f"built {args.memories} memories in {time.perf_counter() - started:.1f} s", file=sys.stderr)
        texts = json.loads((template / "texts.json").read_text(encoding="utf-8"))
        text = import_text(texts, args.lines)
        run_folder = Path(scratch) / "run"
        shutil.copytree(template, run_folder)
        database = run_folder / "data" / "memories.sqlite3"
        store = SQLiteMemoryStore(database)
        control = ControlStore(control_database_for(database))
        spaces = tuple(control.spaces())
        general = spaces[0]
        control.close()
        timings, preview = [], None
        for run in range(args.runs):
            planner = ImportPlanner(store, spaces, profile=r"C:\Users\someone")
            profiler = cProfile.Profile() if args.profile and run == args.runs - 1 else None
            started = time.perf_counter()
            if profiler is not None:
                profiler.enable()
            preview = planner.preview(parse_text(text), source="chatgpt", destination=general.space_id)
            if profiler is not None:
                profiler.disable()
            timings.append(time.perf_counter() - started)
            if profiler is not None:
                out = io.StringIO()
                pstats.Stats(profiler, stream=out).sort_stats("cumulative").print_stats(25)
                print(out.getvalue(), file=sys.stderr)
        store.close()
        result = {"memories": args.memories, "lines": args.lines, "runs": [round(t, 3) for t in timings],
                  "median_s": round(statistics.median(timings), 3),
                  "per_line_ms": round(statistics.median(timings) / args.lines * 1000, 2),
                  "summary": preview.summary() if preview is not None else None}
        print(json.dumps(result, ensure_ascii=False, indent=1))
        if args.json:
            Path(args.json).write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        if args.dump and preview is not None:
            rows = [{"key": item.key, "state": item.state, "checked": item.checked, "match_id": item.match_id,
                     "match_revision_id": item.match_revision_id, "match_title": item.match_title,
                     "reasons": list(item.reasons)} for item in preview.items]
            Path(args.dump).write_text(json.dumps(rows, ensure_ascii=False, indent=0), encoding="utf-8")


if __name__ == "__main__":
    main()
