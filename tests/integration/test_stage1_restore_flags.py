# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""LLM-only stage 1 (owner 2026-11-22: restore + the "wrong" flag + pending delivery; synthetic data only).

- Restore: a deleted (retracted) memory comes back as a new revision with the text it had before; history only
  grows; the author is an undo naming the revision put back. "Back to this version" does the same for a memory in use.
- The "wrong" flag: a person marks a memory wrong without touching its text. From that moment no connection recalls
  it (search and the session hooks leave it out); reading it by id still works and says it is flagged, so an AI can
  fix it. Any new revision ends the flag; so do the person clearing it and the AI recording that the user kept it.
  Forgetting the memory completely erases its flag and note.
- Pending: one question per conversation at most (the current topic first): bio_memory_pending gives one item, then
  nothing more in that conversation; the session-start hook adds the same single question.
"""

from __future__ import annotations

from contextlib import closing
import asyncio
from io import StringIO
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from mcp import Client

from bio_ce.authorship import author_of
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryNotFoundError, MemoryScope, SourceProvenance
from bio_ce.desktop import DesktopMemoryService
from bio_ce.host_hooks import SESSION_START, USER_PROMPT, HookRequest, run_hook
from bio_ce.mcp_server import create_mcp_server
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

GENERAL = MemoryScope("bio-ce-personal", "default")


def payload(result) -> dict:
    if getattr(result, "structured_content", None):
        return dict(result.structured_content)
    return json.loads(result.content[0].text)


class _Fixture(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-stage1-")
        self.addCleanup(temp.cleanup)
        self.database = Path(temp.name) / "data" / "memories.sqlite3"
        self.service = DesktopMemoryService(self.database)
        self.addCleanup(self.service.close)
        self.deploy = self.service.add(title="Deploy day", content="The user deploys on Fridays.", source_ref="t")
        self.editor = self.service.add(title="Editor", content="The user edits in helix.", source_ref="t")
        self.control = ControlStore(control_database_for(self.database))
        self.addCleanup(self.control.close)
        self.codex, self.codex_token = self.control.create_grant("codex")
        self.claude, self.claude_token = self.control.create_grant("claude")
        for grant in (self.codex, self.claude):
            self.control.set_mode(grant.connection_id, MODE_AUTO_MEMORY)

    def call(self, grant, token, steps):
        server, close = create_mcp_server(self.database, connection_id=grant.connection_id, token=token)
        self.addCleanup(close)

        async def run():
            async with Client(server, raise_exceptions=True) as client:
                return await steps(client)
        return asyncio.run(run())

    def search(self, grant, token, query: str) -> list[str]:
        async def steps(client):
            return payload(await client.call_tool("bio_memory_search", {"query": query}))
        return [hit["memory_id"] for hit in self.call(grant, token, steps)["results"]]


class RestoreTests(_Fixture):
    def test_a_deleted_memory_comes_back_with_its_text_as_an_undo(self):
        changed = self.service.revise(self.deploy, title="Deploy day", content="The user deploys on Thursdays.",
                                      source_ref="t")
        gone = self.service.retract(changed)
        back = self.service.restore_retracted(self.deploy.memory_id)
        self.assertEqual((back.title, back.content), ("Deploy day", "The user deploys on Thursdays."))
        self.assertEqual(author_of(back), {"kind": "revert", "reverted_to": changed.revision_id})
        self.assertEqual([r.revision_id for r in self.service.history(self.deploy.memory_id)][:3],
                         [self.deploy.revision_id, changed.revision_id, gone.revision_id], "history only grows")
        self.assertEqual(self.service.read(self.deploy.memory_id).revision_id, back.revision_id)

    def test_only_a_deleted_memory_can_be_restored_and_nothing_changes_otherwise(self):
        with self.assertRaises(MemoryNotFoundError):
            self.service.restore_retracted(self.deploy.memory_id)
        self.assertEqual(self.service.read(self.deploy.memory_id).revision_id, self.deploy.revision_id)

    def test_back_to_an_earlier_version_of_a_memory_in_use(self):
        changed = self.service.revise(self.deploy, title="Deploy day", content="Thursdays now.", source_ref="t")
        back = self.service.revert_to(self.deploy.memory_id, expected_revision_id=changed.revision_id,
                                      target_revision_id=self.deploy.revision_id)
        self.assertEqual(back.content, self.deploy.content)
        self.assertEqual(author_of(back), {"kind": "revert", "reverted_to": self.deploy.revision_id})


class WrongFlagTests(_Fixture):
    # Owner 2026-11-22 (dev9 review, a rule change): a new revision no longer ends the mark; only the resolve paths
    # do (the user says it is right / a fixed revision replaces it / it is retracted), each recording who closed it;
    # an AI's ordinary update of a marked memory is refused until the user was asked. No note field.

    def flag(self) -> None:
        self.service.flag_wrong(self.control, self.deploy.memory_id)

    def closed(self) -> dict:
        with closing(sqlite3.connect(self.control.path)) as raw:
            raw.row_factory = sqlite3.Row
            return dict(raw.execute("SELECT * FROM memory_flags WHERE memory_id = ? ORDER BY flag_id DESC",
                                    (self.deploy.memory_id,)).fetchone())

    def resolve(self, arguments: dict) -> dict:
        async def steps(client):
            return payload(await client.call_tool("bio_memory_resolve_flag",
                                                  {"memory_id": self.deploy.memory_id, **arguments}))
        return self.call(self.codex, self.codex_token, steps)

    def test_a_flagged_memory_leaves_every_connections_recall_at_once_and_its_text_is_untouched(self):
        self.assertIn(self.deploy.memory_id, self.search(self.codex, self.codex_token, "deploys Fridays"))
        self.flag()
        self.assertEqual(self.service.read(self.deploy.memory_id).revision_id, self.deploy.revision_id)
        for grant, token in ((self.codex, self.codex_token), (self.claude, self.claude_token)):
            with self.subTest(host=grant.host):
                self.assertNotIn(self.deploy.memory_id, self.search(grant, token, "deploys Fridays"))
                out = StringIO()
                run_hook(HookRequest(USER_PROMPT, grant.host, self.database, grant.connection_id, token),
                         StringIO(json.dumps({"session_id": f"s9-{grant.host}",
                                              "prompt": "When does the user deploy Fridays?"})), out)
                context = json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"]
                recalled, _sep, question = context.partition("marked wrong")
                self.assertNotIn("The user deploys on Fridays.", recalled, "not among the recalled memories")
                self.assertIn("The user deploys on Fridays.", question, "only as the one question about it")

        async def read(client):
            return payload(await client.call_tool("bio_memory_read", {"memory_id": self.deploy.memory_id}))
        found = self.call(self.codex, self.codex_token, read)
        self.assertEqual(found["flags"], ["wrong"])
        self.assertNotIn("flag_note", found, "no note field")

    def test_a_new_revision_does_not_end_the_mark(self):
        self.flag()
        self.service.revise(self.deploy, title="Deploy day", content="The user deploys on Thursdays.", source_ref="t")
        self.assertTrue(self.service.flag_of(self.control, self.deploy.memory_id))
        self.assertNotIn(self.deploy.memory_id, self.search(self.codex, self.codex_token, "deploys Thursdays"))

    def test_an_ai_update_of_a_marked_memory_is_refused_until_the_user_was_asked(self):
        self.flag()

        async def steps(client):
            return payload(await client.call_tool("bio_memory_update", {
                "memory_id": self.deploy.memory_id, "expected_revision_id": self.deploy.revision_id,
                "title": "Deploy day", "content": "The user deploys on Thursdays.", "change_type": "correction",
                "confidence": "high", "evidence": "user_stated"}))
        result = self.call(self.codex, self.codex_token, steps)
        self.assertEqual(result["status"], "rejected")
        self.assertIn("bio_memory_pending", " ".join(result["reasons"]))
        self.assertEqual(self.service.read(self.deploy.memory_id).revision_id, self.deploy.revision_id)

    def test_resolve_with_a_fixed_revision_writes_it_and_closes_the_mark_with_who(self):
        self.flag()
        result = self.resolve({"outcome": "fixed", "expected_revision_id": self.deploy.revision_id,
                               "title": "Deploy day", "content": "The user deploys on Thursdays.",
                               "confidence": "high", "evidence": "user_stated"})
        self.assertEqual(result["status"], "fixed")
        current = self.service.read(self.deploy.memory_id)
        self.assertEqual(current.content, "The user deploys on Thursdays.")
        flag = self.closed()
        self.assertEqual((flag["status"], flag["closed_by"], flag["closed_revision_id"]),
                         ("fixed", self.codex.connection_id, current.revision_id))
        self.assertIn(self.deploy.memory_id, self.search(self.claude, self.claude_token, "deploys Thursdays"))

    def test_resolve_kept_closes_the_mark_with_who(self):
        self.flag()
        self.assertEqual(self.resolve({"outcome": "kept"})["status"], "kept")
        flag = self.closed()
        self.assertEqual((flag["status"], flag["closed_by"]), ("kept", self.codex.connection_id))
        self.assertIn(self.deploy.memory_id, self.search(self.claude, self.claude_token, "deploys Fridays"))

    def test_resolve_retract_asks_for_the_retraction_and_the_mark_closes_when_it_is_retracted(self):
        from bio_ce.auto_memory import ReviewService
        from bio_ce.storage.sqlite_store import SQLiteMemoryStore

        self.flag()
        result = self.resolve({"outcome": "retract", "expected_revision_id": self.deploy.revision_id})
        self.assertEqual(result["status"], "retract_requested")
        self.assertEqual(self.closed()["status"], "open", "still out of recall while the user decides")
        store = SQLiteMemoryStore(self.database)
        self.addCleanup(store.close)
        ReviewService(store, self.control, self.service.scope).approve(int(result["review_id"]))
        flag = self.closed()
        self.assertEqual((flag["status"], flag["closed_by"]), ("retracted", "user_app"))

    def test_the_person_can_clear_it_and_is_recorded(self):
        self.flag()
        self.service.clear_flag(self.control, self.deploy.memory_id)
        self.assertEqual((self.closed()["status"], self.closed()["closed_by"]), ("cleared", "user_app"))
        self.assertIn(self.deploy.memory_id, self.search(self.codex, self.codex_token, "deploys Fridays"))

    def test_marks_go_into_a_backup_and_a_restore_keeps_the_marks_in_use(self):
        """Owner 2026-11-22 (where the mark is kept): a backup's copy of the connection file has the marks.
        Rule change, owner 2026-11-24 item 4: a restore now brings back marks open in the backup, but the current
        file's decision wins: a mark cleared since the backup stays cleared (test_restore_keeps_marks.py)."""
        backup = Path(self.database).parent / "backup-with-mark.sqlite3"
        self.flag()
        self.service.create_backup(backup)
        pair = backup.with_name(backup.stem + ".control.sqlite3")
        self.assertTrue(pair.is_file(), list(backup.parent.iterdir()))
        with closing(sqlite3.connect(pair)) as raw:
            self.assertEqual(raw.execute("SELECT COUNT(*) FROM memory_flags WHERE status = 'open'").fetchone()[0], 1)
        self.service.clear_flag(self.control, self.deploy.memory_id)
        self.service.restore_backup(backup, control=self.control)
        self.assertFalse(self.service.flag_of(self.control, self.deploy.memory_id),
                         "the cleared mark in use is not brought back by the restore")

    def test_forgetting_the_memory_erases_its_flag(self):
        self.flag()
        self.service.forget(self.service.read(self.deploy.memory_id), control=self.control)
        with closing(sqlite3.connect(self.control.path)) as raw:
            self.assertEqual(raw.execute("SELECT COUNT(*) FROM memory_flags").fetchone()[0], 0)


