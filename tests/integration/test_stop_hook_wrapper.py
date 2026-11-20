# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The Stop hook can never keep Claude from stopping by failing (owner 2026-11-21, release-blocking).

Claude Code reads a Stop hook's exit 2 as "don't stop" and hands its stderr to Claude. v0.4.4 answers ``hook stop``
with an argparse error and exit 2, and it has no ``stop_hook_active`` check, so a build rolled back with the spike
still on would not let Claude stop. The Stop handler therefore runs the program through ``cmd.exe`` with
``2>nul & exit /b 0``: every failure is a quiet exit 0, and the saving request is the JSON decision on stdout.

Each handler is run as Claude Code runs the exec form: ``command`` started directly with ``args``.

- (a) the published v0.4.4-rc4 code behind the handler: exit 0, nothing printed; without the wrapper it exits 2
  (positive control);
- (b) the program is gone: exit 0, nothing printed;
- (c) this code, the eighth Stop: the JSON block decision on stdout, exit 0;
- (d) ``stop_hook_active``: passes at once, nothing counted;
- v0.4.4's own hook switch still finds and removes the wrapped handler;
- a part that can't be written without quotes means no Stop hook at all, never an unsafe one.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from unittest.mock import patch

from bio_ce import host_hooks
from bio_ce.control_store import MODE_AUTO_MEMORY, SAVE_COLLECT, ControlStore, control_database_for
from bio_ce.host_hooks import STOP_EXTRACT_ENV, STOP_INSTRUCTION, HookCommand, install_hooks, stop_handler
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

ROOT = Path(__file__).resolve().parents[2]
TAG = "v0.4.4-rc4"


