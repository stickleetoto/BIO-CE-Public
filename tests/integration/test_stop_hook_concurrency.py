# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The collection path's own files under stress (R2 stage CS, spare work 2026-11-20): Claude Code runs one hook
process per Stop, so several can run at once (two sessions, or a slow one), and any of them can be killed (the host
gives up after its timeout, or the user closes the app).

- Side by side, no hook call fails: every count and timing write lands (none is lost to another process holding the
  file), and the files stay whole JSON.
- A process killed at any moment leaves the files whole (a write goes to its own temporary file and is renamed),
  and the next hook works.
- A half-written or foreign file is read as "start again", never as an error."""

from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import unittest

from bio_ce.control_store import MODE_AUTO_MEMORY, SAVE_COLLECT, ControlStore, control_database_for
from bio_ce.host_hooks import STOP, STOP_EXTRACT_ENV, HookRequest, run_hook
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

# D-167 follow-up: the base interpreter (not the virtual environment's launcher) with this environment's packages.
PYTHON = getattr(sys, "_base_executable", sys.executable)
PYTHONPATH = os.pathsep.join(entry for entry in sys.path if entry)

WORKER = r"""
import io, json, os, sys, time
from pathlib import Path
print("PID", os.getpid(), flush=True)  # D-167 follow-up: the test checks this is the process it will kill
from bio_ce import host_hooks
from bio_ce.host_hooks import STOP, HookRequest, stop_decision, record_stop_timing
database, connection, token, session, rounds = Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4], int(sys.argv[5])
signal = sys.argv[6] if len(sys.argv) > 6 else ""
request = HookRequest(STOP, "claude", database, connection, token)
env = {"BIO_CE_STOP_EXTRACT": "1"}
failed = asked = 0
index = 0
if signal == "gate":  # D-167: ready, and held before the first write until the test kills it
    print("READY", flush=True)
    sys.stdin.readline()
while rounds < 0 or index < rounds:
    index += 1
    try:
        ask = stop_decision(request, {"session_id": session, "stop_hook_active": False}, env=env)
        record_stop_timing(database, ask, 1.0)
        asked += ask
        if signal == "wrote" and index == 1:  # D-167: its first count and timing writes are done
            print("WROTE", flush=True)
    except Exception as exc:
        failed += 1
        print("FAILED", type(exc).__name__, flush=True)
