# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""dev7 bundle (owner 2026-11-21): an excluded capture folder is kept in app_settings ``capture.excluded_folders``
as its hash and its last name as written (``collector.exclude_folder``, design R2 §3.3, §11.1). That name may itself
say something private ("divorce-papers"), so it must never leave that row: not in "Copy measurements"
(``metrics.as_text``, what Settings → Measurements copies), the comparison preview (``capture.preview``), an export
of memories, a backup's control snapshot (any table or row but that app_settings row), the backup's memory file, or
what the MCP server answers. A conversation under the excluded folder is read by a collection pass first, so every
path has had the chance to pick the name up."""

from __future__ import annotations

import asyncio
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest

from mcp import Client, StdioServerParameters, stdio_client

from bio_ce.capture.collector import EXCLUDED_KEY, collect_once, exclude_folder, excluded_folders
from bio_ce.capture.judge import NEW, USER, Judgement
from bio_ce.capture.metrics import as_text, weeks
from bio_ce.capture import preview
from bio_ce.capture.service import CaptureService
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.exporter import ExportOptions, build_export
from bio_ce.mcp_server import TOKEN_ENVIRONMENT_VARIABLE
from bio_ce.storage.backup import create_backup, pair_path
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from tests.capture_fixtures import _claude_user, _write, make

LABEL = "ZqOrchid4417"  # the excluded folder's last name: distinctive, in no fixture text
EXCLUDED = rf"C:\work\{LABEL}"
SESSION = "22222222-bbbb-4ccc-8ddd-000000000002"
CLAUDE = "claude-code"


class ExcludedFolderLabelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-excluded-label-")
        root = Path(self.temp.name)
        self.fixture = make(root)
        # A conversation in the excluded folder, besides the fixture's (C:\work\garden-planner).
        path = self.fixture.claude_dir / "projects" / f"C--work-{LABEL}" / f"{SESSION}.jsonl"
        _write(path, [_claude_user("The user prefers tabs over spaces in every script.", cwd=EXCLUDED,
                                   sessionId=SESSION),
                      _claude_user("다크 모드는 별로야, 앞으로도 쓰지 말자", cwd=EXCLUDED, sessionId=SESSION,
                                   at="2026-12-02T09:01:00Z")])
        hour_ago = time.time() - 3600
        os.utime(path, (hour_ago, hour_ago))
        self.data = root / "data"
        self.database = self.data / "memories.sqlite3"
        self.store = SQLiteMemoryStore(self.database)
        self.control = ControlStore(control_database_for(self.database))
        self.grant, self.token = self.control.create_grant("claude")
        self.control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)
        self.service = CaptureService(self.store, self.control, self.control.spaces())
        self.control.set_capture_setting(f"capture.enabled.{CLAUDE}", "1")
        self.control.set_capture_setting(f"capture.consent.{CLAUDE}", json.dumps(
            {"version": 1, "at": datetime.now(timezone.utc).isoformat(), "backfill_days": 30}))
        exclude_folder(self.control, EXCLUDED)
        result = collect_once(self.service, host=CLAUDE, root=self.fixture.claude_dir, data_folder=self.data,
                              now=datetime.now(timezone.utc) + timedelta(minutes=20))
        self.assertGreater(result.excluded, 0, "positive control: the excluded folder's conversation was read")
        pending = self.control.capture_candidates(status="pending")
        self.assertTrue(pending, "positive control: the other conversation made candidates")
        chosen = pending[0]
        self.approved = self.service.approve(chosen.candidate_id, Judgement(
            NEW, USER, title="Deploy day", content=chosen.content))
        self.approved_text = chosen.content

    def tearDown(self) -> None:
        self.store.close()
        self.control.close()
        self.temp.cleanup()

    def test_the_label_is_kept_only_in_its_setting(self):
        self.assertIn(LABEL, [label for _key, label in excluded_folders(self.control)], "positive control")
        self.assertIn(LABEL, self.control.capture_setting(EXCLUDED_KEY) or "")

    def test_not_in_copy_measurements(self):
        text = as_text(weeks(self.control))  # Settings → Measurements → Copy measurements copies exactly this
        self.assertTrue(text.splitlines()[0].startswith("week"), "positive control")
        self.assertNotIn(LABEL, text)
        stored = json.dumps(self.control.metrics("2000-01-01"), ensure_ascii=False)
        self.assertNotIn(LABEL, stored, "nor in any measurement key")

    def test_not_in_the_comparison_preview(self):
        conversations = preview.build(self.fixture.claude_dir, self.database, self.control.spaces(),
                                      since=datetime(2026, 1, 1, tzinfo=timezone.utc), profile=None)
        self.assertTrue(conversations, "positive control: the preview read the conversations")
        shown = json.dumps([[c.label, c.first, c.last, [[i.list_name, i.rule_id, i.text] for i in c.items]]
                            for c in conversations], ensure_ascii=False)
        self.assertNotIn(LABEL, shown)
        tallied = json.dumps(preview.tally({}, conversations), ensure_ascii=False)
        self.assertNotIn(LABEL, tallied)

    def test_not_in_an_export(self):
        spaces = self.control.spaces()
        result = build_export(self.store, spaces, ExportOptions(space_ids=tuple(s.space_id for s in spaces),
                                                                include_inbox=True), personal_allowed=True)
        self.assertIn(self.approved_text, result.text, "positive control: the approved memory is exported")
        self.assertNotIn(LABEL, result.text)

    def test_not_in_a_backup_but_its_setting_row(self):
        destination = Path(self.temp.name) / "backups" / "pick.sqlite3"
        create_backup(self.database, destination, control=control_database_for(self.database))
        pair = pair_path(destination)
        self.assertTrue(pair.is_file(), "positive control: the control snapshot was made")
        self.assertNotIn(LABEL.encode("utf-8"), destination.read_bytes(), "the memory file holds no label")
        found = []
        with closing(sqlite3.connect(pair)) as db:
            tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
            for table in tables:
                columns = [row[1] for row in db.execute(f'PRAGMA table_info("{table}")')]
                for row in db.execute(f'SELECT * FROM "{table}"'):
                    values = dict(zip(columns, row))
                    for column, value in values.items():
                        text = value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)
                        if LABEL in text:
                            found.append((table, values.get("key"), column))
        self.assertIn(("app_settings", EXCLUDED_KEY, "value"), found, "positive control: the scan finds it there")
        self.assertEqual(found, [("app_settings", EXCLUDED_KEY, "value")], "nowhere else")

    def test_not_in_what_the_mcp_server_answers(self):
        memory_id = self.approved.memory_id
        self.store.close()  # the server opens the file itself
        self.control.close()
        args = ["-m", "bio_ce", "mcp-stdio", "--db", str(self.database), "--connection", self.grant.connection_id]
        params = StdioServerParameters(command=sys.executable, args=args, env={TOKEN_ENVIRONMENT_VARIABLE: self.token})

        async def scenario():
            with tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as errlog:
                async with Client(stdio_client(params, errlog=errlog)) as client:
                    tools = await client.list_tools()
                    answers = [await client.call_tool("bio_memory_search", {"query": "deploy", "include_inbox": True}),
                               await client.call_tool("bio_memory_search", {"query": LABEL}),
                               await client.call_tool("bio_memory_read", {"memory_id": memory_id}),
                               await client.call_tool("bio_memory_history", {"memory_id": memory_id})]
                    return tools, answers

        tools, answers = asyncio.run(asyncio.wait_for(scenario(), timeout=60))
        self.store = SQLiteMemoryStore(self.database)  # for tearDown
        self.control = ControlStore(control_database_for(self.database))
        texts = [json.dumps(tool.model_dump(mode="json"), ensure_ascii=False) for tool in tools.tools]
        for answer in answers:
            self.assertFalse(answer.is_error, answer)
            texts.append(json.dumps(answer.structured_content, ensure_ascii=False))
            texts.extend(getattr(block, "text", "") for block in answer.content)
        self.assertIn(self.approved_text, " ".join(texts), "positive control: the memory is in the answers")
        for text in texts:
            self.assertNotIn(LABEL, text)


if __name__ == "__main__":
    unittest.main()
