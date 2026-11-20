# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""C3 comparison tool, the cost part (design R2 §5.7): what one request of the (c) Stop hook spike costs.

Reads, and never writes:

- the spike's own files in ``<BIO CE data>\\runtime\\extract``: ``<session hash>.json`` (when it asked, ``asked``)
  and ``timing.json`` (how many Stops asked or passed and how long the hook took);
- Claude Code conversation files (``<CLAUDE_CONFIG_DIR or ~/.claude>\\projects\\*\\*.jsonl``), one line at a time,
  and from each line **only** ``type``, ``subtype``, ``timestamp``, ``sessionId``, ``isMeta``, ``isSidechain``,
  ``origin.kind``, whether ``toolUseResult`` is there, ``message.id`` and the numbers in ``message.usage``.
  No message text, tool result, or file content is read into the result, and nothing of it is printed.

For each request (a time in ``asked``) the "request turn" runs from that time to the last assistant record before
the next Stop that follows an assistant record (the continuation's own Stop) or the next human prompt. A "normal
turn" runs from a human prompt to the first Stop after it. Per turn it sums, over distinct ``message.id`` values
(one API response is written as several lines, one per block):

| metric | field | criterion (owner 2026-11-20) |
|---|---|---|
| new input | ``input_tokens`` + ``cache_creation_input_tokens`` | median ≤ 5,000 |
| output | ``output_tokens`` | median ≤ 1,000 |
| cache read | ``cache_read_input_tokens`` | recorded only |
| latency | turn start → its last assistant record | median ≤ 10 s |

and from ``timing.json``: request ratio (asked ÷ all Stops the spike saw) ≤ 20%, and the passed Stops' mean hook
time plus the process start (``--process-start-ms``, measured apart) ≤ 300 ms.

Sessions are shown by the first 8 characters of the same hash the hook uses, never by their ID.

    python benchmarks\\stop_spike_cost.py [--claude-dir DIR] [--data-dir DIR] [--since 2026-12-02]
        [--process-start-ms 180] [--json out.json]
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import statistics
import sys
from typing import Iterable, Iterator

LIMITS = {"new_input": 5_000, "output": 1_000, "latency_s": 10.0, "request_ratio": 0.20, "pass_hook_ms": 300.0}
USAGE_FIELDS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
# Lines of these kinds are never parsed (copies of the conversation or of requests; big and of no use here).
_SKIP = (b'"type":"api-request-blob"', b'"type":"api-request"', b'"type":"file-history', b'"type":"attachment"')


def session_hash(session_id: str) -> str:
    """The name the hook gives a session's count file (``host_hooks.stop_decision``)."""
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:32]


def _time(value) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


@dataclass(frozen=True)
class Event:
    kind: str  # "human" | "stop" | "assistant"
    at: datetime
    message_id: str = ""
    usage: tuple[int, int, int, int] = (0, 0, 0, 0)  # USAGE_FIELDS order


@dataclass
class Turn:
    start: datetime
    last: datetime | None = None
    usage: dict[str, tuple[int, int, int, int]] = field(default_factory=dict)  # message id -> usage

    def add(self, event: Event) -> None:
        old = self.usage.get(event.message_id, (0, 0, 0, 0))
        self.usage[event.message_id] = tuple(max(a, b) for a, b in zip(old, event.usage))
        self.last = event.at if self.last is None or event.at > self.last else self.last

    def metrics(self) -> dict[str, float]:
        sums = [sum(values[index] for values in self.usage.values()) for index in range(4)]
        return {"new_input": sums[0] + sums[1], "output": sums[3], "cache_read": sums[2],
                "latency_s": round((self.last - self.start).total_seconds(), 3) if self.last else 0.0}


