# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Rolled back to the published v0.4.4-rc4 with every hook this version installs still in place (design R2 D22-6,
owner 2026-11-21: the Stop hook test's scope widened to all hooks).

Connecting now installs the session hooks by default (and the Stop hook where the owner's spike switch is on). After
a rollback the hosts still start those handlers, but with rc4's program behind them. Each handler is run as the host
runs it (Claude Code: exec form; Codex: one command line through the shell), with rc4's code: it must exit 0, print
nothing to stderr, and never ask the host to block or keep going. Positive control: the same handlers run this
version's code and the session hooks return BIO CE context."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest

from bio_ce import host_hooks
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.host_hooks import STOP_EXTRACT_ENV, HookCommand
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

ROOT = Path(__file__).resolve().parents[2]
TAG = "v0.4.4-rc4"
PAYLOADS = {
    "SessionStart": {"session_id": "s1", "cwd": "C:/work/garden-planner", "source": "startup",
                     "hook_event_name": "SessionStart"},
    "UserPromptSubmit": {"session_id": "s1", "cwd": "C:/work/garden-planner", "prompt": "Which editor theme?",
                         "hook_event_name": "UserPromptSubmit"},
    "Stop": {"session_id": "s1", "stop_hook_active": False, "hook_event_name": "Stop"},
}


@unittest.skipUnless(os.name == "nt", "the hosts' Windows handlers")
class HooksRollbackTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-hooks-rollback-")
        self.root = Path(self.temp.name)
        self.database = self.root / "data" / "memories.sqlite3"
        store = SQLiteMemoryStore(self.database)
        store.add(MemoryScope("bio-ce-personal", "default"), title="Editor theme",
                  content="The user edits in helix with a dark theme.", source=SourceProvenance("user-entered", "t"))
        store.close()
        self.commands = {}
        with ControlStore(control_database_for(self.database)) as control:
            for host in ("claude", "codex"):
                grant, token = control.create_grant(host)
                control.set_mode(grant.connection_id, MODE_AUTO_MEMORY)
                self.commands[host] = HookCommand(Path(sys.executable), self.database, grant.connection_id, token,
                                                  launcher_args=("-m", "bio_ce"))

    def tearDown(self) -> None:
        self.temp.cleanup()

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

    def handlers(self) -> list[tuple[str, str, dict]]:
        """Every handler this version installs, as written to the hosts' files (Stop: the spike switch on)."""
        found = []
        for host in ("claude", "codex"):
            path = self.root / f"{host}-hooks.json"
            host_hooks.install_hooks(host, path, self.commands[host], stop_extract=host == "claude")
            data = json.loads(path.read_text(encoding="utf-8"))
            for event, groups in data["hooks"].items():
                for group in groups:
                    for handler in group["hooks"]:
                        found.append((host, event, handler))
        self.assertEqual({(host, event) for host, event, _handler in found},
                         {("claude", "SessionStart"), ("claude", "UserPromptSubmit"), ("claude", "Stop"),
                          ("codex", "SessionStart"), ("codex", "UserPromptSubmit")}, "every hook is covered")
        return found

    def run_handler(self, host: str, handler: dict, payload: dict, env: dict) -> subprocess.CompletedProcess:
        environment = {**os.environ, **env}
        if host == "claude":  # exec form: the command started directly with its args
            arguments = [handler["command"], *handler.get("args", [])]
            return subprocess.run(arguments, input=json.dumps(payload), capture_output=True, text=True,
                                  encoding="utf-8", timeout=60, env=environment)
        return subprocess.run(handler["command"], shell=True, input=json.dumps(payload), capture_output=True,
                              text=True, encoding="utf-8", timeout=60, env=environment)

    def test_every_hook_left_after_a_rollback_to_rc4_exits_0_and_blocks_nothing(self):
        old = {"PYTHONPATH": str(self.old_src()), STOP_EXTRACT_ENV: "1"}
        for host, event, handler in self.handlers():
            with self.subTest(host=host, event=event):
                done = self.run_handler(host, handler, PAYLOADS[event], old)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(done.stderr, "")
                self.assertNotIn('"decision"', done.stdout, "never asks the host to block")
                self.assertNotIn('"continue": false', done.stdout.replace(" ", " "))

    def test_positive_control_this_version_behind_the_same_handlers(self):
        recalled = {}
        for host, event, handler in self.handlers():
            if event == "Stop":
                continue
            done = self.run_handler(host, handler, PAYLOADS[event], {"PYTHONPATH": str(ROOT / "src")})
            self.assertEqual(done.returncode, 0, done.stderr)
            recalled[(host, event)] = done.stdout
        self.assertIn("Editor theme", recalled[("claude", "SessionStart")])
        self.assertIn("Editor theme", recalled[("codex", "SessionStart")])


if __name__ == "__main__":
    unittest.main()
