# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""A session hook never blocks the AI tool, and gives nothing to a tool BIO CE did not connect (owner 2026-11-28).

Found by the owner (2026-11-27): Grok Build reads Claude Code's ``~/.claude/settings.json`` hooks, runs only their
``command`` (it does not take Claude Code's ``args`` list), so ``BIO-CE-MCP.exe`` ran with no arguments. argparse
answered with its usage error and exit 2, and exit 2 on UserPromptSubmit means "block this prompt" ("Prompt blocked by
global/settings").

Now, for the hook entry point (no arguments, ``hook ...``, or an unknown command):

- any failure (arguments it can't read, an unknown command, an exception) exits 0 with nothing on stdout or stderr;
  the cause goes only to ``runtime/diagnostics/hook-errors.jsonl`` (no argument values); without the data folder
  (D-159, 2026-12-04) it also exits 0 and makes nothing, and its context tells the AI why and what to do;
- under another tool that runs Claude Code's hooks (``GROK_HOOK_EVENT`` set: Grok's own marker on every hook it runs)
  nothing is recalled or saved, and it exits 0 with nothing printed.

The other commands (``mcp-stdio``, ``host-check``, ...) keep their exit codes. Synthetic data only.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest

from bio_ce import recalls
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

ROOT = Path(__file__).resolve().parents[2]
TAG = "v0.4.4-rc4"
GROK = {"GROK_HOOK_EVENT": "UserPromptSubmit", "GROK_HOOK_NAME": "x", "GROK_SESSION_ID": "s", "GROK_WORKSPACE_ROOT": "w"}
DEVIN = {"DEVIN_PROJECT_DIR": "C:\\work"}
GROK_PAYLOAD = {"hookEventName": "UserPromptSubmit", "hook_event_name": "UserPromptSubmit", "sessionId": "grok-1",
                "session_id": "grok-1", "cwd": "C:\\work", "prompt": "Which editor do I use, helix?"}


class _Fixture(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-hook-blocks-", ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.database = self.root / "data" / "memories.sqlite3"
        store = SQLiteMemoryStore(self.database)
        store.add(MemoryScope("bio-ce-personal", "default"), title="Editor", content="The user edits in helix.",
                  source=SourceProvenance("user-entered", "t"))
        store.close()
        with ControlStore(control_database_for(self.database)) as control:
            self.grant, self.token = control.create_grant("claude")
            control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)

    def hook_args(self, event: str = "user-prompt") -> list[str]:
        return ["hook", event, "--host", "claude", "--db", str(self.database), "--connection",
                self.grant.connection_id, f"--token={self.token}"]

    def run_cli(self, args: list[str], payload: object = None, *, env: dict | None = None, src: Path | None = None,
                raw: str | None = None) -> subprocess.CompletedProcess:
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith("GROK_") and key not in ("DEVIN_PROJECT_DIR", "CLAUDECODE")}
        if src is not None:
            environment["PYTHONPATH"] = str(src)
        environment.update(env or {})
        text = raw if raw is not None else ("" if payload is None else json.dumps(payload))
        return subprocess.run([sys.executable, "-m", "bio_ce", *args], input=text, capture_output=True, text=True,
                              encoding="utf-8", cwd=ROOT if src is None else self.root, env=environment, timeout=60)

    def assert_quiet_pass(self, done: subprocess.CompletedProcess) -> None:
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))

    def diagnostics(self) -> list[dict]:
        path = self.database.parent / "runtime" / "diagnostics" / "hook-errors.jsonl"
        if not path.is_file():
            return []
        text = path.read_text(encoding="utf-8")
        self.assertNotIn(self.token, text, "no argument value is recorded")
        return [json.loads(line) for line in text.splitlines()]

    def recall_lines(self) -> int:
        folder = recalls.hooks_folder(self.database.parent)
        return sum(len(path.read_text(encoding="utf-8").splitlines()) for path in folder.glob("*.jsonl")) \
            if folder.is_dir() else 0


