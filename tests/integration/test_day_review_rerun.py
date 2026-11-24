# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""DAY 2026-11-19 (after the spare list, like item B): approving a review item again after a crash.

ReviewService.approve writes the memory (memories.sqlite3) and then marks the item approved (control.sqlite3). A
crash between the two leaves the item pending although its change is made. Approving it again used to add the same
memory a second time (create), or mark it failed with "the memory changed after this request" although the user's
approval was applied (update). Now an item whose change is already in the memories file is finished instead,
and a locked control file fails the approval before anything is written. Synthetic data only.
"""

from __future__ import annotations

from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock

from bio_ce.auto_memory import AutoMemoryWriter, ReviewService
from bio_ce.control_store import MODE_AUTO_MEMORY, REVIEW_APPROVED, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

SCOPE = MemoryScope("bio-ce-personal", "default")
USER = SourceProvenance("user-entered", "day-review")


class _Crash(RuntimeError):
    """Stands in for the process ending here."""


class ReviewRerunTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-day-review-")
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "data" / "memories.sqlite3"
        self.store = SQLiteMemoryStore(self.database)
        self.addCleanup(self.store.close)
        self.seed = self.store.add(SCOPE, title="Seed note", content="The user drinks green tea in the morning.",
                                   source=USER)
        self.control = ControlStore(control_database_for(self.database))
        self.addCleanup(self.control.close)
        grant, _token = self.control.create_grant("codex")
        self.control.set_mode(grant.connection_id, MODE_AUTO_MEMORY)
        self.writer = AutoMemoryWriter(self.database, self.control, scope=SCOPE, connection_id=grant.connection_id)
        self.reviews = ReviewService(self.store, self.control, SCOPE)

    def queue_create(self) -> int:
        # A local path sends a create to the review queue.
        result = self.writer.create(title="Project folder", content=r"The project lives in D:\work\atlas\src.",
                                    category="work_context", confidence="high", evidence="user_stated")
        self.assertEqual(result["status"], "queued_for_review", result)
        return result["review_id"]

    def queue_update(self) -> int:
        result = self.writer.update(memory_id=self.seed.memory_id, expected_revision_id=self.seed.revision_id,
                                    title="Seed note", content="The user drinks green tea at night.",
                                    change_type="conflict", confidence="medium", evidence="user_stated")
        self.assertEqual(result["status"], "queued_for_review", result)
        return result["review_id"]

    def crash_before_the_mark(self, review_id: int) -> None:
        with mock.patch.object(self.control, "resolve_review", side_effect=_Crash("stopped before the mark")):
            with self.assertRaises(_Crash):
                self.reviews.approve(review_id)
        self.assertEqual(self.control.review(review_id).status, "pending")

    def test_approving_a_create_again_after_a_crash_adds_it_once(self):
        review_id = self.queue_create()
        self.crash_before_the_mark(review_id)
        again = self.reviews.approve(review_id)
        stored = [r for r in self.store.list_current(SCOPE, limit=50) if r.title == "Project folder"]
        self.assertEqual(len(stored), 1, "the approved memory was added twice")
        self.assertEqual(again.memory_id, stored[0].memory_id)
        self.assertEqual(self.control.review(review_id).status, REVIEW_APPROVED)

    def test_approving_an_update_again_after_a_crash_is_approved_not_failed(self):
        review_id = self.queue_update()
        self.crash_before_the_mark(review_id)
        again = self.reviews.approve(review_id)
        current = self.store.read(SCOPE, self.seed.memory_id)
        self.assertEqual(current.content, "The user drinks green tea at night.")
        self.assertEqual(again.revision_id, current.revision_id)
        self.assertEqual(len(self.store.history(SCOPE, self.seed.memory_id)), 2)  # revised once
        self.assertEqual(self.control.review(review_id).status, REVIEW_APPROVED)

    def test_approving_a_retraction_again_after_a_crash_erases_what_was_kept_for_it(self):
        from bio_ce.desktop import DesktopMemoryService
        from bio_ce.inbox import inbox_scope, kept_scope

        inbox = inbox_scope(SCOPE)
        desktop = DesktopMemoryService(self.database)
        self.addCleanup(desktop.close)
        item = self.store.add(inbox, title="Ramen", content="The user likes miso ramen. kept-marker-7f3",
                              source=SourceProvenance("ai-host-auto-memory", "codex:test", {"stage": "inbox"}))
        self.control.inbox_seen(item.memory_id)
        memory = desktop.move_inbox(self.control, item.memory_id, title="Ramen",
                                    content="The user likes miso ramen.")
        self.assertEqual([r.memory_id for r in self.store.list_current(kept_scope(inbox), limit=10)],
                         [item.memory_id])  # the inbox copy is kept for it
        # Rule change, v0.5 V1 (owner 2026-11-24): an AI tool now retracts at once, so the waiting request is one an
        # earlier version queued (it waits for the migration); approving it must still erase what was kept for it.
        review_id = self.control.enqueue_review(
            host="codex", connection_id=None, kind="retract", title=memory.title, content=None,
            review_reason="retraction always needs the user's approval", memory_id=memory.memory_id,
            expected_revision_id=memory.revision_id)
        with mock.patch("bio_ce.auto_memory.erase_kept_for", side_effect=_Crash("stopped after the retraction")):
            with self.assertRaises(_Crash):
                self.reviews.approve(review_id)
        self.assertEqual(self.control.review(review_id).status, "pending")
        self.reviews.approve(review_id)
        self.assertEqual(self.control.review(review_id).status, REVIEW_APPROVED)
        self.assertEqual(self.store.list_current(kept_scope(inbox), limit=10), ())  # erased this time
        self.assertEqual(len(self.store.retracted_history(SCOPE, memory.memory_id)), 2)  # retracted once

    def test_a_real_change_meanwhile_still_fails_the_update(self):
        # Positive control: a memory the user changed after the request is still refused, not taken as applied.
        review_id = self.queue_update()
        self.store.revise(SCOPE, self.seed.memory_id, expected_revision_id=self.seed.revision_id, title="Seed note",
                          content="The user drinks black tea now.", source=USER)
        with self.assertRaises(Exception):
            self.reviews.approve(review_id)
        self.assertEqual(self.store.read(SCOPE, self.seed.memory_id).content, "The user drinks black tea now.")
        self.assertEqual(self.control.review(review_id).status, "failed")

    def test_a_locked_control_file_fails_the_approval_before_the_memory_is_written(self):
        review_id = self.queue_create()
        connection = sqlite3.connect(str(control_database_for(self.database)), timeout=30, isolation_level=None,
                                     check_same_thread=False)
        connection.execute("BEGIN IMMEDIATE")

        def release() -> None:
            time.sleep(6.5)
            connection.execute("ROLLBACK")
            connection.close()

        holder = threading.Thread(target=release, daemon=True)
        holder.start()
        try:
            with self.assertRaises(sqlite3.OperationalError):
                self.reviews.approve(review_id)
        finally:
            holder.join(timeout=30)
        self.assertEqual([r.title for r in self.store.list_current(SCOPE, limit=50)], ["Seed note"])
        self.assertEqual(self.control.review(review_id).status, "pending")
        self.reviews.approve(review_id)  # and afterwards it goes through
        self.assertEqual(self.control.review(review_id).status, REVIEW_APPROVED)


if __name__ == "__main__":
    unittest.main()
