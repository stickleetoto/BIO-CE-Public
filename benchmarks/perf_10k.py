# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Latency with 10,000 memories (night 2026-11-19): search, the import preview, and one hook call, p50 and p95.

    python benchmarks/perf_10k.py [--memories 10000] [--json out.json]

Everything runs in a temporary folder with synthetic memories (never the user's data). Run it with the source of
the version you want to measure first on PYTHONPATH; the script uses only interfaces that v0.4.4 already had.

- search: ``SQLiteMemoryStore.search`` (what ``bio_memory_search`` calls), limit 10, 300 queries from the evaluation
  set (Korean and English, messages and keywords).
- hook in process: ``run_hook`` for user-prompt and session-start, as the hook process does it after start-up
  (opens the control file and the store, authenticates, searches, prints).
- hook as a process: ``python -m bio_ce hook user-prompt …``, what a host waits for, Python start-up included.
- import preview: ``ImportPlanner.preview`` for files of 100 and 500 lines into General.
"""

from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
import random
import statistics
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

from eval_dataset import memories as eval_memories, queries as eval_queries  # noqa: E402

from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for  # noqa: E402
from bio_ce.core.models import SourceProvenance  # noqa: E402
from bio_ce.host_hooks import HookRequest, _terms, run_hook  # noqa: E402
from bio_ce.importer import ImportPlanner, parse_text  # noqa: E402
from bio_ce.storage.sqlite_store import SQLiteMemoryStore  # noqa: E402

SOURCE = SourceProvenance("fixture", "perf:synthetic")
_KO_WORDS = ("회의", "자전거", "커피", "보고서", "배포", "테마", "답변", "여행", "예산", "고양이", "점심", "운동", "독서",
             "음악", "단축키", "백업", "시험", "프로젝트", "마감", "일정", "검토", "정리", "기록", "설정", "화면")
_KO_ENDS = ("를 선호한다.", "는 매주 금요일에 한다.", "를 자주 쓴다.", " 건을 이야기했다.", "에 대해 메모했다.", " 좋아해",
            " 매일 해", "는 다음 달에 끝난다.")
_EN_WORDS = ("meeting", "bike", "coffee", "report", "deploy", "theme", "answer", "travel", "budget", "cat", "lunch",
             "gym", "reading", "music", "shortcut", "backup", "test", "project", "deadline", "schedule", "review")
_EN_ENDS = (" is preferred.", " happens every Friday.", " notes were taken.", " was discussed with the team.",
            " ships next month.", " runs every morning.")


def synthetic(count: int, rng: random.Random) -> list[tuple[str, str]]:
    rows = [(memory.title, memory.content) for memory in eval_memories()]
    while len(rows) < count:
        if rng.random() < 0.6:
            words = rng.sample(_KO_WORDS, 3)
            text = f"사용자는 {words[0]} {words[1]} {words[2]}{rng.choice(_KO_ENDS)} ({len(rows)})"
        else:
            words = rng.sample(_EN_WORDS, 3)
            text = f"The {words[0]} {words[1]} {words[2]}{rng.choice(_EN_ENDS)} ({len(rows)})"
        rows.append((text if rng.random() < 0.5 else " ".join(words), text))
    return rows[:count]


def stats(values: list[float]) -> dict:
    ordered = sorted(values)

    def at(share: float) -> float:
        return round(ordered[min(len(ordered) - 1, round(share * (len(ordered) - 1)))] * 1000, 2)

    return {"n": len(values), "p50_ms": at(0.5), "p95_ms": at(0.95), "max_ms": round(ordered[-1] * 1000, 2),
            "mean_ms": round(statistics.fmean(values) * 1000, 2)}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--memories", type=int, default=10_000)
    parser.add_argument("--hook-processes", type=int, default=30)
    parser.add_argument("--json")
    args = parser.parse_args()
    rng = random.Random(20261119)
    result: dict = {"memories": args.memories}
    with tempfile.TemporaryDirectory(prefix="bio-ce-perf-") as folder:
        database = Path(folder) / "data" / "memories.sqlite3"
        store = SQLiteMemoryStore(database)
        control = ControlStore(control_database_for(database))
        general = control.spaces()[0]
        grant, token = control.create_grant("claude", mode=MODE_AUTO_MEMORY)
        spaces = tuple(control.spaces())
        control.close()
        rows = synthetic(args.memories, rng)
        started = time.perf_counter()
        for index in range(0, len(rows), 500):
            for title, content in rows[index:index + 500]:
                store.add(general.curated, title=title[:512], content=content, source=SOURCE)
        result["load_seconds"] = round(time.perf_counter() - started, 1)

        texts = [(" ".join(_terms(query.text, limit=16)) if query.style == "prompt" else query.text)
                 for query in eval_queries()]
        searches = (texts * 3)[:300]
        for text in searches[:20]:  # warm the cache the way a running server is warm
            store.search(general.curated, text, limit=10)
        timings = []
        for text in searches:
            started = time.perf_counter()
            store.search(general.curated, text, limit=10)
            timings.append(time.perf_counter() - started)
        result["search_limit10"] = stats(timings)

        for name, lines in (("import_preview_100", 100), ("import_preview_500", 500)):
            picked = [rng.choice(rows)[1] if rng.random() < 0.3 else f"가져온 새 기억 {i}: {rng.choice(_KO_WORDS)}"
                      f" {rng.choice(_KO_WORDS)}{rng.choice(_KO_ENDS)}" for i in range(lines)]
            text = "\n".join(f"[2025-0{1 + i % 9}-1{i % 10}] - {line}" for i, line in enumerate(picked))
            planner = ImportPlanner(store, spaces, profile=r"C:\Users\someone")
            timings = []
            for _ in range(5):
                started = time.perf_counter()
                planner.preview(parse_text(text), source="chatgpt", destination=general.space_id)
                timings.append(time.perf_counter() - started)
            result[name] = stats(timings)
        store.close()

        prompts = [query.text for query in eval_queries() if query.style == "prompt"]
        for event in ("user-prompt", "session-start"):
            timings = []
            for index in range(100):
                payload = json.dumps({"prompt": prompts[index % len(prompts)], "cwd": "C:/work/bio"})
                started = time.perf_counter()
                run_hook(HookRequest(event, "claude", database, grant.connection_id, token), io.StringIO(payload),
                         io.StringIO())
                timings.append(time.perf_counter() - started)
            result[f"hook_in_process_{event}"] = stats(timings)

        timings = []
        for index in range(args.hook_processes):
            payload = json.dumps({"prompt": prompts[index % len(prompts)], "cwd": "C:/work/bio"})
            started = time.perf_counter()
            subprocess.run([sys.executable, "-m", "bio_ce", "hook", "user-prompt", "--host", "claude", "--db",
                            str(database), "--connection", grant.connection_id, "--token", token],
                           input=payload.encode("utf-8"), capture_output=True, check=False, timeout=60)
            timings.append(time.perf_counter() - started)
        result["hook_process_user_prompt"] = stats(timings)
    print(json.dumps(result, indent=1))
    if args.json:
        Path(args.json).write_text(json.dumps(result, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
