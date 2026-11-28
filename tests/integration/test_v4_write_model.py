# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v0.5 V4b (owner 2026-11-24; BIO_CE_V05_MODEL.md §1.1, §1.4, M10, M12, M16, M23): the write model.

- Only what the user stated or confirmed is stored; anything else, and a ``conflict`` the AI cannot settle, is
  refused with ``needs_user_confirmation`` and what to do next. Nothing waits for review and nothing goes to an inbox.
- ``confidence`` and ``category`` are recorded, never decide.
- A text with a local path is stored like any other (M12).
- Only this computer's current user profile folder becomes %USERPROFILE%; other users' and other devices' paths stay
  as they are, and "already there" / similar compare the text after that replacement (M23).
- "Already there" looks in every space the connection can read (Personal only when writing to Personal) and names
  the space (M16).
- ``space`` is required for bio_memory_create (M10); refusals share one shape with a code and ``next_step``.
Synthetic data only.
"""

from __future__ import annotations

import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

from mcp import Client

from bio_ce.auto_memory import AutoMemoryWriter
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.mcp_server import create_mcp_server
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from tests import legacy_v04

GENERAL = MemoryScope("bio-ce-personal", "default")
USER = SourceProvenance("user-entered", "t")
PROFILE = r"C:\Users\testperson"


def payload(result) -> dict:
    if getattr(result, "structured_content", None):
        return dict(result.structured_content)
    return json.loads(result.content[0].text)


class _Fixture(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-v4-write-")
        self.addCleanup(temp.cleanup)
        self.database = Path(temp.name) / "data" / "memories.sqlite3"
        SQLiteMemoryStore(self.database).close()
        self.control = ControlStore(control_database_for(self.database))
        self.addCleanup(self.control.close)
        self.alpha = self.control.create_space("Alpha App")
        self.grant, self.token = self.control.create_grant("codex")
        self.control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)
        patcher = mock.patch.dict(os.environ, {"USERPROFILE": PROFILE})
        patcher.start()
        self.addCleanup(patcher.stop)

    def writer(self, scope: MemoryScope = GENERAL) -> AutoMemoryWriter:
        return AutoMemoryWriter(self.database, self.control, scope=scope, connection_id=self.grant.connection_id)

    def create(self, content: str, *, title: str = "Fact", evidence: str = "user_stated", confidence: str = "high",
               category: str = "preference", scope: MemoryScope = GENERAL) -> dict:
        return self.writer(scope).create(title=title, content=content, category=category, confidence=confidence,
                                         evidence=evidence)

    def add(self, scope: MemoryScope, title: str, content: str):
        store = SQLiteMemoryStore(self.database)
        try:
            return store.add(scope, title=title, content=content, source=USER)
        finally:
            store.close()

    def current(self, scope: MemoryScope = GENERAL) -> list[tuple[str, str]]:
        store = SQLiteMemoryStore(self.database, read_only=True)
        try:
            return sorted((item.title, item.content) for item in store.list_current(scope, limit=100))
        finally:
            store.close()

    def audit(self) -> list[tuple[str, str, dict]]:
        with closing(sqlite3.connect(self.control.path)) as raw:
            rows = raw.execute("SELECT action, outcome, detail_json FROM audit_log ORDER BY entry_id").fetchall()
        return [(action, outcome, json.loads(detail)) for action, outcome, detail in rows]

    def assert_nothing_waits(self) -> None:
        self.assertEqual(self.control.reviews(), ())
        self.assertEqual(self.current(MemoryScope(GENERAL.project, GENERAL.namespace + ".inbox")), [])


class EvidenceTests(_Fixture):
    def test_anything_the_user_did_not_state_or_confirm_is_refused_with_a_next_step(self):
        for evidence in ("inferred", "external_content", "tool_output"):
            with self.subTest(evidence=evidence):
                result = self.create(f"The user might prefer dark mode ({evidence}).", evidence=evidence)
                self.assertEqual((result["status"], result["code"]), ("refused", "needs_user_confirmation"))
                self.assertIn("user_confirmed", result["next_step"])
        self.assertEqual(self.current(), [])
        self.assert_nothing_waits()
        codes = [detail.get("code") for action, outcome, detail in self.audit() if outcome == "rejected"]
        self.assertEqual(codes, ["needs_user_confirmation"] * 3)

    def test_a_conflict_is_refused_and_the_memory_stays(self):
        made = self.create("The user deploys on Fridays.")
        result = self.writer().update(memory_id=made["memory_id"], expected_revision_id=made["revision_id"],
                                      title="Fact", content="The user deploys on Mondays.", change_type="conflict",
                                      confidence="high", evidence="user_stated")
        self.assertEqual((result["status"], result["code"]), ("refused", "needs_user_confirmation"))
        self.assertIn("user_confirmed", result["next_step"])
        self.assertEqual(self.current(), [("Fact", "The user deploys on Fridays.")])
        self.assert_nothing_waits()

    def test_confidence_and_category_never_decide(self):
        cases = [("medium", "preference", "The user reads release notes every Monday."),
                 ("low", "preference", "The user keeps a changelog for every project."),
                 ("high", "correction", "The user's build machine runs Windows 11."),
                 ("high", "preference", "The user's password policy is twelve characters at least.")]
        for confidence, category, content in cases:
            with self.subTest(confidence=confidence, category=category):
                result = self.create(content, title=content[:20], confidence=confidence, category=category)
                self.assertEqual(result["status"], "created", result)
        self.assert_nothing_waits()

    def test_collect_mode_setting_no_longer_routes_to_an_inbox(self):
        # v0.5 V5 (owner 2026-11-28): "a setting value an old version left is ignored". The row says "collect" as an
        # earlier version left it (tests.legacy_v04); the write is an ordinary one and the value stays as it was.
        legacy_v04.leave_collect_mode(self.control, self.grant.connection_id)
        result = self.create("The user prefers short commit messages.")
        self.assertEqual(result["status"], "created")
        self.assertNotIn("stage", result)
        self.assertEqual(self.current(), [("Fact", "The user prefers short commit messages.")])
        self.assert_nothing_waits()
        self.assertEqual(legacy_v04.save_mode_left(self.control, self.grant.connection_id), "collect")

    def test_secret_and_stale_revision_refusals_share_one_shape(self):
        secret = self.create("The deploy token is ghp_" + "A1b2C3d4" * 5)
        self.assertEqual((secret["status"], secret["code"]), ("refused", "refused_content"))
        self.assertIn("next_step", secret)
        made = self.create("The user deploys the app on Fridays.")
        self.writer().update(memory_id=made["memory_id"], expected_revision_id=made["revision_id"], title="Fact",
                             content="The user deploys the app on Thursdays.", change_type="correction",
                             confidence="high", evidence="user_stated")
        stale = self.writer().update(memory_id=made["memory_id"], expected_revision_id=made["revision_id"],
                                     title="Fact", content="The user deploys the app on Mondays.",
                                     change_type="correction", confidence="high", evidence="user_stated")
        self.assertEqual((stale["status"], stale["code"]), ("refused", "stale_revision"))
        self.assertIn("current_revision_id", stale)
        self.assertIn("Read it again", stale["next_step"])


class PathTests(_Fixture):
    def test_a_text_with_a_local_path_is_stored_in_the_space_asked_for(self):
        result = self.create(r"The user keeps the project at D:\work\alpha and builds there.")
        self.assertEqual(result["status"], "created", result)
        self.assertEqual(self.current(), [("Fact", r"The user keeps the project at D:\work\alpha and builds there.")])
        self.assertEqual(self.current(PERSONAL_SPACE.inbox), [])
        self.assert_nothing_waits()

    def test_only_the_current_user_profile_folder_is_replaced(self):
        mine = self.create(PROFILE + r"\code\alpha holds the user's Alpha checkout.", title="Mine")
        other = self.create(r"C:\Users\someone\code\beta holds a colleague's Beta checkout.", title="Other")
        device = self.create(r"/home/ci/build holds the build agent's checkout on the server.", title="Device")
        for result in (mine, other, device):
            self.assertEqual(result["status"], "created", result)
        self.assertTrue(mine.get("paths_redacted"))
        self.assertNotIn("paths_redacted", other)
        self.assertEqual(dict(self.current()), {
            "Mine": r"%USERPROFILE%\code\alpha holds the user's Alpha checkout.",
            "Other": r"C:\Users\someone\code\beta holds a colleague's Beta checkout.",
            "Device": r"/home/ci/build holds the build agent's checkout on the server.",
        })

    def test_already_there_and_similar_compare_the_replaced_text(self):
        self.add(GENERAL, "Repo", r"%USERPROFILE%\code\alpha holds the Alpha checkout.")
        again = self.create(PROFILE + r"\code\alpha holds the Alpha checkout.", title="Repo")
        self.assertEqual(again["status"], "already_exists", again)
        near = self.create(PROFILE + r"\code\alpha holds the Alpha checkout today.", title="Repo")
        self.assertEqual(near["status"], "created", near)
        self.assertEqual(len(near["similar"]), 1)


class ScopeTests(_Fixture):
    def test_the_same_text_in_another_readable_space_is_already_there_with_its_space(self):
        existing = self.add(self.alpha.curated, "Build", "Alpha builds with the release script.")
        result = self.create("Alpha builds with the release script.", title="Build")
        self.assertEqual((result["status"], result["memory_id"]), ("already_exists", existing.memory_id))
        self.assertEqual(result["existing_space"], "Alpha App")
        self.assertIn("bio_memory_move", result["next_step"])
        self.assertEqual(self.current(), [])

    def test_similar_memories_in_other_spaces_are_named_with_their_space(self):
        self.add(self.alpha.curated, "Build", "Alpha builds with the release script on Fridays.")
        result = self.create("Alpha builds with the release script on Mondays.", title="Build")
        self.assertEqual(result["status"], "created")
        self.assertEqual([item["space"] for item in result["similar"]], ["Alpha App"])

    def test_personal_is_looked_at_only_when_writing_to_personal(self):
        self.control.set_personal_enabled(True)
        self.control.set_personal_access(self.grant.connection_id, can_read=True, can_write=True)
        self.add(PERSONAL_SPACE.curated, "Health", "The user takes a walk after lunch every day.")
        general = self.create("The user takes a walk after lunch every day.", title="Health")
        self.assertEqual(general["status"], "created", general)
        self.assertNotIn("similar", general)
        self.add(GENERAL, "Tea", "The user drinks green tea in the afternoon.")
        personal = self.create("The user drinks green tea in the afternoon.", title="Tea",
                               scope=PERSONAL_SPACE.curated)
        self.assertEqual((personal["status"], personal["existing_space"]), ("already_exists", "General"))

    def test_a_space_the_connection_cannot_read_is_not_looked_at(self):
        self.control.set_connection_settings(self.grant.connection_id, all_projects=False)
        self.add(self.alpha.curated, "Build", "Alpha builds with the release script.")
        result = self.create("Alpha builds with the release script.", title="Build")
        self.assertEqual(result["status"], "created", result)
        self.assertNotIn("similar", result)


class McpTests(_Fixture):
    def call(self, tool: str, arguments: dict) -> dict:
        server, close = create_mcp_server(self.database, connection_id=self.grant.connection_id, token=self.token)
        self.addCleanup(close)

        async def run():
            async with Client(server, raise_exceptions=False) as client:
                return await client.call_tool(tool, arguments)
        return payload(asyncio.run(run()))

    def arguments(self, **extra) -> dict:
        return {"title": "Units", "content": "The user prefers metric units.", "category": "preference",
                "confidence": "high", "evidence": "user_stated", **extra}

    def test_create_without_space_is_refused_with_the_space_list(self):
        result = self.call("bio_memory_create", self.arguments())
        self.assertEqual((result["status"], result["code"]), ("refused", "space_required"))
        self.assertIn("General", result["suggested_spaces"])
        self.assertIn("Alpha App", result["suggested_spaces"])
        self.assertIn("space=", result["next_step"])
        self.assertEqual(self.current(), [])
        self.assertEqual(self.call("bio_memory_create", self.arguments(space="General"))["status"], "created")

    def test_statuses_are_created_already_exists_and_refused(self):
        self.assertEqual(self.call("bio_memory_create", self.arguments(space="General"))["status"], "created")
        again = self.call("bio_memory_create", self.arguments(space="General"))
        self.assertEqual(again["status"], "already_exists")
        guess = self.call("bio_memory_create", self.arguments(space="General", evidence="inferred",
                                                              content="The user may like imperial units."))
        self.assertEqual((guess["status"], guess["code"]), ("refused", "needs_user_confirmation"))
        self.assertIn("message", guess)


if __name__ == "__main__":
    unittest.main()
