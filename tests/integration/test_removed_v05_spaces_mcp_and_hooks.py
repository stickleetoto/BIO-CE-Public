# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""V5 split (move only; BIO_CE_V05_MODEL.md §9.3): the test of test_spaces_mcp_and_hooks.py for a feature v0.5 removes
(approving a queued review into its project space), moved here unchanged. The V5 delete commit deletes this file.
"""

from __future__ import annotations

from bio_ce.auto_memory import ReviewService
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from tests.integration.test_spaces_mcp_and_hooks import GENERAL, _SpaceFixture


class SpaceReviewAndBindingTests(_SpaceFixture):
    def test_a_queued_project_item_is_approved_into_its_own_space(self):
        # Rule change, v0.5 V4b (BIO_CE_V05_MODEL.md §1.1): a guess is refused now ...
        (refused,) = self.calls(("bio_memory_create", self.fact(space="Alpha App", evidence="inferred",
                                                               confidence="medium")))
        self.assertEqual(refused.structured_content["status"], "refused")
        self.assertEqual(self.control.reviews(), ())
        # ... so the queued project item is one the v0.4 writer queued, with the space it recorded.
        review_id = self.control.enqueue_review(
            host="codex", connection_id=self.grant.connection_id, kind="create", title="Alpha deploys",
            content="The user deploys Alpha App every Friday afternoon.", review_reason="inferred",
            metadata={"project": self.alpha.project, "namespace": "default"})
        item = self.control.review(review_id)
        self.assertEqual((item.metadata["project"], item.metadata["namespace"]), (self.alpha.project, "default"))
        store = SQLiteMemoryStore(self.database)
        try:
            revision = ReviewService(store, self.control, GENERAL).approve(item.review_id)
            self.assertEqual(revision.scope, self.alpha.curated)
        finally:
            store.close()
