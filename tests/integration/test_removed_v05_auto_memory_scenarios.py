# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""V5 split (move only; BIO_CE_V05_MODEL.md §9.3): the test of test_auto_memory_scenarios.py for a feature v0.5 removes
(approving a queued review with the user's edits), moved here unchanged with copies of the class's set-up and the
helpers it uses. The V5 delete commit deletes this file.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import sys
import tempfile
from pathlib import Path
import unittest

from mcp import Client, StdioServerParameters, stdio_client

from bio_ce.auto_memory import ReviewService
from bio_ce.control_store import ControlStore, MODE_AUTO_MEMORY, control_database_for
from bio_ce.core.models import RevisionKind, SourceProvenance
from bio_ce.mcp_server import TOKEN_ENVIRONMENT_VARIABLE
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from tests.integration.test_auto_memory_scenarios import SCOPE


class AutoMemoryScenarioTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-auto-")
        self.root = Path(self.temp.name)
        self.database = self.root / "data" / "memories.sqlite3"
        store = SQLiteMemoryStore(self.database)
        self.seed = store.add(SCOPE, title="Seed note", content="A synthetic seed memory created by the user.",
                              source=SourceProvenance("user-entered", "user-input"))
        store.close()
        self.control = ControlStore(control_database_for(self.database))
        self.grant, self.token = self.control.create_grant("codex")
        self.control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)

    def tearDown(self) -> None:
        self.control.close()
        self.temp.cleanup()

    # Helpers ------------------------------------------------------------------

    def params(self, connection_id: str | None, token: str | None) -> StdioServerParameters:
        args = ["-m", "bio_ce", "mcp-stdio", "--db", str(self.database), "--project", SCOPE.project,
                "--namespace", SCOPE.namespace]
        env = {}
        if connection_id:
            args += ["--connection", connection_id]
            env[TOKEN_ENVIRONMENT_VARIABLE] = token or ""
        return StdioServerParameters(command=sys.executable, args=args, env=env or None)

    @asynccontextmanager
    async def client(self, connection_id: str | None = "default", token: str | None = None):
        if connection_id == "default":
            connection_id, token = self.grant.connection_id, self.token
        errlog = tempfile.TemporaryFile(mode="w+t", encoding="utf-8")
        try:
            async with Client(stdio_client(self.params(connection_id, token), errlog=errlog)) as client:
                yield client
        finally:
            errlog.close()

    @staticmethod
    async def call(client, tool: str, **arguments):
        result = await client.call_tool(tool, {"project": SCOPE.project, "namespace": SCOPE.namespace, **arguments})
        return result

    async def create(self, client, **overrides):
        values = {"title": "Prefers tabs in Python", "content": "The user prefers tabs over spaces in Python code.",
                  "category": "preference", "confidence": "high", "evidence": "user_stated",
                  "reason": "stated preference"}
        values.update(overrides)
        result = await self.call(client, "bio_memory_create", **values)
        self.assertFalse(result.is_error, result)
        return result.structured_content

    def run_async(self, coroutine):
        return asyncio.run(asyncio.wait_for(coroutine, timeout=60))

    def test_review_queue_approval_with_user_edits(self):
        queued = self.run_async(self._queue_inferred("Prefers short answers",
                                                     "The user seems to prefer short answers."))
        store = SQLiteMemoryStore(self.database)
        try:
            revision = ReviewService(store, self.control, SCOPE).approve(
                queued["review_id"], content="The user prefers short answers with one example.")
        finally:
            store.close()
        self.assertEqual(revision.kind, RevisionKind.ASSERTION)
        self.assertEqual(revision.source.source_type, "ai-suggested-user-approved")
        self.assertTrue(revision.source.metadata["edited"])
        self.assertEqual(self.control.pending_review_count(), 0)

    async def _queue_inferred(self, title: str, content: str) -> dict:
        # Rule change, v0.5 V4b (BIO_CE_V05_MODEL.md §1.1): a guess is refused over MCP now ...
        async with self.client() as client:
            refused = await self.create(client, title=title, content=content, evidence="inferred", confidence="medium")
        self.assertEqual((refused["status"], refused["code"]), ("refused", "needs_user_confirmation"))
        # ... so the waiting guess is one the v0.4 writer queued, as it recorded it (the migration approves these).
        from bio_ce.authorship import AUTHOR, ai_author
        review_id = self.control.enqueue_review(
            host="codex", connection_id=self.grant.connection_id, kind="create", title=title, content=content,
            review_reason="not stated or confirmed by the user with high confidence",
            metadata={"category": "preference", "confidence": "medium", "evidence": "inferred",
                      "project": SCOPE.project, "namespace": SCOPE.namespace,
                      AUTHOR: ai_author("codex", self.grant.connection_id)})
        return {"status": "queued_for_review", "review_id": review_id}
