# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""LLM-only stage 2 (owner approval 2026-11-24, item F): undo what one AI connection wrote in a period.

The person picks a connection and a period and sees a preview first: for each memory that connection changed then,
what happens (back to the version before its first change in the period, or retracted when it made the memory), and
what is skipped and why: anything changed afterwards by someone else (or by the same connection outside the period)
is left alone and listed, never overwritten; inbox items have their own path (sort them in the inbox). Nothing
changes until the person confirms. Every change is a new revision (the history only grows) whose author is an undo
naming the batch. A batch can be undone as a whole, the same way (and that undo too); what changed since is skipped
and listed. Revisions written before authors were recorded are never picked (no guessing).

Synthetic data only.
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import time
import unittest

from bio_ce.authorship import REVERT, author_of
from bio_ce.auto_memory import AutoMemoryWriter
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope
from bio_ce.desktop import DesktopMemoryService

GENERAL = MemoryScope("bio-ce-personal", "default")
CLIENT = {"name": "codex-mcp-client", "version": "0.170.0"}


def now() -> datetime:
    return datetime.now(timezone.utc)


class _Fixture(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-bulk-", ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.database = Path(temp.name) / "data" / "memories.sqlite3"
        self.service = DesktopMemoryService(self.database)
        self.addCleanup(self.service.close)
        self.control = ControlStore(control_database_for(self.database))
        self.addCleanup(self.control.close)
        self.codex, _ = self.control.create_grant("codex")
        self.claude, _ = self.control.create_grant("claude")
        for grant in (self.codex, self.claude):
            self.control.set_mode(grant.connection_id, MODE_AUTO_MEMORY)
        # Before the period: the user's own memory, and one Codex wrote earlier.
        self.mine = self.service.add(title="Editor", content="The user edits in helix.", source_ref="t")
        self.earlier = self.write(self.codex, "Shell", "The user uses PowerShell 7.")
        time.sleep(0.05)
        self.start = now()
        time.sleep(0.05)

    def writer(self, grant) -> AutoMemoryWriter:
        return AutoMemoryWriter(self.database, self.control, scope=GENERAL, connection_id=grant.connection_id,
                                client=CLIENT)

    def write(self, grant, title: str, content: str) -> str:
        result = self.writer(grant).create(title=title, content=content, category="preference",
                                           confidence="high", evidence="user_stated")
        self.assertEqual(result["status"], "created", result)
        return result["memory_id"]

    def change(self, grant, memory_id: str, content: str) -> None:
        current = self.service.read(memory_id)
        result = self.writer(grant).update(memory_id=memory_id, expected_revision_id=current.revision_id,
                                           title=current.title, content=content, change_type="refinement",
                                           confidence="high", evidence="user_stated")
        self.assertIn(result["status"], ("updated", "revised"), result)

    def history(self) -> dict[str, list[tuple]]:
        found = {}
        for memory in self.service.list(limit=100):
            found[memory.memory_id] = [(r.revision_id, r.content) for r in self.service.history(memory.memory_id)]
        return found

    def contents(self) -> dict[str, str | None]:
        return {memory.memory_id: memory.content for memory in self.service.list(limit=100)}


class PreviewAndApplyTests(_Fixture):
    def setUp(self) -> None:
        super().setUp()
        self.made = self.write(self.codex, "Tabs", "The user indents with tabs.")          # made in the period
        self.change(self.codex, self.mine.memory_id, "The user edits in vim.")             # changed in the period
        self.change(self.codex, self.mine.memory_id, "The user edits in vim and helix.")   # twice
        self.contested = self.write(self.claude, "Theme", "The user likes dark themes.")
        self.change(self.codex, self.contested, "The user likes light themes.")
        self.change(self.claude, self.contested, "The user likes dark themes again.")    # someone changed it later
        self.change(self.codex, self.earlier, "The user uses PowerShell 7.5.")           # before-period memory
        time.sleep(0.05)
        self.end = now()

    def test_the_preview_says_what_happens_and_what_is_skipped_and_changes_nothing(self):
        before = self.history()
        plan = self.service.bulk_revert_preview(self.control, self.codex.connection_id, self.start, self.end)
        self.assertEqual(self.history(), before, "a preview changes nothing")
        actions = {item.memory_id: item for item in plan.items}
        self.assertEqual(actions[self.made].action, "retract", "Codex made it in the period")
        self.assertEqual(actions[self.mine.memory_id].action, "revert")
        self.assertEqual(actions[self.mine.memory_id].target_content, "The user edits in helix.",
                         "back to the version before Codex's first change in the period")
        self.assertEqual(actions[self.earlier].action, "revert")
        self.assertEqual(actions[self.earlier].target_content, "The user uses PowerShell 7.",
                         "its version from before the period (also Codex's) stays")
        skipped = {item.memory_id: item for item in plan.skipped}
        self.assertEqual(skipped[self.contested].reason, "changed_later")
        changed_by = skipped[self.contested].changed_by
        self.assertEqual((changed_by["kind"], changed_by["host"], changed_by["connection_id"]),
                         ("ai", "claude", self.claude.connection_id))
        self.assertNotIn(self.contested, actions)

    def test_apply_does_it_as_new_revisions_and_leaves_the_skipped_alone(self):
        plan = self.service.bulk_revert_preview(self.control, self.codex.connection_id, self.start, self.end)
        contested_before = self.history()[self.contested]
        result = self.service.bulk_revert_apply(self.control, plan)
        contents = self.contents()
        self.assertNotIn(self.made, contents, "the memory Codex made is retracted")
        self.assertEqual(contents[self.mine.memory_id], "The user edits in helix.")
        self.assertEqual(contents[self.earlier], "The user uses PowerShell 7.")
        self.assertEqual(self.history()[self.contested], contested_before, "skipped: untouched")
        self.assertEqual([item.memory_id for item in result.skipped], [self.contested])
        newest = self.service.history(self.mine.memory_id)[-1]
        self.assertEqual(author_of(newest)["kind"], REVERT)
        self.assertEqual(newest.source.metadata["bulk_revert"], result.batch_id)
        self.assertEqual(len(self.service.history(self.mine.memory_id)), 4, "the history only grows")
        self.service.restore_retracted(self.made)  # what it retracted can be brought back one by one too
        self.assertEqual(self.service.read(self.made).content, "The user indents with tabs.")

    def test_what_changed_between_the_preview_and_the_confirmation_is_skipped(self):
        plan = self.service.bulk_revert_preview(self.control, self.codex.connection_id, self.start, self.end)
        self.change(self.claude, self.mine.memory_id, "The user edits in zed.")
        result = self.service.bulk_revert_apply(self.control, plan)
        self.assertEqual(self.contents()[self.mine.memory_id], "The user edits in zed.")
        reasons = {item.memory_id: item.reason for item in result.skipped}
        self.assertEqual(reasons[self.mine.memory_id], "changed_since_preview")

    def test_a_batch_is_undone_as_a_whole_and_that_undo_too(self):
        before = self.contents()
        plan = self.service.bulk_revert_preview(self.control, self.codex.connection_id, self.start, self.end)
        done = self.service.bulk_revert_apply(self.control, plan)
        reverted = self.contents()
        undone = self.service.bulk_revert_undo(self.control, done.batch_id)
        self.assertEqual(self.contents(), before, "everything as before the batch (as new revisions)")
        self.assertEqual(undone.skipped, [])
        batches = {batch["batch_id"]: batch for batch in self.service.bulk_revert_batches(self.control)}
        self.assertEqual(batches[done.batch_id]["undone_by"], undone.batch_id)
        self.assertEqual(batches[undone.batch_id]["undoes"], done.batch_id)
        again = self.service.bulk_revert_undo(self.control, undone.batch_id)
        self.assertEqual(self.contents(), reverted, "the undo can be undone the same way")
        self.assertEqual(again.skipped, [])

    def test_an_undo_skips_what_changed_since_the_batch(self):
        plan = self.service.bulk_revert_preview(self.control, self.codex.connection_id, self.start, self.end)
        done = self.service.bulk_revert_apply(self.control, plan)
        self.change(self.claude, self.earlier, "The user uses PowerShell 7.4.")
        undone = self.service.bulk_revert_undo(self.control, done.batch_id)
        self.assertEqual([(item.memory_id, item.reason) for item in undone.skipped],
                         [(self.earlier, "changed_since_batch")])
        self.assertEqual(self.contents()[self.earlier], "The user uses PowerShell 7.4.")

    def test_a_period_before_any_write_or_another_connection_picks_nothing(self):
        plan = self.service.bulk_revert_preview(self.control, self.codex.connection_id,
                                                self.start - timedelta(days=2), self.start - timedelta(days=1))
        self.assertEqual((plan.items, plan.skipped), ([], []))
        plan = self.service.bulk_revert_preview(self.control, "conn_nobody", self.start, self.end)
        self.assertEqual((plan.items, plan.skipped), ([], []))


class InboxTests(_Fixture):
    def test_inbox_items_are_listed_as_skipped_not_reverted(self):
        # Rule change, v0.5 V4b (BIO_CE_V05_MODEL.md §1.1): the writer no longer saves to the inbox, so the inbox
        # item is one the v0.4 collect mode saved for this connection, with the source it wrote.
        from bio_ce.authorship import AUTHOR, ai_author
        from bio_ce.core.models import SourceProvenance
        from bio_ce.inbox import inbox_scope
        from bio_ce.storage.sqlite_store import SQLiteMemoryStore

        store = SQLiteMemoryStore(self.database)
        try:
            store.add(inbox_scope(GENERAL), title="Inbox", content="The user might like tea.", source=SourceProvenance(
                "ai-auto-memory", f"codex:{self.codex.connection_id}",
                {"host": "codex", "connection_id": self.codex.connection_id, "stage": "inbox", "guess": True,
                 AUTHOR: ai_author("codex", self.codex.connection_id, client=CLIENT)}))
        finally:
            store.close()
        time.sleep(0.05)
        plan = self.service.bulk_revert_preview(self.control, self.codex.connection_id, self.start, now())
        reasons = {item.reason for item in plan.skipped}
        self.assertEqual(plan.items, [])
        self.assertIn("inbox", reasons)


if __name__ == "__main__":
    unittest.main()
