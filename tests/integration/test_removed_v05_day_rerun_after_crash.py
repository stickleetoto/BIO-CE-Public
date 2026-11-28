# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""V5 split (move only; BIO_CE_V05_MODEL.md §9.3): the tests of test_day_rerun_after_crash.py for a feature v0.5
removes (merging inbox items through a curation suggestion), moved here unchanged. The V5 delete commit deletes this
file.
"""

from __future__ import annotations

from datetime import timedelta
from unittest import mock

from bio_ce.control_store import ControlStoreError
from bio_ce.curation import MERGE, CurationError, CurationService, kept_scope
from tests.integration.test_day_rerun_after_crash import HOST, INBOX, NOW, _Crash, _Data


class MergeRerunTests(_Data):
    def setUp(self) -> None:
        super().setUp()
        self.service = CurationService(self.store, self.control, self.spaces)
        self.old = self.add("Deploys", "The team deploys on Fridays. Releases need a tag.", days=2)
        self.new = self.add("Deploys", "The team deploys on Fridays.", days=1)
        self.assertEqual(self.service.find(now=NOW), 1)
        (self.suggestion,) = self.service.suggestions()
        self.assertEqual(self.suggestion.action, MERGE)

    def add(self, title: str, content: str, *, days: int):
        recorded = (NOW - timedelta(days=days)).isoformat().replace("+00:00", "Z")
        revision = self.store.add(INBOX, title=title, content=content, source=HOST, recorded_at=recorded)
        self.control.inbox_seen(revision.memory_id)
        return revision

    def status(self) -> str:
        return self.control.curation_proposal(self.suggestion.proposal_id)["status"]

    def test_a_crash_inside_the_memories_part_changes_nothing_and_approving_again_works(self):
        with mock.patch.object(self.store, "move", side_effect=_Crash("stopped after the revise")):
            with self.assertRaises(_Crash):
                self.service.approve(self.suggestion.proposal_id)
        # Nothing of the merge is there: both items as they were, the suggestion still waiting.
        self.assertEqual(self.store.read(INBOX, self.new.memory_id).revision_id, self.new.revision_id)
        self.assertEqual(self.store.read(INBOX, self.old.memory_id).revision_id, self.old.revision_id)
        self.assertEqual(self.status(), "pending")
        self.service.find(now=NOW)
        self.assertEqual(self.status(), "pending")
        merged = self.service.approve(self.suggestion.proposal_id)
        self.assertEqual(merged.memory_id, self.new.memory_id)
        self.assertEqual(len(self.contents(INBOX)), 1)
        self.assertEqual(len(self.contents(kept_scope(INBOX))), 1)

    def test_a_crash_before_the_status_is_finished_by_the_next_find_and_can_be_undone(self):
        original = self.control.set_curation_proposal_status

        def status(proposal_id, value):
            if value == "approved":
                raise _Crash("stopped before the status was written")
            return original(proposal_id, value)

        with mock.patch.object(self.control, "set_curation_proposal_status", side_effect=status):
            with self.assertRaises(_Crash):
                self.service.approve(self.suggestion.proposal_id)
        self.assertEqual(self.status(), "pending")
        self.assertEqual(self.service.find(now=NOW), 0)  # no second suggestion for the same items
        self.assertEqual(self.status(), "approved")
        with self.assertRaises(Exception):
            self.service.approve(self.suggestion.proposal_id)  # it is not applied twice
        self.service.undo(self.suggestion.proposal_id)
        now_old = self.store.read(INBOX, self.old.memory_id)
        now_new = self.store.read(INBOX, self.new.memory_id)
        self.assertEqual((now_old.revision_id, now_old.content), (self.old.revision_id, self.old.content))
        self.assertEqual(now_new.content, self.new.content)
        self.assertEqual(self.contents(kept_scope(INBOX)), [])

    def test_a_suggestion_marked_stale_by_an_earlier_start_is_recovered_too(self):
        original = self.control.set_curation_proposal_status
        with mock.patch.object(self.control, "set_curation_proposal_status",
                               side_effect=lambda pid, value: (_ for _ in ()).throw(_Crash())
                               if value == "approved" else original(pid, value)):
            with self.assertRaises(_Crash):
                self.service.approve(self.suggestion.proposal_id)
        original(self.suggestion.proposal_id, "stale")  # what the night code's start did with it
        self.service.mark_stale()
        self.assertEqual(self.status(), "approved")

    def test_a_suggestion_whose_items_the_user_changed_still_goes_stale(self):
        # Positive control for the recovery: changed items are not mistaken for a finished approval.
        self.store.revise(INBOX, self.old.memory_id, expected_revision_id=self.old.revision_id, title="Deploys",
                          content="The team deploys on Thursdays now.", source=HOST)
        self.service.mark_stale()
        self.assertEqual(self.status(), "stale")
        with self.assertRaises((CurationError, ControlStoreError)):
            self.service.approve(self.suggestion.proposal_id)