def read_events(path: Path) -> tuple[str, list[Event]]:
    """The session ID and the human / Stop / assistant events of one conversation file, in file order."""
    session, events = "", []
    with path.open("rb") as handle:
        for raw in handle:
            if any(marker in raw[:200] for marker in _SKIP):
                continue
            try:
                record = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(record, dict) or record.get("isSidechain") is True:
                continue
            session = session or str(record.get("sessionId") or "")
            at = _time(record.get("timestamp"))
            if at is None:
                continue
            kind = record.get("type")
            if kind == "system" and record.get("subtype") == "stop_hook_summary":
                events.append(Event("stop", at))
            elif kind == "user":
                origin = record.get("origin")
                origin_kind = origin.get("kind") if isinstance(origin, dict) else None
                if "toolUseResult" in record or record.get("isMeta") or record.get("isCompactSummary"):
                    continue
                if origin_kind in (None, "human"):
                    events.append(Event("human", at))
            elif kind == "assistant":
                message = record.get("message") if isinstance(record.get("message"), dict) else {}
                usage = message.get("usage") if isinstance(message.get("usage"), dict) else {}
                numbers = tuple(int(usage.get(name) or 0) if isinstance(usage.get(name), int) else 0
                                for name in USAGE_FIELDS)
                events.append(Event("assistant", at, str(message.get("id") or record.get("uuid") or ""), numbers))
    return session, events


def split_turns(events: list[Event], asks: Iterable[datetime]) -> tuple[list[Turn], list[Turn]]:
    """(request turns, normal turns) of one session."""
    events = sorted(events, key=lambda event: event.at)
    requests: list[Turn] = []
    for asked in sorted(asks):
        turn, answered = Turn(asked), False
        for event in events:
            if event.at < asked:
                continue
            if event.kind == "human":
                break
            if event.kind == "stop" and answered:
                break  # the continuation's own Stop (an earlier one is the Stop that asked)
            if event.kind == "assistant":
                turn.add(event)
                answered = True
        requests.append(turn)
    inside = [(turn.start, turn.last or turn.start) for turn in requests]
    normal: list[Turn] = []
    current: Turn | None = None
    for event in events:
        if event.kind == "human":
            current = Turn(event.at)
        elif current is not None and event.kind == "stop":
            if current.usage:
                normal.append(current)
            current = None
        elif current is not None and event.kind == "assistant" \
                and not any(start <= event.at <= end for start, end in inside):
            current.add(event)
    return requests, normal


def read_asks(extract: Path) -> dict[str, list[datetime]]:
    asks: dict[str, list[datetime]] = {}
    for path in sorted(extract.glob("*.json")) if extract.is_dir() else ():
        if path.name == "timing.json":
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        raw = data.get("asked") if isinstance(data, dict) else None
        times = [_time(when) for when in raw] if isinstance(raw, list) else []
        asks[path.stem] = [when for when in times if when is not None]
    return asks


