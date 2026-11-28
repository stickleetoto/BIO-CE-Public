# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""V5 split (move only; BIO_CE_V05_MODEL.md §9.3): the test of test_stabilization_paths_and_reviews.py for a feature
v0.5 removes (rejecting a queued review), moved here unchanged with a copy of the class's set-up and helper. The V5
delete commit deletes this file.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from bio_ce.auto_memory import AutoMemoryWriter, ReviewService
from bio_ce.control_store import ControlStore, MODE_AUTO_MEMORY, control_database_for
from bio_ce.desktop import DesktopMemoryService
from tests.integration.test_stabilization_paths_and_reviews import SCOPE


class DuplicateReviewRequestTests(unittest.TestCase):
    """A host that repeats the same uncertain proposal must not fill the queue with copies."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-dup-review-")
        self.database = Path(self.temp.name) / "data" / "memories.sqlite3"
        self.service = DesktopMemoryService(self.database)
        self.control = ControlStore(control_database_for(self.database))
        grant, _token = self.control.create_grant("codex", mode=MODE_AUTO_MEMORY)
        self.writer = AutoMemoryWriter(self.database, self.control, scope=SCOPE, connection_id=grant.connection_id)

    def tearDown(self) -> None:
        self.control.close()
        self.service.close()
        self.temp.cleanup()

    def propose(self, content="The user might prefer a standing desk in the afternoon."):
        return self.writer.create(title="Standing desk", content=content, category="preference",
                                  confidence="medium", evidence="inferred")

    def test_a_handled_proposal_can_be_proposed_again(self):
        # Rule change, V4b (§1.1): the handled item is one an earlier version queued; proposing it again now is
        # refused and does not reopen it.
        review_id = self.control.enqueue_review(host="codex", connection_id=None, kind="create",
                                                title="Standing desk", review_reason="inferred",
                                                content="The user might prefer a standing desk in the afternoon.")
        ReviewService(self.service._store, self.control, SCOPE).reject(review_id)
        again = self.propose()
        self.assertEqual(again["status"], "refused")
        self.assertEqual(self.control.pending_review_count(), 0)