@unittest.skipUnless(os.name == "nt", "cmd.exe wrapper: Windows only")
class StopHookWrapperTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-stop-wrap-")
        self.root = Path(self.temp.name)
        self.database = self.root / "data" / "memories.sqlite3"
        SQLiteMemoryStore(self.database).close()
        with ControlStore(control_database_for(self.database)) as control:
            self.grant, self.token = control.create_grant("claude")
            control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)
            control.set_connection_settings(self.grant.connection_id, save_mode=SAVE_COLLECT)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def command(self, executable: Path = Path(sys.executable)) -> HookCommand:
        return HookCommand(executable, self.database, self.grant.connection_id, self.token,
                           launcher_args=("-m", "bio_ce"))

    def run_handler(self, handler: dict, payload: dict, *, env: dict | None = None) -> subprocess.CompletedProcess:
        environment = {key: value for key, value in os.environ.items() if key != STOP_EXTRACT_ENV}
        environment.update(env or {})
        return subprocess.run([handler["command"], *handler["args"]], input=json.dumps(payload), capture_output=True,
                              text=True, encoding="utf-8", timeout=60, env=environment)

    def old_src(self) -> Path:
        known = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--verify", "--quiet", f"{TAG}^{{commit}}"],
                               capture_output=True, text=True, timeout=30)
        if known.returncode:
            self.skipTest(f"{TAG} is not in this clone")
        archive = self.root / "old.tar"
        subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar", "-o", str(archive), TAG, "src"],
                       check=True, timeout=60)
        with tarfile.open(archive) as bundle:
            bundle.extractall(self.root / "old", filter="data")
        return self.root / "old" / "src"

    def test_the_handler_is_cmd_exe_in_exec_form_with_a_quote_free_line(self):
        handler = stop_handler(self.command())
        self.assertTrue(handler["command"].lower().endswith("\\system32\\cmd.exe"))
        self.assertEqual(handler["args"][:3], ["/d", "/s", "/c"])
        line = handler["args"][3]
        self.assertNotIn('"', line)
        self.assertTrue(line.endswith(" 2>nul & exit /b 0"))
        self.assertIn(" hook stop --host claude ", line)
        self.assertEqual(handler["timeout"], 10)

    def test_a_the_published_v044_behind_it_exits_0_and_blocks_nothing(self):
        old = {"PYTHONPATH": str(self.old_src())}
        payload = {"session_id": "sess-rollback", "stop_hook_active": False, "hook_event_name": "Stop"}
        bare = subprocess.run([sys.executable, "-m", "bio_ce", *self.command().arguments("claude", "stop")],
                              input=json.dumps(payload), capture_output=True, text=True, timeout=60,
                              env={**os.environ, **old})
        self.assertEqual(bare.returncode, 2, "positive control: v0.4.4 itself answers 'hook stop' with exit 2")
        self.assertIn("invalid choice", bare.stderr)
        for active in (False, True):
            done = self.run_handler(stop_handler(self.command()), {**payload, "stop_hook_active": active},
                                    env={**old, STOP_EXTRACT_ENV: "1"})
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))

    def test_b_the_program_is_gone_exit_0_and_nothing_printed(self):
        gone = self.root / "Programs" / "BIO-CE" / "MCP" / "BIO-CE-MCP.exe"  # never created
        done = self.run_handler(stop_handler(self.command(gone)), {"session_id": "s", "stop_hook_active": False},
                                env={STOP_EXTRACT_ENV: "1"})
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))

    def test_c_this_code_asks_with_the_json_decision_and_exit_0(self):
        handler = stop_handler(self.command())
        payload = {"session_id": "sess-asks", "stop_hook_active": False, "hook_event_name": "Stop"}
        runs = [self.run_handler(handler, payload, env={STOP_EXTRACT_ENV: "1"}) for _ in range(8)]
        self.assertEqual([run.returncode for run in runs], [0] * 8)
        self.assertEqual([run.stdout for run in runs[:7]], [""] * 7)
        self.assertEqual(json.loads(runs[7].stdout), {"decision": "block", "reason": STOP_INSTRUCTION})

    def test_d_stop_hook_active_passes_at_once(self):
        handler = stop_handler(self.command())
        payload = {"session_id": "sess-active", "stop_hook_active": True, "hook_event_name": "Stop"}
        for _ in range(9):
            done = self.run_handler(handler, payload, env={STOP_EXTRACT_ENV: "1"})
            self.assertEqual((done.returncode, done.stdout), (0, ""))
        self.assertFalse((self.database.parent / "runtime" / "extract").exists(), "nothing counted")

    def test_v044_still_finds_and_removes_the_wrapped_handler(self):
        old_src = self.old_src()
        exe = self.root / "Programs" / "BIO-CE" / "MCP" / "BIO-CE-MCP.exe"
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"")
        command = HookCommand(exe, self.database, self.grant.connection_id, self.token)
        settings = self.root / "claude" / "settings.json"
        install_hooks("claude", settings, command, stop_extract=True)
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8"))["hooks"]["Stop"][0]["hooks"][0]["command"],
                         str(host_hooks._cmd_exe()))
        child = ("import sys\nfrom pathlib import Path\nsys.path.insert(0, sys.argv[1])\n"
                 "from bio_ce import host_hooks\n"
                 "print(host_hooks.remove_hooks(Path(sys.argv[2]), Path(sys.argv[3])))\n")
        done = subprocess.run([sys.executable, "-c", child, str(old_src), str(settings), str(exe)],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "True"), done.stderr)
        self.assertNotIn("hooks", json.loads(settings.read_text(encoding="utf-8")))

    def test_a_part_that_needs_quotes_means_no_stop_hook(self):
        command = HookCommand(Path(r"C:\No Such Folder\BIO CE\BIO-CE-MCP.exe"), self.database,
                              self.grant.connection_id, self.token)  # spaces and no short name (it doesn't exist)
        self.assertIsNone(stop_handler(command))
        settings = self.root / "claude-2" / "settings.json"
        install_hooks("claude", settings, command, stop_extract=True)
        hooks = json.loads(settings.read_text(encoding="utf-8"))["hooks"]
        self.assertNotIn("Stop", hooks)
        self.assertEqual(set(hooks), {"SessionStart", "UserPromptSubmit"})

    def test_the_wrapper_costs_little(self):
        handler = stop_handler(self.command())
        payload = {"session_id": "sess-time", "stop_hook_active": True}
        direct, wrapped = [], []
        for _ in range(5):
            started = time.perf_counter()
            subprocess.run([sys.executable, "-m", "bio_ce", *self.command().arguments("claude", "stop")],
                           input=json.dumps(payload), capture_output=True, text=True, timeout=60)
            direct.append(time.perf_counter() - started)
            started = time.perf_counter()
            self.run_handler(handler, payload)
            wrapped.append(time.perf_counter() - started)
        self.assertLess(sorted(wrapped)[2] - sorted(direct)[2], 0.2, "cmd.exe adds well under 200 ms")


if __name__ == "__main__":
    unittest.main()
