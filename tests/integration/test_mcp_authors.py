# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The MCP side of revision authors (owner instruction 2026-11-21, work A-4, A-5; synthetic data only).

- the author of what a connection writes is the host BIO CE set when it made the connection, never what the model
  or the MCP client says about itself;
- the client's own clientInfo (name and version, kept as sent) is recorded beside it, and a name that doesn't match
  the host (compared without case, spaces, hyphens, or underscores) is recorded as a mismatch, never refused;
- ``model`` is a new optional argument of create and update: a self-reported note, kept apart; calls without it work
  as before;
- read gains ``author`` and ``created_by``, history an ``author`` per revision (added only: every earlier field
  stays); search keeps its fields (the author is inside each result's source metadata already).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import tempfile
import unittest

from mcp import Client
from mcp.types import Implementation

from bio_ce.authorship import client_matches, normalized_client_name
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.mcp_server import create_mcp_server
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

GENERAL = MemoryScope("bio-ce-personal", "default")
CREATE = {"title": "Deploy day", "content": "The user deploys only on Fridays.", "category": "decision",
          "confidence": "high", "evidence": "user_stated", "reason": "the user said so",
          "space": "General"}  # rule change, v0.5 V4b (M10): bio_memory_create names its space
EARLIER_READ_FIELDS = {"memory_id", "revision_id", "revision_number", "kind", "project", "namespace", "title",
                       "content", "source", "recorded_at", "valid_from", "valid_until", "previous_revision_id"}
EARLIER_SEARCH_FIELDS = {"memory_id", "revision_id", "rank", "score", "title", "preview", "source", "recorded_at",
                         "valid_from", "valid_until", "stage"}


def payload(result) -> dict:
    if getattr(result, "structured_content", None):
        return dict(result.structured_content)
    return json.loads(result.content[0].text)


class McpAuthorTests(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory(prefix="bio-ce-mcp-authors-")
        self.addCleanup(scratch.cleanup)
        self.database = Path(scratch.name) / "data" / "memories.sqlite3"
        store = SQLiteMemoryStore(self.database)
        self.old = store.add(GENERAL, title="Indent", content="Four spaces, never tabs.",
                             source=SourceProvenance("user-entered", "bio-ce-desktop"))
        store.close()
        with ControlStore(control_database_for(self.database)) as control:
            self.grant, self.token = control.create_grant("codex")
            control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)
            control.set_connection_settings(self.grant.connection_id, save_mode="curated")

    def call(self, steps, *, name: str | None = "codex-mcp-client", version: str = "0.170.0"):
        server, close = create_mcp_server(self.database, connection_id=self.grant.connection_id, token=self.token)
        self.addCleanup(close)
        info = Implementation(name=name, version=version) if name is not None else None

        async def run():
            async with Client(server, client_info=info, raise_exceptions=True) as client:
                return await steps(client)
        return asyncio.run(run())

    def test_create_records_the_connections_host_the_client_as_sent_and_the_model_as_a_note(self):
        async def steps(client):
            made = payload(await client.call_tool("bio_memory_create", {**CREATE, "model": "gpt-5.5-codex"}))
            read = payload(await client.call_tool("bio_memory_read", {"memory_id": made["memory_id"]}))
            return made, read
        made, read = self.call(steps)
        self.assertEqual(made["status"], "created")
        self.assertTrue(EARLIER_READ_FIELDS <= set(read), "every earlier field stays")
        # Rule change, v1.1 D (owner 2026-12-05, N13): client_matches is kept for the app and the records, not in
        # an answer to an AI tool.
        self.assertEqual(read["author"], {"kind": "ai", "host": "codex", "connection_id": self.grant.connection_id,
                                          "client": {"name": "codex-mcp-client", "version": "0.170.0"},
                                          "model_reported": "gpt-5.5-codex"})
        self.assertEqual(read["created_by"], read["author"])

    def test_a_model_or_client_that_names_another_tool_never_changes_the_author_and_is_not_refused(self):
        async def steps(client):
            made = payload(await client.call_tool("bio_memory_create", {**CREATE, "model": "Claude Code"}))
            return payload(await client.call_tool("bio_memory_read", {"memory_id": made["memory_id"]}))
        read = self.call(steps, name="Claude Code", version="2.1")
        self.assertEqual(read["author"]["host"], "codex")
        self.assertEqual(read["author"]["client"], {"name": "Claude Code", "version": "2.1"})
        self.assertNotIn("client_matches", read["author"])  # rule change, v1.1 D (N13): the activity says it
        self.assertEqual(read["author"]["model_reported"], "Claude Code")
        with ControlStore(control_database_for(self.database)) as control:
            created = [entry for entry in control.recent_activity(limit=20) if entry.action == "create"]
        self.assertTrue(created and created[0].detail.get("client_mismatch") is True, created)

    def test_calls_without_model_or_client_info_work_as_before(self):
        async def steps(client):
            made = payload(await client.call_tool("bio_memory_create", CREATE))
            updated = payload(await client.call_tool("bio_memory_update", {
                "memory_id": self.old.memory_id, "expected_revision_id": self.old.revision_id, "title": "Indent",
                "content": "Four spaces, never tabs, also in YAML.", "change_type": "refinement",
                "confidence": "high", "evidence": "user_stated"}))
            history = payload(await client.call_tool("bio_memory_history", {"memory_id": self.old.memory_id}))
            read = payload(await client.call_tool("bio_memory_read", {"memory_id": self.old.memory_id}))
            return made, updated, history, read
        # The SDK client sends its own default clientInfo ("mcp"), so that is what is recorded: as sent, a mismatch.
        made, updated, history, read = self.call(steps, name=None)
        self.assertEqual((made["status"], updated["status"]), ("created", "updated"))
        first, second = history["revisions"]
        self.assertTrue(EARLIER_READ_FIELDS <= set(first))
        self.assertEqual(first["author"], {"kind": "unknown"}, "written before authors were recorded")
        self.assertEqual({key: second["author"][key] for key in ("kind", "host", "connection_id")},
                         {"kind": "ai", "host": "codex", "connection_id": self.grant.connection_id})
        self.assertNotIn("model_reported", second["author"])
        self.assertEqual(second["author"]["client"]["name"], "mcp")
        self.assertEqual(read["created_by"], {"kind": "unknown"})
        self.assertEqual(read["author"]["host"], "codex")

    def test_the_new_argument_is_optional_and_nothing_else_in_the_tool_schemas_changed(self):
        server, close = create_mcp_server(self.database, connection_id=self.grant.connection_id, token=self.token)
        self.addCleanup(close)
        tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
        for name, required in (("bio_memory_create", ["title", "content", "category", "confidence", "evidence"]),
                               ("bio_memory_update", ["memory_id", "expected_revision_id", "title", "content",
                                                      "change_type", "confidence", "evidence"])):
            schema = tools[name].input_schema
            self.assertEqual(sorted(schema["required"]), sorted(required))
            self.assertIn("model", schema["properties"])
            self.assertNotIn("ctx", schema["properties"])
        self.assertNotIn("model", tools["bio_memory_search"].input_schema["properties"])

    def test_search_results_carry_the_authors_name_only(self):
        """Owner 2026-11-22 item 2: a search result names its author and nothing more; clientInfo, the model's name,
        who moved or approved it, and where it came from are only in read and history."""
        async def steps(client):
            await client.call_tool("bio_memory_create", {**CREATE, "model": "gpt-5.5-codex"})
            found = payload(await client.call_tool("bio_memory_search", {"query": "Fridays"}))
            read = payload(await client.call_tool("bio_memory_read", {"memory_id": found["results"][0]["memory_id"]}))
            old = payload(await client.call_tool("bio_memory_search", {"query": "tabs"}))
            return found, read, old
        found, read, old = self.call(steps)
        hit = found["results"][0]
        # Rule change, v0.5 V2 (owner 2026-11-24): every hit also names its space. V4 (BIO_CE_V05_MODEL.md §9.4): no
        # "stage" (only memories are searched).
        # Rule change, v1.1 C (owner 2026-12-05): each hit also gives its memory's dates.
        # Rule change, v1.1 D (N8): no source, revision_id, score, valid_from/until or recorded_at (read has them).
        self.assertEqual(set(hit), (EARLIER_SEARCH_FIELDS - {"stage", "source", "revision_id", "score", "recorded_at",
                                                         "valid_from", "valid_until"})
                         | {"author", "space", "first_saved", "last_changed", "days_ago",
                            "category"})  # rule change, N17 (b) (owner 2026-12-05): a trusted category
        self.assertEqual(hit["author"], "codex")
        self.assertNotIn("gpt-5.5-codex", json.dumps(found))
        self.assertNotIn("codex-mcp-client", json.dumps(found))
        self.assertEqual(read["author"]["model_reported"], "gpt-5.5-codex")
        self.assertEqual(read["source"]["metadata"]["author"]["client"]["name"], "codex-mcp-client")
        self.assertEqual(old["results"][0]["author"], "unknown")


class ClientNameTests(unittest.TestCase):
    def test_names_compare_without_case_spaces_hyphens_or_underscores(self):
        self.assertEqual(normalized_client_name(" Codex-MCP_Client "), "codexmcpclient")
        for host, name in (("codex", "codex-mcp-client"), ("codex", "Codex MCP Client"), ("claude", "claude-code"),
                           ("claude", "Claude Code"), ("claude", "claude_code"), ("claude_desktop", "claude-ai"),
                           ("chatgpt", "ChatGPT")):
            with self.subTest(host=host, name=name):
                self.assertTrue(client_matches(host, name))
        for host, name in (("codex", "claude-code"), ("claude", "codex-mcp-client"), ("claude_desktop", "cursor"),
                           ("codex", "")):
            with self.subTest(host=host, name=name):
                self.assertFalse(client_matches(host, name))


if __name__ == "__main__":
    unittest.main()
