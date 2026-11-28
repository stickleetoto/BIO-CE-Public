# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""V5 split (move only; BIO_CE_V05_MODEL.md §9.3): the tests of test_forget_completely.py for a feature v0.5 removes
(the review queue: reviews that target a forgotten memory, a memory made from an approved review), moved here unchanged
with copies of the class's set-up and helpers they use. The V5 delete commit deletes this file.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
import uuid

from bio_ce.control_store import REVIEW_FAILED, REVIEW_PENDING, ControlStore, control_database_for
from bio_ce.desktop import DesktopMemoryService
from bio_ce.inbox import kept_scope
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.storage.backup import pair_path
from tests.integration.test_backup_pair_and_discard import file_bytes
from tests.integration.test_forget_completely import HOST, INBOX, WHERE, mark


class ForgetCompletelyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-forget-")
        self.root = Path(self.temp.name)
        self.database = self.root / "data" / "memories.sqlite3"
        self.service = DesktopMemoryService(self.database)
        self.control = ControlStore(control_database_for(self.database))

    def tearDown(self) -> None:
        self.service.close()
        self.control.close()
        self.temp.cleanup()

    @property
    def spaces(self):
        return (*self.control.spaces(), PERSONAL_SPACE)

    def curation(self):
        return self.service.curation(self.control, self.spaces)

    def host_saves(self, title: str, content: str, recorded: str = "2026-11-10T10:00:00Z") -> str:
        revision = self.service._store.add(INBOX, title=title, content=content, source=HOST, recorded_at=recorded)
        self.control.inbox_seen(revision.memory_id)
        return revision.memory_id

    def kept(self) -> list[str]:
        return [r.memory_id for r in self.service._store.list_current(kept_scope(INBOX), limit=100)]

    def files(self) -> list[Path]:
        backup = self.service.create_backup(self.root / f"after-{uuid.uuid4().hex[:6]}.sqlite3")
        return [self.database, control_database_for(self.database), backup, pair_path(backup)]

    def assert_gone(self, *needles: str) -> None:
        for path in self.files():
            data = file_bytes(path)
            for needle in needles:
                self.assertNotIn(needle.encode("utf-8"), data, f"{needle} is still in {path.name}")

    def build(self) -> tuple:
        """A memory whose text (``said``) is in two revisions, kept inbox items (an approved suggestion and a move),
        the suggestion's draft, a pending review that targets it, and an audit title. ``moved`` is only in the inbox
        item that was moved into it."""
        said, moved, other = mark(), mark(), mark()
        self.host_saves("Tabs", f"The user prefers tabs over spaces in Go code. {said}", "2026-11-01T10:00:00Z")
        self.host_saves("Tabs", f"The user prefers tabs over spaces in Go code. {said}")
        self.curation().find()
        (keep,) = self.curation().suggestions()
        memory = self.curation().approve(keep.proposal_id, content=f"The user prefers tabs in Go code. {said}")
        item = self.host_saves("Tabs in C", f"The user also prefers tabs in C code. {moved}")
        memory = self.service.move_inbox(self.control, item, title="Tabs",
                                         content=f"The user prefers tabs in Go and C code. {said}", update=memory)
        self.assertEqual(len(self.kept()), 3)
        target = self.control.enqueue_review(
            host="codex", connection_id=None, kind="update", title=f"Tabs {said}",
            content=f"The user prefers tabs everywhere. {said}", review_reason="test", memory_id=memory.memory_id,
            expected_revision_id=memory.revision_id, metadata={"evidence": f"the user said {said}", **WHERE})
        untouched = self.control.enqueue_review(
            host="codex", connection_id=None, kind="create", title="Coffee",
            content=f"The user drinks coffee. {other}", review_reason="test", metadata=WHERE)
        self.control.record(host="codex", connection_id=None, action="update", outcome="queued",
                            memory_id=memory.memory_id, title=f"Tabs {said}", detail={"review_id": target})
        return memory, said, moved, other, target, untouched

    def test_reviews_that_target_the_memory_fail_with_blank_text_and_others_stay(self):
        memory, said, _moved, other, target, untouched = self.build()
        self.service.forget(self.service.read(memory.memory_id), control=self.control)
        closed = self.control.review(target)
        self.assertEqual((closed.status, closed.title, closed.content), (REVIEW_FAILED, "", None))
        self.assertEqual(closed.resolution, "the memory was forgotten")
        self.assertNotIn(said, str(dict(closed.metadata)))
        self.assertEqual(dict(closed.metadata), WHERE)  # the space stays, for the record
        kept = self.control.review(untouched)
        self.assertEqual((kept.status, kept.title, kept.content), (REVIEW_PENDING, "Coffee",
                                                                   f"The user drinks coffee. {other}"))

    def test_a_memory_made_from_an_approved_review_takes_that_review_text_with_it(self):
        said = mark()
        review_id = self.control.enqueue_review(
            host="codex", connection_id=None, kind="create", title=f"Editor {said}",
            content=f"The user edits in helix. {said}", review_reason="test", metadata=WHERE)
        self.control.record(host="codex", connection_id=None, action="create", outcome="queued",
                            title=f"Editor {said}", detail={"review_id": review_id, "reason": f"said {said}"})
        memory = self.service.approve_review(self.control, review_id)
        self.assertIn(said.encode(), file_bytes(control_database_for(self.database)))  # positive control
        result = self.service.forget(memory, control=self.control)
        self.assertEqual(result.reviews, 1)
        approved = self.control.review(review_id)
        self.assertEqual((approved.status, approved.title, approved.content), ("approved", "", None))
        self.assert_gone(said)
