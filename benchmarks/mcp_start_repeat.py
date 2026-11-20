# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Start the stdio MCP server many times, the way ``test_mcp_server_info_reports_the_display_version`` does, and count
the starts that fail or are slow (flake O-2: one 40-second timeout in a full parallel test run).

    python benchmarks/mcp_start_repeat.py --runs 300 [--parallel 1] [--timeout 40] [--json out.json]

Each start gets a fresh temporary database with the synthetic demo (never the user's data). ``--parallel N`` keeps N
starts going at once, which is roughly what a parallel test run does to the machine.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time

from mcp import Client, StdioServerParameters, stdio_client

from bio_ce import display_version
from bio_ce.demo_fixture import DEMO_NAMESPACE, DEMO_PROJECT, seed_synthetic_mcp_demo


async def one_start(index: int, timeout: float) -> dict:
    with tempfile.TemporaryDirectory(prefix="bio-ce-o2-") as scratch:
        database = Path(scratch) / "version.sqlite3"
        seed_synthetic_mcp_demo(database)
        parameters = StdioServerParameters(command=sys.executable, args=[
            "-m", "bio_ce", "mcp-stdio", "--db", str(database), "--project", DEMO_PROJECT,
            "--namespace", DEMO_NAMESPACE])
        stderr_path = Path(scratch) / "stderr.txt"
        started = time.perf_counter()
        error = None
        with stderr_path.open("w+t", encoding="utf-8") as stderr:
            async def exercise():
                async with Client(stdio_client(parameters, errlog=stderr)) as client:
                    return client.server_info.name, client.server_info.version
            try:
                name, version = await asyncio.wait_for(exercise(), timeout=timeout)
                if (name, version) != ("BIO CE Memory", display_version()):
                    error = f"wrong server info {name!r} {version!r}"
            except BaseException as exc:  # noqa: BLE001 - every kind of failure is what we count
                error = f"{type(exc).__name__}: {exc!r}"[:400]
            seconds = time.perf_counter() - started
            stderr.flush()
        tail = stderr_path.read_text(encoding="utf-8", errors="replace")[-800:] if error else ""
    return {"index": index, "seconds": round(seconds, 3), "error": error, "stderr_tail": tail}


async def run(runs: int, parallel: int, timeout: float) -> list[dict]:
    gate = asyncio.Semaphore(parallel)
    results: list[dict] = []

    async def guarded(index: int) -> None:
        async with gate:
            results.append(await one_start(index, timeout))

    await asyncio.gather(*(guarded(index) for index in range(runs)))
    return sorted(results, key=lambda row: row["index"])


def percentile(values: list[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, round(share * (len(ordered) - 1))))]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=300)
    parser.add_argument("--parallel", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=40.0)
    parser.add_argument("--json")
    args = parser.parse_args()
    started = time.perf_counter()
    results = asyncio.run(run(args.runs, args.parallel, args.timeout))
    seconds = [row["seconds"] for row in results]
    failures = [row for row in results if row["error"]]
    summary = {"runs": args.runs, "parallel": args.parallel, "timeout": args.timeout, "failures": len(failures),
               "p50": percentile(seconds, 0.5), "p95": percentile(seconds, 0.95), "max": max(seconds),
               "mean": round(statistics.fmean(seconds), 3), "wall_seconds": round(time.perf_counter() - started, 1),
               "slow_over_10s": sum(value > 10 for value in seconds)}
    print(json.dumps(summary))
    for row in failures:
        print("FAIL", json.dumps(row, ensure_ascii=False))
    if args.json:
        Path(args.json).write_text(json.dumps({"summary": summary, "results": results}, ensure_ascii=False, indent=1),
                                   encoding="utf-8")


if __name__ == "__main__":
    main()
