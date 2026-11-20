# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The C3 cost tool (design R2 §5.7) on synthetic Claude Code conversation files: it splits the four numbers of the
turn after each request from the normal turns, counts one API response once, reads timing.json for the request
ratio and the passed hook time, and never puts conversation text in what it prints or writes."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("stop_spike_cost", ROOT / "benchmarks" / "stop_spike_cost.py")
cost = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = cost  # dataclasses look the module up while the class is made
spec.loader.exec_module(cost)

T0 = datetime(2026, 12, 2, 9, 0, tzinfo=timezone.utc)
MARK = "MARKER-conversation-text-7f3a"
SESSION = "c0ffee00-synthetic-session"


def at(seconds: float) -> str:
    return (T0 + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


def human(seconds):
    return {"type": "user", "timestamp": at(seconds), "sessionId": SESSION, "origin": {"kind": "human"},
            "message": {"role": "user", "content": f"please remember {MARK}"}}


def assistant(seconds, message_id, new=100, created=0, read=1_000, out=50, blocks=1):
    usage = {"input_tokens": new, "cache_creation_input_tokens": created, "cache_read_input_tokens": read,
             "output_tokens": out}
    return [{"type": "assistant", "timestamp": at(seconds + index * 0.1), "sessionId": SESSION,
             "message": {"id": message_id, "role": "assistant", "usage": usage,
                         "content": [{"type": "text", "text": f"answer {MARK}"}]}} for index in range(blocks)]


def stop(seconds):
    return {"type": "system", "subtype": "stop_hook_summary", "timestamp": at(seconds), "sessionId": SESSION,
            "hookInfos": [{"command": "BIO-CE-MCP.exe hook stop", "durationMs": 40}], "hookErrors": []}


def tool_result(seconds):
    return {"type": "user", "timestamp": at(seconds), "sessionId": SESSION, "toolUseResult": {"stdout": MARK},
            "message": {"role": "user", "content": [{"type": "tool_result", "content": MARK}]}}


def meta(seconds):
    return {"type": "user", "timestamp": at(seconds), "sessionId": SESSION, "isMeta": True,
            "message": {"role": "user", "content": f"Stop hook feedback: {MARK}"}}


class StopSpikeCostTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-c3-")
        root = Path(self.temp.name)
        self.claude = root / "claude"
        self.extract = root / "data" / "runtime" / "extract"
        (self.claude / "projects" / "E--synthetic").mkdir(parents=True)
        self.extract.mkdir(parents=True)
        records = [
            # Normal turn 1: two API responses, the first written as three lines (one per block).
            human(0), *assistant(2, "msg_a", new=200, created=300, read=5_000, out=40, blocks=3), tool_result(4),
            *assistant(6, "msg_b", new=100, out=60), stop(8),
            # Normal turn 2, then the Stop that asks (at 30 s) and the request turn after it.
            human(20), *assistant(25, "msg_c", new=50, out=10), stop(30),
            meta(30.5), *assistant(33, "msg_d", new=1_200, created=800, read=20_000, out=300, blocks=2),
            tool_result(35), *assistant(38, "msg_e", new=500, out=200), stop(41),
            # A line of another kind and a broken line are skipped.
            {"type": "api-request-blob", "timestamp": at(42), "body": MARK},
        ]
        lines = [json.dumps(record) for record in records]
        lines.insert(5, "{not json " + MARK)
        (self.claude / "projects" / "E--synthetic" / f"{SESSION}.jsonl").write_text("\n".join(lines) + "\n",
                                                                                   encoding="utf-8")
        (self.extract / f"{cost.session_hash(SESSION)}.json").write_text(json.dumps(
            {"stops": 0, "since": at(29.9), "asked": [(T0 + timedelta(seconds=29.9)).isoformat()]}), encoding="utf-8")
        (self.extract / "timing.json").write_text(json.dumps(
            {"asked": {"count": 1, "ms_total": 60.0, "ms_max": 60.0},
             "passed": {"count": 9, "ms_total": 270.0, "ms_max": 45.0}}), encoding="utf-8")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_the_request_turn_is_split_from_the_normal_turns(self):
        result = cost.summarize(self.claude, self.extract, process_start_ms=150.0)
        self.assertEqual((result["requests"], result["normal_turns"]), (1, 2))
        criteria = result["criteria"]
        self.assertEqual(criteria["new_input"]["value"], 1_200 + 800 + 500)  # msg_d once, not twice
        self.assertEqual(criteria["output"]["value"], 300 + 200)
        self.assertEqual(criteria["cache_read"]["value"], 20_000 + 1_000)
        self.assertAlmostEqual(criteria["latency_s"]["value"], 38 - 29.9, places=3)
        self.assertEqual(criteria["cache_read"]["verdict"], "RECORDED")
        self.assertEqual([criteria[name]["verdict"] for name in ("new_input", "output", "latency_s")],
                         ["PASS", "PASS", "PASS"])
        # Normal turns: (200+300+100, 50+100) -> median of 600 and 50 new input.
        self.assertEqual(result["normal_median"]["new_input"], (600 + 50) / 2)

    def test_the_request_ratio_and_the_passed_hook_time_come_from_timing(self):
        criteria = cost.summarize(self.claude, self.extract, process_start_ms=150.0)["criteria"]
        self.assertEqual(criteria["request_ratio"]["value"], 0.1)
        self.assertEqual(criteria["request_ratio"]["verdict"], "PASS")
        self.assertEqual(criteria["pass_hook_ms"]["value"], 30.0 + 150.0)
        self.assertEqual(criteria["pass_hook_ms"]["verdict"], "PASS")
        without = cost.summarize(self.claude, self.extract)["criteria"]["pass_hook_ms"]
        self.assertEqual(without["verdict"], "NO DATA")

    def test_over_the_limits_it_says_fail(self):
        (self.extract / "timing.json").write_text(json.dumps(
            {"asked": {"count": 3, "ms_total": 1.0, "ms_max": 1.0},
             "passed": {"count": 7, "ms_total": 2_100.0, "ms_max": 400.0}}), encoding="utf-8")
        criteria = cost.summarize(self.claude, self.extract, process_start_ms=10.0)["criteria"]
        self.assertEqual(criteria["request_ratio"]["verdict"], "FAIL")  # 30%
        self.assertEqual(criteria["pass_hook_ms"]["verdict"], "FAIL")  # 300 + 10

    def test_without_requests_nothing_is_judged(self):
        (self.extract / f"{cost.session_hash(SESSION)}.json").write_text(
            json.dumps({"stops": 2, "since": at(0)}), encoding="utf-8")  # a count file from before ``asked``
        result = cost.summarize(self.claude, self.extract)
        self.assertEqual(result["requests"], 0)
        self.assertEqual(result["criteria"]["new_input"]["verdict"], "NO DATA")

    def test_no_conversation_text_or_session_id_in_what_it_prints_or_writes(self):
        out, saved = io.StringIO(), Path(self.temp.name) / "result.json"
        with redirect_stdout(out):
            self.assertEqual(cost.main(["--claude-dir", str(self.claude), "--data-dir", str(self.extract.parents[1]),
                                        "--process-start-ms", "150", "--json", str(saved)]), 0)
        for text in (out.getvalue(), saved.read_text(encoding="utf-8")):
            self.assertNotIn(MARK, text)
            self.assertNotIn(SESSION, text)
            self.assertNotIn("synthetic", text)
        self.assertIn("new input tokens", out.getvalue())

    def test_it_never_changes_the_files_it_reads(self):
        files = sorted(path for path in Path(self.temp.name).rglob("*") if path.is_file())
        before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in files}
        cost.summarize(self.claude, self.extract, process_start_ms=1.0)
        self.assertEqual({path: (path.read_bytes(), path.stat().st_mtime_ns) for path in files}, before)


if __name__ == "__main__":
    unittest.main()
