# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""DAY 2026-11-19 item G: wrong inputs to every MCP tool, over the real stdio server.

Each tool gets values of the wrong type, missing or unknown arguments, values past their length limits, out-of-range
numbers, malformed and well-formed but unknown ids, a scope that isn't the bound one, and control characters.
After every call: the server still answers, neither data file changed (memories, revisions, the review queue;
only audit entries may be added), and the answer is the right kind of explicit error:

- a value the schema refuses → the MCP input validation error, naming the argument;
- a malformed id or an over-long query → "The request is invalid: <the rule>" (reads gave no reason before this
  item; a malformed expected_revision_id gave "conflict: the memory changed since it was read");
- a well-formed id that isn't there → "Memory is unavailable in the requested scope.";
- never "Memory storage is unavailable" (that means the files failed), never a Python traceback.

A write the memory policy refuses (an unknown category, a control character) may instead answer with a result whose
status is "rejected"; that changes nothing either. Synthetic data only.
"""

from __future__ import annotations

import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

from mcp import Client, StdioServerParameters, stdio_client

from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.mcp_server import TOKEN_ENVIRONMENT_VARIABLE
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

SCOPE = MemoryScope("bio-ce-personal", "default")
USER = SourceProvenance("user-entered", "day-g")
UNKNOWN_ID = "mem_" + "0123456789abcdef" * 2
UNKNOWN_REVISION = "rev_" + "0" * 64
SCHEMA, INVALID, UNAVAILABLE, REJECTED = "schema", "invalid", "unavailable", "rejected"
PROBE = os.environ.get("BIO_CE_DAY_MCP_PROBE")  # print every answer instead of checking the kind


def _create(**overrides):
    # Rule change, v0.5 V4b (M10): bio_memory_create names its space.
    values = {"title": "Prefers tea", "content": "The user prefers green tea in the afternoon.",
              "category": "preference", "confidence": "high", "evidence": "user_stated", "space": "General"}
    values.update(overrides)
    return values


class MCPInputFuzzTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-day-g-")
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "data" / "memories.sqlite3"
        store = SQLiteMemoryStore(self.database)
        self.seed = store.add(SCOPE, title="Seed note", content="A synthetic seed memory about green tea.",
                              source=USER)
        store.close()
        control = ControlStore(control_database_for(self.database))
        self.grant, self.token = control.create_grant("codex")
        control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)
        control.close()

    def cases(self) -> list[tuple[str, dict, tuple[str, ...]]]:
        seed, rev = self.seed.memory_id, self.seed.revision_id
        long_text = "가" * 4001
        update = {"memory_id": seed, "expected_revision_id": rev, "title": "Seed note",
                  "content": "A synthetic seed memory about green tea, again.", "change_type": "refinement",
                  "confidence": "high", "evidence": "user_stated"}
        retract = {"memory_id": seed, "expected_revision_id": rev}
        return [
            # bio_memory_search
            ("bio_memory_search", {"query": 123}, (SCHEMA,)),
            ("bio_memory_search", {"query": None}, (SCHEMA,)),
            ("bio_memory_search", {"query": ["tea"]}, (SCHEMA,)),
            ("bio_memory_search", {}, (SCHEMA,)),
            ("bio_memory_search", {"query": "tea", "limit": 0}, (SCHEMA,)),
            ("bio_memory_search", {"query": "tea", "limit": 51}, (SCHEMA,)),
            ("bio_memory_search", {"query": "tea", "limit": -1}, (SCHEMA,)),
            ("bio_memory_search", {"query": "tea", "limit": 10 ** 30}, (SCHEMA,)),
            ("bio_memory_search", {"query": "tea", "limit": "ten"}, (SCHEMA,)),
            ("bio_memory_search", {"query": "tea", "limit": 2.5}, (SCHEMA,)),
            # Rule change, v0.5 V4 (§9.4): include_inbox is gone, so it is an argument the tool does not have.
            # Rule change, v1.1 E-12 (owner 2026-12-05): such an argument is refused and named (it was ignored).
            ("bio_memory_search", {"query": "tea", "include_inbox": "maybe"}, (INVALID,)),
            ("bio_memory_search", {"query": "x" * 8193}, (INVALID,)),
            ("bio_memory_search", {"query": "tea", "project": "someone-else"}, (INVALID, "denied")),
            ("bio_memory_search", {"query": "tea", "space": 7}, (SCHEMA,)),
            # bio_memory_read
            ("bio_memory_read", {"memory_id": 5}, (SCHEMA,)),
            ("bio_memory_read", {}, (SCHEMA,)),
            ("bio_memory_read", {"memory_id": ""}, (INVALID,)),
            ("bio_memory_read", {"memory_id": "../../etc/passwd"}, (INVALID,)),
            ("bio_memory_read", {"memory_id": "mem_" + "a" * 5000}, (INVALID,)),
            ("bio_memory_read", {"memory_id": "mem_\u0000abcdefgh"}, (INVALID,)),
            ("bio_memory_read", {"memory_id": UNKNOWN_ID}, (UNAVAILABLE,)),
            ("bio_memory_read", {"memory_id": seed, "revision_id": "rev_bad"}, (INVALID,)),
            ("bio_memory_read", {"memory_id": seed, "revision_id": UNKNOWN_REVISION}, (UNAVAILABLE,)),
            ("bio_memory_read", {"memory_id": seed, "revision_id": 3}, (SCHEMA,)),
            # bio_memory_history
            ("bio_memory_history", {"memory_id": {"id": seed}}, (SCHEMA,)),
            ("bio_memory_history", {"memory_id": "not-an-id"}, (INVALID,)),
            ("bio_memory_history", {"memory_id": UNKNOWN_ID}, (UNAVAILABLE,)),
            # bio_memory_create
            ("bio_memory_create", _create(title=42), (SCHEMA,)),
            ("bio_memory_create", _create(content=None), (SCHEMA,)),
            ("bio_memory_create", {"title": "Only a title"}, (SCHEMA,)),
            ("bio_memory_create", _create(title="t" * 513), (SCHEMA,)),
            ("bio_memory_create", _create(content=long_text), (SCHEMA,)),
            ("bio_memory_create", _create(reason="r" * 501), (SCHEMA,)),
            ("bio_memory_create", _create(category="mood"), (REJECTED, INVALID)),
            ("bio_memory_create", _create(confidence="certain"), (REJECTED, INVALID)),
            ("bio_memory_create", _create(evidence=["user_stated"]), (SCHEMA,)),
            ("bio_memory_create", _create(title="Tea\x00time"), (REJECTED, INVALID)),
            ("bio_memory_create", _create(content="Green\x1btea every day."), (REJECTED, INVALID)),
            ("bio_memory_create", _create(title="   ", content="   "), (REJECTED, INVALID)),
            ("bio_memory_create", _create(project="someone-else"), (INVALID, "denied")),
            # bio_memory_update
            ("bio_memory_update", {**update, "memory_id": UNKNOWN_ID}, (UNAVAILABLE,)),
            ("bio_memory_update", {**update, "memory_id": "mem_bad id"}, (INVALID,)),
            ("bio_memory_update", {**update, "expected_revision_id": "rev_bad"}, (INVALID,)),
            ("bio_memory_update", {**update, "expected_revision_id": UNKNOWN_REVISION}, ("conflict",)),
            ("bio_memory_update", {**update, "expected_revision_id": None}, (SCHEMA,)),
            ("bio_memory_update", {**update, "content": long_text}, (SCHEMA,)),
            ("bio_memory_update", {**update, "change_type": "rewrite"}, (REJECTED, INVALID)),
            ("bio_memory_update", {**update, "title": ["Seed"]}, (SCHEMA,)),
            ("bio_memory_update", {k: v for k, v in update.items() if k != "content"}, (SCHEMA,)),
            # bio_memory_retract
            ("bio_memory_retract", {**retract, "memory_id": UNKNOWN_ID}, (UNAVAILABLE,)),
            ("bio_memory_retract", {**retract, "memory_id": 0}, (SCHEMA,)),
            ("bio_memory_retract", {**retract, "expected_revision_id": UNKNOWN_REVISION}, ("conflict",)),
            ("bio_memory_retract", {**retract, "expected_revision_id": "rev_bad"}, (INVALID,)),
            ("bio_memory_retract", {**retract, "reason": "r" * 501}, (SCHEMA,)),
            ("bio_memory_retract", {"memory_id": seed}, (SCHEMA,)),
            # a tool that does not exist
            ("bio_memory_delete_everything", {"memory_id": seed}, ("unknown-tool",)),
        ]

    def data(self) -> dict:
        with closing(sqlite3.connect(f"{self.database.as_uri()}?mode=ro", uri=True)) as raw:
            memories = raw.execute("SELECT * FROM memories ORDER BY memory_id").fetchall()
            revisions = raw.execute("SELECT * FROM revisions ORDER BY revision_id").fetchall()
        with closing(sqlite3.connect(f"{control_database_for(self.database).as_uri()}?mode=ro", uri=True)) as raw:
            reviews = raw.execute("SELECT * FROM review_queue ORDER BY review_id").fetchall()
        return {"memories": memories, "revisions": revisions, "reviews": reviews}

    @staticmethod
    def kind(result) -> tuple[str, str]:
        text = " ".join(getattr(part, "text", "") for part in result.content)
        folded = text.casefold()
        if not result.is_error:
            content = result.structured_content or {}
            status = content.get("status", "")
            # Rule change, v0.5 V4b (BIO_CE_V05_MODEL.md §10): every refusal is status "refused" with a code; a
            # stale revision (code stale_revision) is what "conflict" was.
            if status == "refused":
                return ("conflict" if content.get("code") == "stale_revision" else REJECTED), text
            return (status if status in (REJECTED, "conflict") else f"ok:{status}"), text
        if "unknown tool" in folded or "not found" in folded and "tool" in folded:
            return "unknown-tool", text
        if "validation error" in folded or "input should" in folded or "field required" in folded \
                or "missing required" in folded:
            return SCHEMA, text
        if "the request is invalid" in folded:
            return INVALID, text
        if "memory is unavailable in the requested scope" in folded:
            return UNAVAILABLE, text
        if "requested project and namespace are unavailable to this server" in folded:
            return "denied", text
        return "other", text

    def test_wrong_inputs_give_explicit_errors_and_change_nothing(self):
        args = ["-m", "bio_ce", "mcp-stdio", "--db", str(self.database), "--project", SCOPE.project,
                "--namespace", SCOPE.namespace, "--connection", self.grant.connection_id]
        params = StdioServerParameters(command=sys.executable, args=args,
                                       env={TOKEN_ENVIRONMENT_VARIABLE: self.token})
        cases = self.cases()
        before = self.data()
        errlog = tempfile.TemporaryFile(mode="w+t", encoding="utf-8")
        self.addCleanup(errlog.close)

        async def scenario():
            answers = []
            async with Client(stdio_client(params, errlog=errlog)) as client:
                for tool, arguments, _expected in cases:
                    try:
                        result = await asyncio.wait_for(client.call_tool(tool, arguments), timeout=30)
                        answers.append(self.kind(result))
                    except Exception as exc:  # noqa: BLE001 - the client itself refused or raised
                        answers.append(("raised:" + type(exc).__name__, str(exc)))
                    alive = await asyncio.wait_for(client.call_tool("bio_memory_search", {"query": "tea"}),
                                                   timeout=30)
                    answers[-1] = (*answers[-1], not alive.is_error)
                    answers[-1] = (*answers[-1], self.data() == before)
            return answers

        answers = asyncio.run(scenario())
        if PROBE:
            for (tool, arguments, expected), (kind, text, alive, same) in zip(cases, answers):
                shown = {k: (v[:20] + "…" if isinstance(v, str) and len(v) > 20 else v) for k, v in arguments.items()}
                print(f"[probe] {tool} {json.dumps(shown, ensure_ascii=False)[:120]} -> {kind} alive={alive} "
                      f"same={same} :: {text[:160]!r}")
        problems = []
        for (tool, arguments, expected), (kind, text, alive, same) in zip(cases, answers):
            label = f"{tool} {sorted(arguments)}"
            if not alive:
                problems.append(f"{label}: the server stopped answering")
            if not same:
                problems.append(f"{label}: the data changed")
            if "traceback" in text.casefold() or "memory storage is unavailable" in text.casefold():
                problems.append(f"{label}: a storage or internal error for a wrong input: {text[:200]}")
            if not PROBE and kind not in expected:
                problems.append(f"{label}: {kind} (expected {expected}): {text[:200]}")
            if kind == INVALID and "the request is invalid:" not in text.casefold():
                problems.append(f"{label}: an invalid request without the reason: {text[:200]}")
        self.assertEqual(problems, [])
        self.assertEqual(self.data(), before)

    def test_an_argument_the_tool_does_not_have_is_refused(self):
        # Rule change, v1.1 E-12 (owner 2026-12-05): the SDK drops arguments a tool doesn't declare, so a misspelled
        # argument (``spcae``) used to run as if it were not given. Now the call is refused, names the argument and
        # stores nothing; the same create without it is stored (positive control).
        args = ["-m", "bio_ce", "mcp-stdio", "--db", str(self.database), "--project", SCOPE.project,
                "--namespace", SCOPE.namespace, "--connection", self.grant.connection_id]
        params = StdioServerParameters(command=sys.executable, args=args,
                                       env={TOKEN_ENVIRONMENT_VARIABLE: self.token})
        errlog = tempfile.TemporaryFile(mode="w+t", encoding="utf-8")
        self.addCleanup(errlog.close)

        async def scenario():
            async with Client(stdio_client(params, errlog=errlog)) as client:
                first = await client.call_tool("bio_memory_create", _create(unexpected="x"))
                second = await client.call_tool("bio_memory_create", _create())
                return first, second

        before = self.data()
        first, second = asyncio.run(asyncio.wait_for(scenario(), timeout=60))
        self.assertTrue(first.is_error, first)
        self.assertEqual(self.kind(first)[0], INVALID, first)
        self.assertIn("'unexpected'", self.kind(first)[1])
        self.assertEqual(second.structured_content["status"], "created", second)
        self.assertEqual(len(self.data()["memories"]), len(before["memories"]) + 1)


if __name__ == "__main__":
    unittest.main()