def read_timing(extract: Path) -> dict:
    try:
        data = json.loads((extract / "timing.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def conversation_files(claude_dir: Path, since: datetime | None) -> Iterator[Path]:
    for path in sorted((claude_dir / "projects").glob("*/*.jsonl")):
        try:
            if since is None or datetime.fromtimestamp(path.stat().st_mtime, timezone.utc) >= since:
                yield path
        except OSError:
            continue


def _median(values: list[float]) -> float | None:
    return round(statistics.median(values), 3) if values else None


def _verdict(value, limit) -> str:
    if value is None:
        return "NO DATA"
    return "PASS" if value <= limit else "FAIL"


def summarize(claude_dir: Path, extract: Path, *, since: datetime | None = None,
              process_start_ms: float | None = None) -> dict:
    asks = read_asks(extract)
    all_requests: list[dict] = []
    all_normal: list[dict] = []
    sessions = []
    for path in conversation_files(claude_dir, since):
        session, events = read_events(path)
        key = session_hash(session) if session else ""
        if not key or not asks.get(key):
            continue
        requests, normal = split_turns(events, asks[key])
        request_rows = [turn.metrics() for turn in requests]
        normal_rows = [turn.metrics() for turn in normal]
        all_requests += request_rows
        all_normal += normal_rows
        sessions.append({"session": key[:8], "requests": len(request_rows), "normal_turns": len(normal_rows),
                         "request_median": {name: _median([row[name] for row in request_rows])
                                            for name in ("new_input", "output", "cache_read", "latency_s")},
                         "normal_median": {name: _median([row[name] for row in normal_rows])
                                           for name in ("new_input", "output", "cache_read", "latency_s")}})
    timing = read_timing(extract)
    asked = int((timing.get("asked") or {}).get("count", 0))
    passed_row = timing.get("passed") or {}
    passed = int(passed_row.get("count", 0))
    ratio = round(asked / (asked + passed), 4) if asked + passed else None
    pass_mean = round(float(passed_row.get("ms_total", 0.0)) / passed, 3) if passed else None
    pass_hook = round(pass_mean + process_start_ms, 3) if pass_mean is not None and process_start_ms is not None \
        else None
    medians = {name: _median([row[name] for row in all_requests])
               for name in ("new_input", "output", "cache_read", "latency_s")}
    normal_medians = {name: _median([row[name] for row in all_normal])
                      for name in ("new_input", "output", "cache_read", "latency_s")}
    criteria = {
        "new_input": {"value": medians["new_input"], "limit": LIMITS["new_input"],
                      "verdict": _verdict(medians["new_input"], LIMITS["new_input"])},
        "output": {"value": medians["output"], "limit": LIMITS["output"],
                   "verdict": _verdict(medians["output"], LIMITS["output"])},
        "cache_read": {"value": medians["cache_read"], "limit": None, "verdict": "RECORDED"},
        "request_ratio": {"value": ratio, "limit": LIMITS["request_ratio"],
                          "verdict": _verdict(ratio, LIMITS["request_ratio"])},
        "latency_s": {"value": medians["latency_s"], "limit": LIMITS["latency_s"],
                      "verdict": _verdict(medians["latency_s"], LIMITS["latency_s"])},
        "pass_hook_ms": {"value": pass_hook, "limit": LIMITS["pass_hook_ms"],
                         "verdict": _verdict(pass_hook, LIMITS["pass_hook_ms"]),
                         "hook_mean_ms": pass_mean, "process_start_ms": process_start_ms},
    }
    return {"requests": len(all_requests), "normal_turns": len(all_normal), "stops_asked": asked,
            "stops_passed": passed, "criteria": criteria, "normal_median": normal_medians, "sessions": sessions}


def render(result: dict) -> str:
    names = {"new_input": "new input tokens / request (median)", "output": "output tokens / request (median)",
             "cache_read": "cache read tokens / request (median)", "request_ratio": "request ratio (asked / all)",
             "latency_s": "latency s / request (median)", "pass_hook_ms": "passed Stop hook ms (mean + start)"}
    lines = [f"requests {result['requests']}  normal turns {result['normal_turns']}  "
             f"stops asked {result['stops_asked']}  passed {result['stops_passed']}", "",
             f"{'metric':<40} {'value':>12} {'limit':>10} {'normal turn':>12}  verdict"]
    for key, row in result["criteria"].items():
        normal = result["normal_median"].get(key)
        lines.append(f"{names[key]:<40} {_show(row['value']):>12} {_show(row['limit']):>10} "
                     f"{_show(normal):>12}  {row['verdict']}")
    if result["criteria"]["pass_hook_ms"]["process_start_ms"] is None:
        lines.append("(give --process-start-ms to judge the passed Stop hook time)")
    return "\n".join(lines)


def _show(value) -> str:
    if value is None:
        return "-"
    return f"{value:,.3f}".rstrip("0").rstrip(".") if isinstance(value, float) else f"{value:,}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    parser.add_argument("--claude-dir", type=Path, default=Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude"))
    local = os.environ.get("LOCALAPPDATA")
    parser.add_argument("--data-dir", type=Path, default=Path(local) / "BIO-CE" / "data" if local else None,
                        help="BIO CE's data folder (the one with memories.sqlite3)")
    parser.add_argument("--since", help="only conversation files changed on or after this date (YYYY-MM-DD)")
    parser.add_argument("--process-start-ms", type=float, help="measured start of BIO-CE-MCP.exe hook, in ms")
    parser.add_argument("--json", type=Path, help="also write the result here")
    args = parser.parse_args(argv)
    if args.data_dir is None:
        parser.error("--data-dir is needed when LOCALAPPDATA is not set")
    since = _time(args.since) if args.since else None
    result = summarize(args.claude_dir, args.data_dir / "runtime" / "extract", since=since,
                       process_start_ms=args.process_start_ms)
    print(render(result))
    if args.json:
        args.json.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
