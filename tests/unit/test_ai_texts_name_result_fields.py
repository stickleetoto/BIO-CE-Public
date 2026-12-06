# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Owner 2026-12-06: no text an AI tool reads sends it to a search, list or start result for a field those results
do not have.

v1.1 D left source, revision_id, score, recorded_at, valid_from/until (and project/namespace for a connection with
spaces) out of search results; bio_memory_read and bio_memory_history keep them. bio_memory_update still said its
expected_revision_id was the "revision_id from the latest read or search", and its description said "Search for it
first and pass its memory_id and revision_id".

The fields are taken from real answers (a read's fields that a search, list or start result does not have), and the
texts from what an AI tool is given: every tool's description and argument descriptions, the server's instructions
(a connection with spaces and one bound to a scope), the guidance skill and the AGENTS.md block, the session-start and
prompt hook contexts, and the refusal and next-step texts the write path returns. A sentence fails when it names one
of those fields together with a search, list or start result, unless it says the result does not have it.

Synthetic data in a scratch folder only.
"""

from __future__ import annotations

import ast
import asyncio
import io
import json
from pathlib import Path
import re
import tempfile
import unittest

from bio_ce import auto_memory, flags, host_hooks, mcp_server, memory_policy, memory_skill
from bio_ce.authorship import user_author, with_author
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.host_hooks import HookRequest, run_hook
from bio_ce.mcp_server import create_mcp_server
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

GENERAL = MemoryScope("bio-ce-personal", "default")
RESULT_WORDS = re.compile(r"\b(search(?:es|ed|ing)?|bio_memory_search|bio_memory_list|bio_memory_start|"
                          r"list results?|start results?)\b", re.IGNORECASE)
SAYS_NOT_THERE = re.compile(r"\b(no|none|not|without)\b", re.IGNORECASE)
PARAGRAPH = re.compile(r"\n\s*\n|\n(?=\s*(?:[-*|#]|\d+\.)\s)")  # a blank line, or a list item, table row or heading
SENTENCE = re.compile(r"(?<=[.!?])\s+")


def field_named(field: str, sentence: str) -> bool:
    """``revision_id`` as a word; a one-word field (``source``) only when written as a field: quoted or followed by
    '=' or 'field'. "a project or folder name" is English, not the field."""
    if "_" in field:
        return re.search(rf"\b{re.escape(field)}\b", sentence) is not None
    return re.search(rf"[`'\"]{re.escape(field)}[`'\"]|\b{re.escape(field)}\s*=|\b{re.escape(field)} field",
                     sentence) is not None


def pointing_sentences(text: str, fields: set[str]) -> list[str]:
    """Sentences that name a field the search, list and start results do not have, next to one of those results."""
    found = []
    sentences = [sentence for paragraph in PARAGRAPH.split(text)
                 for sentence in SENTENCE.split(" ".join(paragraph.split()))]  # wrapped lines are one sentence
    for sentence in sentences:
        if not RESULT_WORDS.search(sentence) or SAYS_NOT_THERE.search(sentence):
            continue
        if any(field_named(field, sentence) for field in fields):
            found.append(sentence.strip())
    return found


def string_constants(module) -> list[str]:
    """Every string in a module's code except docstrings (what it returns or raises; comments are not strings)."""
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docstrings.add(id(first.value))
    return [node.value for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings]


class CheckerTests(unittest.TestCase):
    """The check finds the two texts that were wrong, and leaves the right ones alone."""

    FIELDS = {"revision_id", "source", "recorded_at", "project"}

    def test_it_finds_the_old_update_texts(self):
        self.assertTrue(pointing_sentences("revision_id from the latest read or search", self.FIELDS))
        self.assertTrue(pointing_sentences("Search for it first and pass its memory_id and revision_id. Use x.",
                                           self.FIELDS))
        self.assertTrue(pointing_sentences("Take the `source` from the search result.", self.FIELDS))

    def test_it_leaves_the_right_ones(self):
        for text in ("revision_id from the latest bio_memory_read (search and list results have none)",
                     "Search for it, read it with bio_memory_read, and pass its memory_id and the revision_id\n"
                     "the read gives (search results have no revision_id).",
                     "Search with a few keywords (a project or folder name plus the topic), not the whole question.",
                     "Read it again and send it again with the new revision_id."):
            with self.subTest(text=text):
                self.assertEqual(pointing_sentences(text, self.FIELDS), [])


class AITextTests(unittest.TestCase):
    maxDiff = None
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(prefix="bio-ce-ai-texts-")
        self.addCleanup(folder.cleanup)
        self.database = Path(folder.name) / "BIO-CE" / "data" / "memories.sqlite3"
        store = SQLiteMemoryStore(self.database)
        source = with_author(SourceProvenance("user-entered", "test"), user_author())
        self.coffee = store.add(GENERAL, title="Coffee", content="The user drinks coffee with oat milk.", source=source)
        store.close()
        with ControlStore(control_database_for(self.database)) as control:
            control.create_space("Garden")
            self.grant, self.token = control.create_grant("claude")
            control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)

    def server(self, **kwargs):
        server, close = create_mcp_server(self.database, **kwargs)
        self.addCleanup(close)
        return server

    @staticmethod
    def call(server, tool: str, **arguments) -> dict:
        async def go():
            return await server.call_tool(tool, arguments)
        result = asyncio.run(go())
        return json.loads(" ".join(getattr(item, "text", "") for item in result.content))

    def missing_fields(self, server) -> set[str]:
        """The fields a read gives that a search, list or start result does not."""
        read = set(self.call(server, "bio_memory_read", memory_id=self.coffee.memory_id))
        given = set()
        for item in self.call(server, "bio_memory_search", query="coffee")["results"]:
            given |= set(item)
        for item in self.call(server, "bio_memory_list")["items"]:
            given |= set(item)
        start = self.call(server, "bio_memory_start")
        for item in start.get("memories") or start.get("always") or []:
            given |= set(item)
        missing = read - given
        self.assertIn("revision_id", missing, "the check must know the field this was about")
        return missing

    def hook_context(self, event: str, payload: dict) -> str:
        out = io.StringIO()
        request = HookRequest(event, "claude", self.database, self.grant.connection_id, self.token, None, None)
        self.assertEqual(run_hook(request, io.StringIO(json.dumps(dict(payload, permission_mode="default"))), out), 0)
        return json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"]

    def texts(self) -> dict[str, str]:
        found: dict[str, str] = {}
        servers = {"spaces": self.server(connection_id=self.grant.connection_id, token=self.token),
                   "bound": self.server(project=GENERAL.project, namespace=GENERAL.namespace)}
        for kind, server in servers.items():
            found[f"{kind} instructions"] = server.instructions or ""

            async def listed(server=server):
                return await server.list_tools()
            for tool in getattr(asyncio.run(listed()), "tools", None) or asyncio.run(listed()):
                found[f"{kind} {tool.name}"] = tool.description or ""
                for name, schema in ((tool.input_schema or {}).get("properties") or {}).items():
                    found[f"{kind} {tool.name}.{name}"] = str(schema.get("description") or "")
        found["skill"] = memory_skill.render()
        found["AGENTS.md block"] = memory_skill.agents_block()
        found["session-start hook"] = self.hook_context("session-start", {"session_id": "s1", "cwd": "C:\\elsewhere"})
        found["prompt hook"] = self.hook_context("user-prompt", {"session_id": "s1", "prompt": "coffee milk"})
        for module in (auto_memory, memory_policy, flags, host_hooks, mcp_server):
            for number, text in enumerate(string_constants(module)):
                found[f"{module.__name__} string {number}"] = text
        return found

    def test_no_ai_text_sends_the_ai_to_a_result_for_a_field_it_does_not_have(self):
        fields = self.missing_fields(self.server(connection_id=self.grant.connection_id, token=self.token))
        texts = self.texts()
        self.assertTrue(any("bio_memory_update" in name for name in texts), "the tool texts were collected")
        wrong = {name: sentences for name, text in texts.items()
                 if (sentences := pointing_sentences(text, fields))}
        self.assertEqual(wrong, {}, f"fields a search/list/start result does not have: {sorted(fields)}")


if __name__ == "__main__":
    unittest.main()