class PendingTests(_Fixture):
    def test_one_question_per_conversation_and_the_topic_first(self):
        self.service.flag_wrong(self.control, self.editor.memory_id)
        self.service.flag_wrong(self.control, self.deploy.memory_id)

        async def steps(client):
            first = payload(await client.call_tool("bio_memory_pending", {"topic": "when do we deploy?"}))
            second = payload(await client.call_tool("bio_memory_pending", {"topic": "which editor?"}))
            return first, second
        first, second = self.call(self.codex, self.codex_token, steps)
        (item,) = first["items"]
        self.assertEqual((item["kind"], item["memory_id"]), ("wrong", self.deploy.memory_id))
        self.assertNotIn("note", item)
        self.assertEqual(second["items"], [], "one question per conversation")

    def test_the_session_start_hook_brings_the_single_question(self):
        self.service.flag_wrong(self.control, self.deploy.memory_id)
        request = HookRequest(SESSION_START, "claude", self.database, self.claude.connection_id, self.claude_token)
        out = StringIO()
        run_hook(request, StringIO(json.dumps({"session_id": "s1", "cwd": "C:/work"})), out)
        context = json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"]
        self.assertIn("marked wrong", context)
        self.assertIn(self.deploy.memory_id, context)
        prompt = StringIO()
        run_hook(HookRequest(USER_PROMPT, "claude", self.database, self.claude.connection_id, self.claude_token),
                 StringIO(json.dumps({"session_id": "s1", "prompt": "deploy days?"})), prompt)
        self.assertNotIn("marked wrong", prompt.getvalue(), "the same conversation gets no second question")


if __name__ == "__main__":
    unittest.main()
