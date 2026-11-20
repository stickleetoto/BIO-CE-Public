# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""How long a capture candidate's card takes to work out with 100,000 memories (spare G, 2026-11-21). Measurement.

    python benchmarks/perf_capture_card.py [--memories 100000] [--candidates 200] [--json out.json]

A temporary folder with synthetic memories made like benchmarks/perf_10k.py (never the user's data), all in General,
plus 2,000 inbox items. For each candidate sentence (taken from the synthetic memories, half of them reworded so the
quick check can't decide) it times ``judge.card_view``: the search of the space and its inbox, reading the hits,
the topic overlap, and the quick check. Prints median, p95 and max in milliseconds.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import random
import statistics
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

from perf_10k import SOURCE, synthetic  # noqa: E402

from bio_ce.capture.judge import card_view  # noqa: E402
from bio_ce.control_store import ControlStore, control_database_for  # noqa: E402
from bio_ce.inbox import inbox_scope  # noqa: E402
from bio_ce.storage.sqlite_store import SQLiteMemoryStore  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--memories", type=int, default=100_000)
    parser.add_argument("--candidates", type=int, default=200)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)
    chance = random.Random(20261121)
    with tempfile.TemporaryDirectory(prefix="bio-ce-perf-card-") as folder:
        database = Path(folder) / "data" / "memories.sqlite3"
        store = SQLiteMemoryStore(database)
        control = ControlStore(control_database_for(database))
        space = control.spaces()[0]
        started = time.perf_counter()
        texts = []
        for index, (title, content) in enumerate(synthetic(args.memories, chance)):
            store.add(space.curated, title=title, content=content, source=SOURCE)
            if index % max(1, args.memories // (args.candidates * 2)) == 0:
                texts.append((title, content))
        for title, content in synthetic(2_000, random.Random(7)):
            store.add(inbox_scope(space.curated), title=title, content=content, source=SOURCE)
        built = time.perf_counter() - started
        times = []
        for title, content in chance.sample(texts, min(args.candidates, len(texts))):
            if chance.random() < 0.5:
                content = "Note: " + " ".join(reversed(content.split()))  # reworded: the quick check can't decide
            began = time.perf_counter()
            card_view(store, space, title, content)
            times.append((time.perf_counter() - began) * 1000)
        store.close()
        control.close()
    times.sort()
    result = {"memories": args.memories, "candidates": len(times), "build_seconds": round(built, 1),
              "median_ms": round(statistics.median(times), 2), "p95_ms": round(times[int(len(times) * 0.95) - 1], 2),
              "max_ms": round(times[-1], 2)}
    print(json.dumps(result))
    if args.json:
        args.json.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
