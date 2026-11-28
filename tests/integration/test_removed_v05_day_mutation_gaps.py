# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""V5 split (move only; BIO_CE_V05_MODEL.md §9.3): the tests of test_day_mutation_gaps.py for features v0.5 removes
(curation suggestions, inbox discard), moved here unchanged. The V5 delete commit deletes this file.
"""

from __future__ import annotations

from pathlib import Path
from unittest import mock

from bio_ce.control_store import control_database_for
from bio_ce.core.models import SourceProvenance
from bio_ce.curation import MERGE, UPDATE_EXISTING, CurationError, CurationService, kept_scope
from tests.integration.test_day_mutation_gaps import GENERAL, HOST, INBOX, NOW, USER, _Data, day


class CurationGapTests(_Data):
    def setUp(self) -> None:
        super().setUp()
        self.service = CurationService(self.store, self.control, self.spaces)

    def inbox(self, title: str, content: str, *, recorded: str | None = None):
        revision = self.store.add(INBOX, title=title, content=content, source=HOST, recorded_at=recorded or day(1))
        self.control.inbox_seen(revision.memory_id)
        return revision

    def kept(self) -> list[str]:
        return sorted(r.memory_id for r in self.store.list_current(kept_scope(INBOX), limit=100))

    def merge(self):
        old = self.inbox("Deploys", "The team deploys on Fridays. Releases need a tag.", recorded=day(2))
        new = self.inbox("Deploys", "The team deploys on Fridays.", recorded=day(1))
        self.service.find(now=NOW)
        (suggestion,) = self.service.suggestions()
        self.assertEqual(suggestion.action, MERGE)
        return old, new, suggestion

    def update_existing(self):
        current = self.store.add(GENERAL, title="Coffee", content="The user drinks two cups of coffee every morning.",
                                 source=USER)
        item = self.inbox("Coffee", "The user now drinks one cup of coffee every morning and green tea after lunch.")
        self.service.find(now=NOW)
        (suggestion,) = self.service.suggestions()
        self.assertEqual(suggestion.action, UPDATE_EXISTING)
        return current, item, suggestion

    # approve ----------------------------------------------------------------------------------------------

    def test_an_empty_title_or_text_is_refused_before_anything_changes(self):
        # Mutants 65 (or -> and) and 66 (the raise removed): the store would refuse it later with another error.
        old, new, suggestion = self.merge()
        for title, content in (("", "Some text."), ("Deploys", "   "), ("  ", "")):
            with self.subTest(title=title, content=content):
                with self.assertRaises(CurationError) as raised:
                    self.service.approve(suggestion.proposal_id, title=title, content=content)
                self.assertIn("can't be empty", str(raised.exception))
        self.assertEqual(self.store.read(INBOX, new.memory_id).revision_id, new.revision_id)
        self.assertEqual(self.kept(), [])
        self.assertEqual(self.control.curation_proposal(suggestion.proposal_id)["status"], "pending")

    def test_updating_a_memory_keeps_the_items_it_already_kept(self):
        # Mutants 73, 78, 84, 85: "before" must be the target memory, so its earlier kept list carries over and a
        # later delete of the memory still erases every item kept for it.
        current, item, suggestion = self.update_existing()
        earlier = self.inbox("Earlier", "An item kept for the coffee memory by an earlier move.")
        self.store.move(INBOX, kept_scope(INBOX), [earlier.memory_id])
        marked = self.store.revise(GENERAL, current.memory_id, expected_revision_id=current.revision_id,
                                   title=current.title, content=current.content or "",
                                   source=SourceProvenance("user-entered", "test", {"kept": [earlier.memory_id]}))
        self.control.set_curation_proposal_status(suggestion.proposal_id, "stale")  # the target changed: find again
        self.service.find(now=NOW)
        (again,) = self.service.suggestions()
        self.assertEqual((again.action, again.target), (UPDATE_EXISTING, (current.memory_id, marked.revision_id)))
        updated = self.service.approve(again.proposal_id)
        self.assertEqual(sorted(updated.source.metadata["kept"]), sorted([earlier.memory_id, item.memory_id]))

    def test_a_merge_marks_only_the_items_it_moved_as_kept(self):
        old, new, suggestion = self.merge()
        merged = self.service.approve(suggestion.proposal_id)
        self.assertEqual(merged.memory_id, new.memory_id)
        self.assertEqual(merged.source.metadata["kept"], [old.memory_id])
        self.assertEqual(self.kept(), [old.memory_id])

    # undo -------------------------------------------------------------------------------------------------

    def test_undo_of_a_suggestion_that_does_not_exist(self):
        # Mutant 104: without the raise the undo goes on with nothing to undo.
        with self.assertRaises(CurationError):
            self.service.undo(999_999)

    def test_undo_of_a_suggestion_that_was_never_approved_changes_nothing(self):
        # Mutant 98.
        old, new, suggestion = self.merge()
        with self.assertRaises(CurationError) as raised:
            self.service.undo(suggestion.proposal_id)
        self.assertIn("isn't an approved one", str(raised.exception))
        self.assertEqual(self.control.curation_proposal(suggestion.proposal_id)["status"], "pending")
        self.assertEqual(self.store.read(INBOX, new.memory_id).revision_id, new.revision_id)

    def test_undo_when_the_space_is_gone_changes_nothing(self):
        # Mutant 100.
        old, new, suggestion = self.merge()
        merged = self.service.approve(suggestion.proposal_id)
        without = CurationService(self.store, self.control, [space for space in self.spaces
                                                              if space.space_id != suggestion.space_id])
        with self.assertRaises(CurationError) as raised:
            without.undo(suggestion.proposal_id)
        self.assertIn("space of this suggestion is gone", str(raised.exception))
        self.assertEqual(self.store.read(INBOX, new.memory_id).revision_id, merged.revision_id)
        self.assertEqual(self.kept(), [old.memory_id])

    def test_undo_when_a_kept_item_is_gone_changes_nothing(self):
        # Mutant 110: without the check the result got its old text back while the item never returned.
        old, new, suggestion = self.merge()
        merged = self.service.approve(suggestion.proposal_id)
        self.store.purge(kept_scope(INBOX), [old.memory_id])  # what an earlier version did
        with self.assertRaises(CurationError) as raised:
            self.service.undo(suggestion.proposal_id)
        self.assertIn("no longer has the items", str(raised.exception))
        self.assertEqual(self.store.read(INBOX, new.memory_id).revision_id, merged.revision_id)
        self.assertEqual(self.control.curation_proposal(suggestion.proposal_id)["status"], "approved")

    # mark_stale after a crash (item B) ------------------------------------------------------------------------

    def test_a_finished_merge_whose_result_was_edited_before_the_restart_goes_stale(self):
        # Mutant 128 (or -> and in _applied): no result carries the mark, which must not be read as applied.
        old, new, suggestion = self.merge()
        original = self.control.set_curation_proposal_status

        def status(proposal_id, value):
            if value == "approved":
                raise RuntimeError("stopped before the status")
            return original(proposal_id, value)

        with mock.patch.object(self.control, "set_curation_proposal_status", side_effect=status):
            with self.assertRaises(RuntimeError):
                self.service.approve(suggestion.proposal_id)
        merged = self.store.read(INBOX, new.memory_id)
        self.store.revise(INBOX, new.memory_id, expected_revision_id=merged.revision_id, title="Deploys",
                          content="Edited by the user.", source=HOST)  # HOST carries no suggestion mark
        self.service.mark_stale()
        self.assertEqual(self.control.curation_proposal(suggestion.proposal_id)["status"], "stale")


    # approve: the freshness checks ---------------------------------------------------------------------------

    def test_approving_after_the_target_memory_changed_is_refused_and_stale(self):
        # Mutant 162 (_current: a changed target counted as current).
        current, item, suggestion = self.update_existing()
        edited = self.store.revise(GENERAL, current.memory_id, expected_revision_id=current.revision_id,
                                   title="Coffee", content="Edited by the user meanwhile.", source=USER)
        with self.assertRaises(CurationError):
            self.service.approve(suggestion.proposal_id)
        self.assertEqual(self.control.curation_proposal(suggestion.proposal_id)["status"], "stale")
        self.assertEqual(self.store.read(GENERAL, current.memory_id).revision_id, edited.revision_id)
        self.assertEqual(self.store.read(INBOX, item.memory_id).revision_id, item.revision_id)

    def test_approving_after_an_item_was_discarded_is_refused_and_stale(self):
        # Mutant 160 (_current: a missing item counted as current).
        from bio_ce.inbox import discard_inbox_items

        old, new, suggestion = self.merge()
        discard_inbox_items(self.store, self.control, INBOX, [old.memory_id])
        with self.assertRaises(CurationError):
            self.service.approve(suggestion.proposal_id)
        self.assertEqual(self.control.curation_proposal(suggestion.proposal_id)["status"], "stale")
        self.assertEqual(self.store.read(INBOX, new.memory_id).revision_id, new.revision_id)

    def test_approving_when_the_space_is_gone_is_refused(self):
        # Mutant 153 (_current: a missing space counted as current).
        old, new, suggestion = self.merge()
        without = CurationService(self.store, self.control, [space for space in self.spaces
                                                              if space.space_id != suggestion.space_id])
        with self.assertRaises(CurationError):
            without.approve(suggestion.proposal_id)
        self.assertEqual(self.store.read(INBOX, new.memory_id).revision_id, new.revision_id)

    def test_undoing_a_merge_gives_the_item_its_own_source_back(self):
        # Mutant 114: only an update or a keep is tagged "undid_suggestion"; a merged item gets its old source.
        old, new, suggestion = self.merge()
        self.service.approve(suggestion.proposal_id)
        restored = self.service.undo(suggestion.proposal_id)
        self.assertNotIn("undid_suggestion", restored.source.metadata)
        self.assertEqual(restored.source.metadata.get("kept"), [])


class ForgetGapTests(_Data):
    """Discard, forget completely and the waiting clean-ups: the control file's log is emptied when they finish."""

    def setUp(self) -> None:
        super().setUp()
        self.service = CurationService(self.store, self.control, self.spaces)

    def wal(self) -> Path:
        return Path(f"{control_database_for(self.database)}-wal")

    def wal_size(self) -> int:
        return self.wal().stat().st_size if self.wal().exists() else 0

    def control_bytes(self) -> bytes:
        path = control_database_for(self.database)
        return path.read_bytes() + (self.wal().read_bytes() if self.wal().exists() else b"")

    def inbox(self, title: str, content: str, *, recorded: str | None = None):
        revision = self.store.add(INBOX, title=title, content=content, source=HOST, recorded_at=recorded or day(1))
        self.control.inbox_seen(revision.memory_id)
        return revision

    def test_a_finished_discard_empties_the_control_log(self):
        # Mutant 215 (the last checkpoint removed): the clean-up's own writes would stay in the log.
        from bio_ce.inbox import discard_inbox_items

        item = self.inbox("Tea", "Discard me: day-h-discard-marker.")
        result = discard_inbox_items(self.store, self.control, INBOX, [item.memory_id])
        self.assertTrue(result.completed)
        self.assertEqual(self.wal_size(), 0)

    def test_a_carried_out_proposal_waits_as_a_clean_up_while_the_log_cannot_be_emptied(self):
        # Mutant 212: a discard proposal being carried out must be marked as a clean-up, so a later start finishes
        # it, when the checkpoint can't run now (another process holds a snapshot).
        from bio_ce.inbox import discard_inbox_items

        item = self.inbox("Tea", "A proposal to discard this.")
        item_id = self.control.propose_discard([item.memory_id], due_at=day(-7))
        with mock.patch.object(self.store, "checkpoint", return_value=False):
            result = discard_inbox_items(self.store, self.control, INBOX, [item.memory_id], item_id=item_id)
        self.assertFalse(result.completed)
        waiting = [entry["item_id"] for entry in self.control.curation_items(statuses=("cleanup_pending",))]
        self.assertEqual(waiting, [item_id])
