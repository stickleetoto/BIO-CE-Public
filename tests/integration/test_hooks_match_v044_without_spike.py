# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Without ``BIO_CE_STOP_EXTRACT`` the hooks are byte for byte those of v0.4.4 (design R2 §5.6, stage CS).

The published v0.4.4-rc4 code itself (``git archive`` of the tag) and this version each register the hooks for
Claude Code and Codex and run the two hook events on the same synthetic data folder; the settings files and every
hook output must be identical. Skipped where the tag is not in the clone (a shallow CI checkout).
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from bio_ce import host_hooks
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

ROOT = Path(__file__).resolve().parents[2]
TAG = "v0.4.4-rc4"
PAYLOADS = {
    "session-start": {"session_id": "s1", "cwd": "C:/work/garden-planner", "source": "startup"},
    "user-prompt": {"session_id": "s1", "cwd": "C:/work/garden-planner", "prompt": "Which editor theme do I use?"},
}

# Runs in a child with the old src first on sys.path; prints what the hooks did as JSON.
CHILD = r"""
import io, json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import bio_ce
from bio_ce import host_hooks
args = json.loads(sys.argv[2])
command = host_hooks.HookCommand(Path(args["exe"]), Path(args["database"]), args["connection_id"], args["token"])
for host, path in args["settings"].items():
    host_hooks.install_hooks(host, Path(path), command)
outputs = {}
for host in ("claude", "codex"):
    for event, payload in args["payloads"].items():
        out = io.StringIO()
        code = host_hooks.run_hook(host_hooks.HookRequest(event, host, Path(args["database"]), args["connection_id"],
                                                          args["token"]), io.StringIO(json.dumps(payload)), out)
        outputs[f"{host}:{event}"] = [code, out.getvalue()]
json.dump({"module": bio_ce.__file__, "version": bio_ce.__version__, "outputs": outputs}, sys.stdout)
"""


class HookContractSnapshotTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-hook-snapshot-")
        self.root = Path(self.temp.name)
        self.database = self.root / "data" / "memories.sqlite3"
        store = SQLiteMemoryStore(self.database)
        source = SourceProvenance("user-entered", "test")
        for title, content in (("Editor", "The user edits in helix with a dark theme."),
                               ("Garden", "The garden planner project ships in March."),
                               ("Tea", "The user drinks barley tea every morning.")):
            store.add(MemoryScope("bio-ce-personal", "default"), title=title, content=content, source=source,
                      recorded_at="2026-11-01T10:00:00Z")
        store.close()
        with ControlStore(control_database_for(self.database)) as control:
            self.grant, self.token = control.create_grant("claude")
            control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)
        self.exe = self.root / "Programs" / "BIO-CE" / "MCP" / "BIO-CE-MCP.exe"
        self.exe.parent.mkdir(parents=True)
        self.exe.write_bytes(b"")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def export_tag_src(self) -> Path:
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

    def settings(self, which: str) -> dict[str, str]:
        return {"claude": str(self.root / which / "claude" / "settings.json"),
                "codex": str(self.root / which / "codex" / "hooks.json")}

    def test_without_the_spike_the_hooks_are_those_of_v044(self):
        old_src = self.export_tag_src()
        env = {key: value for key, value in os.environ.items() if key != host_hooks.STOP_EXTRACT_ENV}
        args = {"exe": str(self.exe), "database": str(self.database), "connection_id": self.grant.connection_id,
                "token": self.token, "settings": self.settings("old"), "payloads": PAYLOADS}
        done = subprocess.run([sys.executable, "-c", CHILD, str(old_src), json.dumps(args)], capture_output=True,
                              text=True, encoding="utf-8", timeout=120, cwd=self.root, env=env)
        self.assertEqual(done.returncode, 0, done.stderr)
        old = json.loads(done.stdout)
        self.assertEqual(old["version"], "0.4.4rc4")
        self.assertTrue(Path(old["module"]).resolve().is_relative_to(old_src.resolve()), old["module"])

        command = host_hooks.HookCommand(self.exe, self.database, self.grant.connection_id, self.token)
        with patch.dict("os.environ", {host_hooks.STOP_EXTRACT_ENV: ""}):
            for host, path in self.settings("new").items():
                host_hooks.install_hooks(host, Path(path), command)
            new = {}
            for host in ("claude", "codex"):
                for event, payload in PAYLOADS.items():
                    out = io.StringIO()
                    code = host_hooks.run_hook(host_hooks.HookRequest(event, host, self.database,
                                                                      self.grant.connection_id, self.token),
                                               io.StringIO(json.dumps(payload)), out)
                    new[f"{host}:{event}"] = [code, out.getvalue()]

        for host in ("claude", "codex"):
            self.assertEqual(Path(self.settings("new")[host]).read_bytes(), Path(self.settings("old")[host]).read_bytes(),
                             f"{host} hook settings differ from v0.4.4")
        # Rule change, v0.5 V1 (owner 2026-11-24): the policy line about bio_memory_retract changed (an AI tool now
        # retracts at once, the user can bring it back); every other byte of the hook output is still v0.4.4's.
        old_line = "bio_memory_retract only files a request; the user approves it in the BIO CE app."
        new_line = ("bio_memory_retract retracts at once when the user wants a memory gone; the user can bring it "
                    "back in BIO CE.")
        self.assertTrue(any(old_line in text for _code, text in old["outputs"].values()), "the old line was there")
        # Rule change, v0.5 V4 (BIO_CE_V05_MODEL.md §1.1): the conflict line changed (a conflict is refused, ask the
        # user first) and a line about refusals was added.
        old_conflict = ('- Use bio_memory_update with change_type "correction" only when the user clearly corrects a '
                        'stored fact. If facts\n  conflict and it is unclear which is right, use change_type '
                        '"conflict"; BIO CE asks the user instead of overwriting.')
        new_conflict = ('- Use bio_memory_update with change_type "correction" only when the user clearly corrects a '
                        'stored fact. If facts\n  conflict and it is unclear which is right, ask the user first; BIO '
                        'CE refuses change_type "conflict".\n- Anything the user did not state or confirm is refused '
                        'with code needs_user_confirmation. Every refusal says what\n  to do next (next_step); do that '
                        'and do not work around it.')
        swaps = [(old_line, new_line), (old_conflict, new_conflict),
                 (json.dumps(old_conflict)[1:-1], json.dumps(new_conflict)[1:-1])]
        self.assertTrue(any(json.dumps(old_conflict)[1:-1] in text or old_conflict in text
                            for _code, text in old["outputs"].values()), "the old conflict line was there")

        def swapped(text: str) -> str:
            for before, after in swaps:
                text = text.replace(before, after)
            return text

        def dated(key: str, text: str) -> str:
            # Rule change, v1.1 C (owner 2026-12-05): the context starts with "Today is …" and each memory line ends
            # with how long ago its text changed. Which number is not this test's subject (test_v11_c_dates checks the
            # days); the ending is taken from this version's line for the same memory and must have the one form.
            if not text:
                return text
            document = json.loads(text)
            context = document["hookSpecificOutput"]["additionalContext"]
            now_text = json.loads(new[key][1])["hookSpecificOutput"]["additionalContext"] if new.get(key, [0, ""])[1] \
                else ""
            endings = {}
            for line in now_text.split("\n"):
                found = re.fullmatch(r"(- .+ \[mem_[^\[\]\s]+\])( \((?:today|\d+ days? ago)\))", line)
                if found:
                    endings[found.group(1)] = found.group(2)
            lines = [line + endings.get(line, " (missing days)")
                     if re.fullmatch(r"- .+ \[mem_[^\[\]\s]+\]", line) else line for line in context.split("\n")]
            if key.endswith("session-start"):
                # Rule change, v1.1 A (owner 2026-12-05, N15 (a)): the session start says it already has what
                # bio_memory_start gives, right after the line about searching.
                at = next(index for index, line in enumerate(lines)
                          if line.endswith("check them against the conversation."))
                lines.insert(at + 1, host_hooks.START_INCLUDED)
            limit = host_hooks.SESSION_CONTEXT_LIMIT if key.endswith("session-start") else host_hooks.PROMPT_CONTEXT_LIMIT
            document["hookSpecificOutput"]["additionalContext"] = host_hooks._limit(
                "\n".join([host_hooks._today_line(), *lines]), limit)
            return json.dumps(document, ensure_ascii=False)

        expected = {key: [code, dated(key, swapped(text))] for key, (code, text) in old["outputs"].items()}
        self.assertEqual(new, expected)
        self.assertTrue(all(text for _code, text in new.values()), "positive control: every event printed context")

    def test_after_going_back_to_v044_turning_hooks_off_and_on_takes_the_stop_hook_away(self):
        """The spike guide's rollback (2026-11-20): v0.4.4 doesn't know ``stop`` (its command line exits 2, which
        Claude Code reads as "don't stop"), so a Stop hook left from this build must go. v0.4.4's own install and
        remove take every handler of its program, the Stop one too."""
        old_src = self.export_tag_src()
        command = host_hooks.HookCommand(self.exe, self.database, self.grant.connection_id, self.token)
        settings = {"reinstall": self.root / "back" / "a" / "settings.json",
                    "remove": self.root / "back" / "b" / "settings.json"}
        for path in settings.values():
            host_hooks.install_hooks("claude", path, command, stop_extract=True)
            self.assertIn("Stop", json.loads(path.read_text(encoding="utf-8"))["hooks"])
        child = (
            "import sys\nfrom pathlib import Path\nsys.path.insert(0, sys.argv[1])\n"
            "from bio_ce import host_hooks\n"
            "command = host_hooks.HookCommand(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4], sys.argv[5])\n"
            "host_hooks.install_hooks('claude', Path(sys.argv[6]), command)\n"
            "host_hooks.remove_hooks(Path(sys.argv[7]), Path(sys.argv[2]))\n")
        done = subprocess.run([sys.executable, "-c", child, str(old_src), str(self.exe), str(self.database),
                               self.grant.connection_id, self.token, str(settings["reinstall"]),
                               str(settings["remove"])], capture_output=True, text=True, timeout=120, cwd=self.root)
        self.assertEqual(done.returncode, 0, done.stderr)
        reinstalled = json.loads(settings["reinstall"].read_text(encoding="utf-8"))["hooks"]
        self.assertNotIn("Stop", reinstalled)
        self.assertEqual(set(reinstalled), {"SessionStart", "UserPromptSubmit"})
        self.assertNotIn("hooks", json.loads(settings["remove"].read_text(encoding="utf-8")))


if __name__ == "__main__":
    unittest.main()