print(json.dumps({"failed": failed, "asked": asked}), flush=True)
"""


class StopHookConcurrencyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-stop-many-")
        self.database = Path(self.temp.name) / "data" / "memories.sqlite3"
        SQLiteMemoryStore(self.database).close()
        with ControlStore(control_database_for(self.database)) as control:
            self.grant, self.token = control.create_grant("claude")
            control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)
            control.set_connection_settings(self.grant.connection_id, save_mode=SAVE_COLLECT)
        self.extract = self.database.parent / "runtime" / "extract"
        self.script = Path(self.temp.name) / "worker.py"
        self.script.write_text(WORKER, encoding="utf-8")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def worker(self, session: str, rounds: int, signal: str = "") -> subprocess.Popen:
        """D-167 follow-up (owner 2026-12-15, measured): a virtual environment's python.exe is a launcher that runs the
        real interpreter as its child in a job that kills it when the launcher ends (job flags 0x3000). kill() then
        ended only the launcher and wait() returned while the real worker was still being torn down (up to 18 ms in
        80 trials), with its file still held: the read after the kill failed with PermissionError. So the base
        interpreter is started directly, with this environment's packages (as test_mcp_server_lifetime does), and
        the worker's own process ID must be the one this test kills and waits for."""
        process = subprocess.Popen([PYTHON, str(self.script), str(self.database), self.grant.connection_id,
                                    self.token, session, str(rounds), signal], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   env=dict(os.environ, PYTHONPATH=PYTHONPATH))
        first = process.stdout.readline().strip()
        if first != f"PID {process.pid}":
            process.kill()
            process.wait(timeout=30)
            self.fail(f"the worker is not the process this test kills: {first!r} (Popen pid {process.pid})")
        return process

    def wait_for_line(self, process: subprocess.Popen, line: str, timeout: float = 120.0) -> None:
        """D-167: block until the worker prints ``line`` (a condition, not a time); the timeout is only a guard
        against a hung worker, generous for a loaded machine."""
        got: queue.Queue = queue.Queue()

        def read() -> None:
            for text in process.stdout:
                if text.strip() == line:
                    got.put(True)
                    return
            got.put(False)  # the worker ended without saying it
        threading.Thread(target=read, daemon=True).start()
        try:
            said = got.get(timeout=timeout)
        except queue.Empty:
            said = None
        if said is not True:
            process.kill()
            _out, err = process.communicate(timeout=30)
            self.fail(f"the worker did not print {line} ({'timed out' if said is None else 'ended'}): {err[-2000:]}")

    def end(self, process: subprocess.Popen) -> None:
        process.kill()
        process.wait(timeout=30)
        for stream in (process.stdin, process.stdout, process.stderr):
            try:
                stream.close()
            except OSError:
                pass

    def whole(self) -> list[dict]:
        files = sorted(self.extract.glob("*.json"))
        self.assertTrue(files)
        return [json.loads(path.read_text(encoding="utf-8")) for path in files]  # raises if any is half-written

    def test_side_by_side_no_write_is_lost_and_the_files_stay_whole(self):
        processes = [self.worker("sess-shared" if index % 2 else f"sess-{index}", 40) for index in range(6)]
        results, failures = [], []
        for process in processes:
            out, err = process.communicate(timeout=120)
            self.assertEqual(process.returncode, 0, err)
            self.assertEqual(err, "")
            results.append(json.loads(out.strip().splitlines()[-1]))
            failures.extend(line for line in out.splitlines() if line.startswith("FAILED"))
        self.assertEqual([result["failed"] for result in results], [0] * 6,
                         f"a hook call failed under contention: {failures}")
        self.whole()
        timing = json.loads((self.extract / "timing.json").read_text(encoding="utf-8"))
        # D-111 (owner 2026-11-22, a rule change): a hook that gives up waiting for the count lock is counted as
        # missed (one line in runtime/hooks), not lost. Every call is either a timing or a counted miss.
        # (A timing write's miss line has no session; a count's miss line has the session's hash.)
        hooks = self.database.parent / "runtime" / "hooks"
        lines = [json.loads(line) for path in sorted(hooks.glob("*.jsonl"))
                 for line in path.read_text(encoding="utf-8").splitlines()] if hooks.is_dir() else []
        timing_missed = sum(1 for line in lines if line.get("missed") and line.get("event") == STOP
                            and not line.get("session_hash"))
        self.assertEqual(sum(row["count"] for row in timing.values()) + timing_missed, 6 * 40,
                         "a timing write was lost without being counted")
        self.assertEqual(list(self.extract.glob("*.tmp")), [], "no temporary file is left behind")

    # D-167 (owner 2026-12-08): the earlier test killed the workers at a fixed 0.5-1.5 s after they started; under
    # load in the commit gate they had not written yet, and "the files stay whole" failed on no files at all. No kill
    # is timed now: it is split into a kill after the first write (below) and a kill before any write (the next one).

    def next_hook_works(self) -> None:
        request = HookRequest(STOP, "claude", self.database, self.grant.connection_id, self.token)
        from io import StringIO
        from unittest.mock import patch
        with patch.dict("os.environ", {STOP_EXTRACT_ENV: "1"}):
            self.assertEqual(run_hook(request, StringIO(json.dumps({"session_id": "sess-killed"})), StringIO()), 0)
        self.whole()

    def test_killed_while_writing_the_files_stay_whole_and_the_next_hook_works(self):
        """D-167 (owner 2026-12-08) (가): each round's workers are killed only once each has said its first writes
        are done (they keep writing meanwhile, so a kill lands at any point of a later write): every file left is
        whole JSON, and the next hook works."""
        for _ in range(5):
            processes = [self.worker("sess-killed", -1, "wrote") for _ in range(4)]
            for process in processes:
                self.wait_for_line(process, "WROTE")
            self.assertTrue(list(self.extract.glob("*.json")), "the first extract file exists before any kill")
            for process in processes:
                self.end(process)
            self.whole()
        self.next_hook_works()

    def test_killed_before_its_first_write_nothing_is_left_and_the_next_hook_works(self):
        """D-167 (owner 2026-12-08) (나): the workers say they are ready and wait before their first stop_decision
        call (on their input, which the test never sends); they are killed there. Nothing is left behind (no .json, no
        .tmp), and the next hook works."""
        processes = [self.worker("sess-killed", -1, "gate") for _ in range(4)]
        for process in processes:
            self.wait_for_line(process, "READY")
        for process in processes:
            self.end(process)
        self.assertEqual(sorted(self.extract.glob("*.json")) if self.extract.is_dir() else [], [])
        self.assertEqual(sorted(self.extract.glob("*.tmp")) if self.extract.is_dir() else [], [])
        self.next_hook_works()

    def test_a_reader_holding_the_file_for_a_moment_does_not_fail_the_write(self):
        """1-B audit 2026-11-21: the count writer's own helper (a temporary file of its process, the rename tried
        again) was shadowed by a later function of the same name, so a reader (the comparison tool) holding
        timing.json open made the write fail. Python opens files without delete sharing, as such a reader does."""
        import threading
        from bio_ce.host_hooks import record_stop_timing

        record_stop_timing(self.database, False, 1.0)
        path = self.extract / "timing.json"
        held = path.open("rb")
        threading.Timer(0.08, held.close).start()
        record_stop_timing(self.database, False, 2.0)  # raised PermissionError while the reader held it
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["passed"]["count"], 2)
        self.assertEqual(list(self.extract.glob("*.tmp")), [])

    def test_a_half_written_file_starts_the_count_again(self):
        request = HookRequest(STOP, "claude", self.database, self.grant.connection_id, self.token)
        from io import StringIO
        from unittest.mock import patch
        with patch.dict("os.environ", {STOP_EXTRACT_ENV: "1"}):
            run_hook(request, StringIO(json.dumps({"session_id": "sess-half"})), StringIO())
            for path in self.extract.glob("*.json"):
                path.write_text('{"stops": 3, "since": "2026-12', encoding="utf-8")
            out = StringIO()
            self.assertEqual(run_hook(request, StringIO(json.dumps({"session_id": "sess-half"})), out), 0)
        self.assertEqual(out.getvalue(), "")
        states = [data for data in self.whole() if "stops" in data]
        self.assertEqual([data["stops"] for data in states], [1])


if __name__ == "__main__":
    unittest.main()