class NeverBlocksTests(_Fixture):
    def test_the_hook_as_this_version_writes_it_recalls(self):
        """Positive control: with its arguments, the hook prints its context and exits 0."""
        done = self.run_cli(self.hook_args(), {"prompt": "Which editor do I use, helix?", "cwd": str(self.root)})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("helix", json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"])

    def test_no_arguments_as_grok_runs_it_exits_0_and_prints_nothing(self):
        for payload in (None, GROK_PAYLOAD):
            with self.subTest(payload=bool(payload)):
                self.assert_quiet_pass(self.run_cli([], payload))

    def test_arguments_it_cannot_read_exit_0_and_print_nothing(self):
        cases = {
            "no event": ["hook"],
            "unknown event": ["hook", "prompt-submit", *self.hook_args()[2:]],
            "unknown host": ["hook", "user-prompt", "--host", "grok", *self.hook_args()[4:]],
            "no token": self.hook_args()[:-1],
            "unknown option": [*self.hook_args(), "--colour"],
            "help": ["hook", "--help"],
            "unknown command": ["frobnicate", "--db", str(self.database)],
        }
        for name, args in cases.items():
            with self.subTest(case=name):
                self.assert_quiet_pass(self.run_cli(args, {"prompt": "hi"}))

    def test_empty_or_broken_input_exits_0_and_prints_nothing(self):
        for event in ("user-prompt", "session-start"):
            for raw in ("", "   ", "{not json", "[1, 2", "\x00\x01", '"a string"'):
                with self.subTest(event=event, raw=raw):
                    done = self.run_cli(self.hook_args(event), raw=raw)
                    self.assertEqual((done.returncode, done.stderr), (0, ""))
                    if raw.strip() and raw.strip() not in ('"a string"',):
                        self.assertEqual(done.stdout, "", "broken input: no context")

    def test_a_data_folder_problem_exits_0_and_only_tells_the_ai_why(self):
        # D-159 (owner 2026-12-04): without the data the hook still exits 0 and makes nothing, and now gives the AI
        # the code and the next step (open the BIO CE app once) as its context, instead of nothing. stderr stays empty.
        from bio_ce import no_data

        missing = self.root / "gone" / "memories.sqlite3"
        folder = self.root / "a-folder"
        folder.mkdir()
        for name, database in (("missing", missing), ("a folder", folder)):
            with self.subTest(case=name):
                args = self.hook_args()
                args[args.index("--db") + 1] = str(database)
                done = self.run_cli(args, {"prompt": "Which editor do I use?"})
                self.assertEqual((done.returncode, done.stderr), (0, ""))
                context = json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"]
                self.assertEqual(context, no_data.HOOK_CONTEXT)
                self.assertFalse((self.root / "gone").exists())
                self.assertEqual(list(folder.iterdir()), [])

    def test_the_cause_is_recorded_without_argument_values(self):
        self.run_cli(["hook", "user-prompt", "--host", "grok", *self.hook_args()[4:]], {"prompt": "hi"})
        lines = self.diagnostics()
        self.assertEqual([line["reason"] for line in lines], ["arguments"])
        self.assertEqual(lines[0]["arguments"], len(self.hook_args()) - 2 + 2)  # a count, never the values
        self.assertNotIn(str(self.database), json.dumps(lines))

    def test_the_other_commands_keep_their_exit_codes(self):
        done = self.run_cli(["mcp-stdio", "--db", str(self.database)])
        self.assertEqual(done.returncode, 2, "mcp-stdio without its scope is still a usage error")


class ForeignHostTests(_Fixture):
    def test_under_grok_nothing_is_recalled_and_nothing_printed(self):
        before = self.recall_lines()
        for event in ("user-prompt", "session-start"):
            with self.subTest(event=event):
                self.assert_quiet_pass(self.run_cli(self.hook_args(event), GROK_PAYLOAD, env=GROK))
        self.assertEqual(self.recall_lines(), before, "no recall was counted for Grok")
        self.assertEqual({line["reason"] for line in self.diagnostics()}, {"foreign-host"})
        self.assertEqual({line.get("tool") for line in self.diagnostics()}, {"grok"})

    def test_under_grok_the_stop_experiment_asks_nothing(self):
        payload = {**GROK_PAYLOAD, "hookEventName": "Stop", "hook_event_name": "Stop", "stop_hook_active": False}
        runs = [self.run_cli(self.hook_args("stop"), payload, env={**GROK, "BIO_CE_STOP_EXTRACT": "1"})
                for _ in range(9)]
        for done in runs:
            self.assert_quiet_pass(done)

    def test_grok_running_it_with_no_arguments(self):
        self.assert_quiet_pass(self.run_cli([], GROK_PAYLOAD, env=GROK))

    def test_under_devin_nothing_is_recalled_and_nothing_printed(self):
        """Owner 2026-11-28 item 2a: Devin CLI also runs Claude Code's hooks; it sets DEVIN_PROJECT_DIR on them."""
        before = self.recall_lines()
        payload = {"hook_event_name": "UserPromptSubmit", "session_id": "devin-1", "prompt": "Which editor, helix?"}
        for event in ("user-prompt", "session-start"):
            with self.subTest(event=event):
                self.assert_quiet_pass(self.run_cli(self.hook_args(event), payload, env=DEVIN))
        stop = {**payload, "hook_event_name": "Stop", "stop_hook_active": False}
        for _ in range(9):
            self.assert_quiet_pass(self.run_cli(self.hook_args("stop"), stop, env={**DEVIN, "BIO_CE_STOP_EXTRACT": "1"}))
        self.assert_quiet_pass(self.run_cli([], payload, env=DEVIN))
        self.assertEqual(self.recall_lines(), before, "no recall was counted for Devin")
        self.assertEqual({line.get("tool") for line in self.diagnostics()}, {"devin"})


class ClaudeMarkerRecordTests(_Fixture):
    """Owner 2026-11-28 15:50 item 2: under a hook for Claude Code with none of Claude Code's own marks (its input
    fields permission_mode, effort, scratchpad_dir, session_title; CLAUDECODE in the environment), the hook still
    recalls as before and only records it (to see later which tool runs it); never what the fields say."""

    PROMPT = {"prompt": "Which editor do I use, helix?"}

    def marker_lines(self) -> list[dict]:
        return [line for line in self.diagnostics() if line["reason"] == "no-claude-marker"]

    def test_without_claude_codes_marks_it_recalls_and_records_only_that(self):
        done = self.run_cli(self.hook_args(), {**self.PROMPT, "cwd": str(self.root)})
        self.assertIn("helix", json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"], "it still recalls")
        lines = self.marker_lines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["fields"], ["cwd", "prompt"], "the field names only")
        self.assertNotIn("helix", json.dumps(lines))

    def test_with_one_of_claude_codes_marks_nothing_is_recorded(self):
        for extra, env in (({"permission_mode": "default"}, {}), ({"effort": {"level": "high"}}, {}),
                           ({"session_title": "t"}, {}), ({}, {"CLAUDECODE": "1"})):
            with self.subTest(extra=extra, env=env):
                done = self.run_cli(self.hook_args(), {**self.PROMPT, **extra}, env=env)
                self.assertEqual(done.returncode, 0)
                self.assertIn("helix", done.stdout)
        self.assertEqual(self.marker_lines(), [])


class EarlierVersionTests(_Fixture):
    def test_v044_rc4_answers_no_arguments_with_exit_2(self):
        """Positive control for the release notes: rc4 itself blocks a prompt this way (and dev6 has the same
        command line)."""
        known = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--verify", "--quiet", f"{TAG}^{{commit}}"],
                               capture_output=True, text=True, timeout=30)
        if known.returncode:
            self.skipTest(f"{TAG} is not in this clone")
        archive = self.root / "old.tar"
        subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar", "-o", str(archive), TAG, "src"],
                       check=True, timeout=60)
        with tarfile.open(archive) as bundle:
            bundle.extractall(self.root / "old", filter="data")
        done = self.run_cli([], GROK_PAYLOAD, env=GROK, src=self.root / "old" / "src")
        self.assertEqual(done.returncode, 2)
        self.assertIn("usage:", done.stderr)


if __name__ == "__main__":
    unittest.main()
