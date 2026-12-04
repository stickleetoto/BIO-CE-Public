# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Recalls per session (design R2 §10.3, dev7 bundle 2026-11-21): counts only.

- the MCP server's record ``runtime/servers/<pid>.json`` counts its ``bio_memory_search`` and ``bio_memory_read``
  calls (written at most once a minute); a server that ends, or whose process is found gone, leaves its counts in
  ``runtime/servers/ended/`` for the app;
- each SessionStart and UserPromptSubmit hook that adds context appends one line to ``runtime/hooks/<day>.jsonl``:
  time, connection, event, a hash of the session ID, how many memories it added. Never the prompt or the session
  ID itself; a failed write is ignored and the hook prints exactly what it would have, and exits 0;
- the app's daily maintenance sums the days before today into ``recall.sessions``, ``recall.mcp_calls`` and
  ``recall.hook_items`` and deletes what it summed.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest

from bio_ce import host_hooks, recalls, server_registry
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.server_registry import ServerRecord, ServerRegistration, ended_folder, folder, running
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from tests.integration.test_mcp_scope_binding import MCPScopeBindingTests

GENERAL = MemoryScope("bio-ce-personal", "default")
PROMPT_MARKER = "PromptMarker7f3a"
SESSION_ID = "raw-session-id-91c2-0000"


class HookRecallTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-recalls-")
        self.database = Path(self.temp.name) / "data" / "memories.sqlite3"
        store = SQLiteMemoryStore(self.database)
        source = SourceProvenance("user-entered", "test")
        for title, content in (("Editor", "The user edits in helix with a dark theme."),
                               ("Tea", "The user drinks barley tea every morning.")):
            store.add(GENERAL, title=title, content=content, source=source)
        store.close()
        with ControlStore(control_database_for(self.database)) as control:
            self.grant, self.token = control.create_grant("claude")
            control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)
        self.data = self.database.parent

    def tearDown(self) -> None:
        for path in self.data.rglob("*"):
            try:
                os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
            except OSError:
                pass
        self.temp.cleanup()

    def hook(self, event: str, payload: dict) -> tuple[int, str]:
        out = io.StringIO()
        code = host_hooks.run_hook(host_hooks.HookRequest(event, "claude", self.database, self.grant.connection_id,
                                                          self.token), io.StringIO(json.dumps(payload)), out)
        return code, out.getvalue()

    def lines(self) -> list[dict]:
        found = []
        for path in sorted(recalls.hooks_folder(self.data).glob("*.jsonl")):
            found += [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        return found

    def test_each_hook_call_appends_one_line_of_counts(self):
        start = self.hook(host_hooks.SESSION_START, {"session_id": SESSION_ID, "cwd": "C:/work/x"})
        prompt = self.hook(host_hooks.USER_PROMPT, {"session_id": SESSION_ID, "prompt": "which editor theme?"})
        self.assertEqual((start[0], prompt[0]), (0, 0))
        lines = self.lines()
        self.assertEqual([line["event"] for line in lines], [host_hooks.SESSION_START, host_hooks.USER_PROMPT])
        self.assertEqual({line["connection_id"] for line in lines}, {self.grant.connection_id})
        self.assertEqual(lines[0]["items"], 2, "both memories at session start")
        self.assertEqual(lines[1]["items"], 1, "the editor memory shares words with the prompt")
        self.assertEqual(len({line["session_hash"] for line in lines}), 1)
        self.assertNotEqual(lines[0]["session_hash"], SESSION_ID)
        self.assertEqual(set(lines[0]), {"at", "connection_id", "event", "session_hash", "items"})

    def test_no_prompt_text_or_session_id_is_written(self):
        code, out = self.hook(host_hooks.USER_PROMPT, {
            "session_id": SESSION_ID, "prompt": f"which editor theme do I use {PROMPT_MARKER}?"})
        self.assertEqual(code, 0)
        self.assertIn("helix", out, "positive control: the hook found the memory")
        files = [path for path in (self.data / "runtime").rglob("*") if path.is_file()]
        self.assertTrue(files, "positive control: a line was written")
        for path in files:
            raw = path.read_bytes()
            self.assertNotIn(PROMPT_MARKER.encode("utf-8"), raw, path)
            self.assertNotIn(PROMPT_MARKER.lower().encode("utf-8"), raw, path)
            self.assertNotIn(SESSION_ID.encode("utf-8"), raw, path)
            self.assertNotIn(b"helix", raw, "nor a memory's text")

    def test_a_write_that_fails_changes_nothing_the_host_sees(self):
        payloads = {host_hooks.SESSION_START: {"session_id": SESSION_ID, "cwd": "C:/work/x"},
                    host_hooks.USER_PROMPT: {"session_id": SESSION_ID, "prompt": "which editor theme?"}}
        expected = {event: self.hook(event, payload) for event, payload in payloads.items()}
        self.assertTrue(all(out for _code, out in expected.values()), "positive control: both print context")
        (day_file,) = recalls.hooks_folder(self.data).glob("*.jsonl")
        before = day_file.read_bytes()
        os.chmod(day_file, stat.S_IREAD)  # the day's file is read-only
        for event, payload in payloads.items():
            with self.subTest(case="read-only file", event=event):
                self.assertEqual(self.hook(event, payload), expected[event])
        self.assertEqual(day_file.read_bytes(), before, "positive control: the write really failed")
        os.chmod(day_file, stat.S_IWRITE | stat.S_IREAD)
        folder_ = recalls.hooks_folder(self.data)
        shutil.rmtree(folder_)
        folder_.write_text("not a folder", encoding="utf-8")  # runtime\hooks can't be made or written
        for event, payload in payloads.items():
            with self.subTest(case="no folder", event=event):
                self.assertEqual(self.hook(event, payload), expected[event])

    def test_a_hook_never_makes_the_data_folder(self):
        missing = Path(self.temp.name) / "elsewhere" / "data" / "memories.sqlite3"
        out = io.StringIO()
        code = host_hooks.run_hook(host_hooks.HookRequest(host_hooks.SESSION_START, "claude", missing,
                                                          self.grant.connection_id, self.token),
                                   io.StringIO("{}"), out)
        # D-159 (owner 2026-12-04): the AI gets the code and the next step as context instead of nothing.
        from bio_ce import no_data

        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"], no_data.HOOK_CONTEXT)
        self.assertFalse(missing.parent.exists())
        recalls.note_hook(missing.parent, connection_id="c", event="session-start", session_id="s", items=1)
        self.assertFalse(missing.parent.exists(), "note_hook itself never makes it either")


class ServerCountTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-recall-server-")
        self.data = Path(self.temp.name) / "data"
        self.data.mkdir()

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_search_and_read_calls_are_counted_and_written_at_most_once_a_minute(self):
        clock = [0.0]
        registration = ServerRegistration(self.data, connection_id="conn", parent_pid=None, clock=lambda: clock[0])
        for name in ("bio_memory_search", "bio_memory_search", "bio_memory_read", "bio_memory_create"):
            registration.count(name)
            registration.touch()
        (record,) = running(self.data)
        self.assertEqual(record.calls, {}, "within the first minute: not written yet")
        clock[0] = 61.0
        registration.count("bio_memory_search")
        registration.touch()
        (record,) = running(self.data)
        self.assertEqual(record.calls, {"bio_memory_search": 3, "bio_memory_read": 1}, "only the two are counted")
        registration.count("bio_memory_read")
        registration.remove()
        self.assertEqual(running(self.data), [])
        ((path, ended),) = server_registry.ended_records(self.data)
        self.assertEqual(ended.calls, {"bio_memory_search": 3, "bio_memory_read": 2}, "the last minute too")
        self.assertTrue(ended.ended_at)
        self.assertEqual(path.parent, ended_folder(self.data))

    def test_a_server_with_no_call_leaves_nothing(self):
        ServerRegistration(self.data, connection_id="conn", parent_pid=None).remove()
        self.assertEqual(server_registry.ended_records(self.data), [])

    def test_a_record_of_a_process_found_gone_keeps_its_counts(self):
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        child.wait(10)
        stamp = "2026-11-20T10:00:00Z"
        record = ServerRecord(child.pid, None, "", "conn", sys.executable, stamp, stamp,
                              calls={"bio_memory_search": 4})
        folder(self.data).mkdir(parents=True)
        (folder(self.data) / f"{child.pid}.json").write_text(json.dumps(asdict(record)), encoding="utf-8")
        self.assertEqual(running(self.data), [])
        self.assertEqual(list(folder(self.data).glob("*.json")), [], "gone from the running ones")
        ((_path, ended),) = server_registry.ended_records(self.data)
        self.assertEqual(ended.calls, {"bio_memory_search": 4})

    def test_an_old_record_without_counts_still_reads(self):
        """A record written by v0.4.4 has no ``calls``."""
        old = {"pid": 1, "parent_pid": None, "parent_name": "", "connection_id": "c", "executable": "x",
               "started_at": "2026-11-20T10:00:00Z", "last_request_at": "2026-11-20T10:00:00Z"}
        self.assertEqual(ServerRecord(**old).calls, {})


class SumTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-recall-sum-")
        self.data = Path(self.temp.name) / "data"
        self.data.mkdir()
        self.control = ControlStore(control_database_for(self.data / "memories.sqlite3"))
        self.today = date(2026, 11, 21)
        self.yesterday = self.today - timedelta(days=1)

    def tearDown(self) -> None:
        self.control.close()
        self.temp.cleanup()

    def hook_line(self, day: date, connection: str, session: str, items: int, event: str = "user-prompt") -> None:
        moment = datetime(day.year, day.month, day.day, 12, 0).astimezone()
        recalls.note_hook(self.data, connection_id=connection, event=event, session_id=session, items=items,
                          now=moment)

    def ended(self, day: date, connection: str, search: int, read: int, pid: int) -> None:
        stamp = f"{day.isoformat()}T12:00:00Z"
        record = ServerRecord(pid, None, "", connection, "x", stamp, stamp,
                              calls={"bio_memory_search": search, "bio_memory_read": read},
                              ended_at=datetime(day.year, day.month, day.day, 12, 0).astimezone().isoformat())
        ended_folder(self.data).mkdir(parents=True, exist_ok=True)
        (ended_folder(self.data) / f"{pid}-x.json").write_text(json.dumps(asdict(record)), encoding="utf-8")

    def values(self) -> dict[tuple[str, str], int]:
        return {(day, key): value for day, key, value in self.control.metrics("2000-01-01")
                if key.startswith("recall.")}

    def test_the_days_before_today_are_summed_then_deleted(self):
        # Yesterday: connection A had two hook sessions and one server; B had no hooks and two servers.
        self.hook_line(self.yesterday, "A", "s1", 3, event="session-start")
        self.hook_line(self.yesterday, "A", "s1", 1)
        self.hook_line(self.yesterday, "A", "s2", 2, event="session-start")
        self.ended(self.yesterday, "A", 2, 1, 101)
        self.ended(self.yesterday, "B", 1, 0, 102)
        self.ended(self.yesterday, "B", 0, 2, 103)
        # Today: still going, not summed yet.
        self.hook_line(self.today, "A", "s3", 5)
        self.ended(self.today, "A", 7, 7, 104)
        totals = recalls.collect(self.data, self.control, today=self.today)
        day = self.yesterday.isoformat()
        self.assertEqual(self.values(), {(day, "recall.sessions"): 2 + 2, (day, "recall.mcp_calls"): 3 + 1 + 2,
                                         (day, "recall.hook_items"): 6})
        self.assertEqual(totals, {"sessions": 4, "mcp_calls": 6, "hook_items": 6})
        # Rule change (D-127 fix, 2026-11-22): runtime/db-sessions holds the open control file's session record,
        # which is not the recall summary's to sum or delete.
        left = sorted(path.name for path in (self.data / "runtime").rglob("*") if path.is_file()
                      and path.name != "lock" and "db-sessions" not in path.parts)  # the hooks' lock file stays
        self.assertEqual(left, ["104-x.json", f"{self.today.isoformat()}.jsonl"], "only today's are kept")
        self.assertEqual(recalls.collect(self.data, self.control, today=self.today),
                         {"sessions": 0, "mcp_calls": 0, "hook_items": 0}, "summed once")
        recalls.collect(self.data, self.control, today=self.today + timedelta(days=1))
        self.assertEqual(self.values()[(self.today.isoformat(), "recall.hook_items")], 5, "the next day")
        self.assertEqual(self.values()[(self.today.isoformat(), "recall.mcp_calls")], 14)
        self.assertEqual([path for path in (self.data / "runtime").rglob("*.json*")
                          if "db-sessions" not in path.parts], [])  # rule change: see above

    def test_a_broken_line_or_file_is_skipped(self):
        self.hook_line(self.yesterday, "A", "s1", 2)
        path = recalls.hooks_folder(self.data) / f"{self.yesterday.isoformat()}.jsonl"
        with path.open("a", encoding="utf-8") as handle:
            handle.write('{"at": "x", "items": "lots"}\n{not json\n')
        ended_folder(self.data).mkdir(parents=True)
        (ended_folder(self.data) / "999-x.json").write_text("{broken", encoding="utf-8")
        recalls.collect(self.data, self.control, today=self.today)
        self.assertEqual(self.values()[(self.yesterday.isoformat(), "recall.hook_items")], 2)

    def test_no_runtime_folder_is_fine_and_nothing_is_made(self):
        self.assertEqual(recalls.collect(self.data, self.control, today=self.today),
                         {"sessions": 0, "mcp_calls": 0, "hook_items": 0})
        # Rule change (D-127 fix, 2026-11-22): the open control file keeps its session record in runtime/db-sessions;
        # the summary itself still makes nothing there.
        made = [path for path in (self.data / "runtime").rglob("*") if "db-sessions" not in path.parts] \
            if (self.data / "runtime").exists() else []
        self.assertEqual(made, [])


class RealServerCountsTests(MCPScopeBindingTests):
    """A real stdio server counts its calls and leaves them when the host closes stdin."""

    def test_a_server_leaves_its_call_counts_when_it_ends(self):
        data = self.database.parent

        async def scenario():
            async with self.client() as client:
                await client.call_tool("bio_memory_search", {"query": "personalscopemarker"})
                await client.call_tool("bio_memory_search", {"query": "synthetic"})
                await client.call_tool("bio_memory_read", {"memory_id": self.mine.memory_id})
                await client.list_tools()

        self.run_async(scenario())
        deadline = time.monotonic() + 10
        while not server_registry.ended_records(data) and time.monotonic() < deadline:
            time.sleep(0.1)
        ((_path, record),) = server_registry.ended_records(data)
        self.assertEqual(record.calls, {"bio_memory_search": 2, "bio_memory_read": 1})
        self.assertEqual(record.connection_id, self.grant.connection_id)

    # Only the test above in this class; the inherited scope tests run in their own file.
    test_scope_arguments_are_optional_in_every_tool_schema = None
    test_omitted_or_exact_scope_works_and_any_other_scope_is_refused = None


if __name__ == "__main__":
    unittest.main()
