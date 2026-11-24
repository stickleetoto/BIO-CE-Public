# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""DAY 2026-11-19 item H: tests for what mutants of the import, merge and forget-completely paths showed untested.

Each test names the mutant it kills (scratch driver, not committed; report DAY_ENGINE_20261119.md, item H).
Tests only; no product code changes. Synthetic data only.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from bio_ce.control_store import ControlStore, ControlStoreError, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.curation import MERGE, UPDATE_EXISTING, CurationError, CurationService, kept_scope
from bio_ce.importer import CONFLICT, ImportPlanner, ImportService, parse_text
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

GENERAL = MemoryScope("bio-ce-personal", "default")
INBOX = MemoryScope("bio-ce-personal", "default.inbox")
HOST = SourceProvenance("ai-host-auto-memory", "codex:test", {"host": "codex", "stage": "inbox"})
USER = SourceProvenance("user-entered", "test")
NOW = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)


def day(offset: int) -> str:
    return (NOW - timedelta(days=offset)).isoformat().replace("+00:00", "Z")


class _Data(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-day-h-")
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "data" / "memories.sqlite3"
        self.store = SQLiteMemoryStore(self.database)
        self.addCleanup(self.store.close)
        self.control = ControlStore(control_database_for(self.database))
        self.addCleanup(self.control.close)
        self.control.set_personal_enabled(True)
        self.spaces = (*self.control.spaces(), PERSONAL_SPACE)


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

    def test_a_finished_forget_empties_the_control_log(self):
        # Mutant 222.
        from bio_ce.inbox import forget_memory

        memory = self.store.add(GENERAL, title="Tea", content="Forget me: day-h-forget-marker.", source=USER)
        result = forget_memory(self.store, self.control, GENERAL, memory.memory_id)
        self.assertTrue(result.completed)
        self.assertEqual(self.wal_size(), 0)

    def test_inbox_items_are_discarded_not_forgotten(self):
        # Mutant 219.
        from bio_ce.inbox import forget_memory

        item = self.inbox("Tea", "An inbox item about tea.")
        with self.assertRaises(PermissionError):
            forget_memory(self.store, self.control, INBOX, item.memory_id)
        self.assertEqual(self.store.read(INBOX, item.memory_id).revision_id, item.revision_id)
        # Refused before the control file changes (the store would refuse the erase too, but only after a clean-up
        # was opened and the control file's text about the item was cleared).
        self.assertEqual(self.control.curation_items(statuses=("pending", "cleanup_pending", "discarded")), ())
        self.assertIn(item.memory_id, self.control.inbox_usage())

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

    def test_finishing_an_interrupted_clean_up_removes_the_control_files_text_and_empties_its_log(self):
        # Mutants 226 and 230: the suggestion draft that quotes the item loses its text, and the log is emptied.
        from bio_ce.inbox import finish_pending_cleanups

        marker = "day-h-cleanup-marker"
        old = self.inbox("Deploys", f"The team deploys on Fridays. Releases need a tag. {marker}", recorded=day(2))
        self.inbox("Deploys", f"The team deploys on Fridays. {marker}", recorded=day(1))
        self.service.find(now=NOW)
        self.control.checkpoint()
        self.assertIn(marker.encode(), self.control_bytes())  # positive control: the draft quotes it
        ids = [r.memory_id for r in self.store.list_current(INBOX, limit=10)]
        self.control.open_discard(ids)  # the app stopped right after recording the clean-up
        self.assertEqual(finish_pending_cleanups(self.store, self.control), 1)
        self.assertNotIn(marker.encode(), self.control_bytes())
        self.assertEqual(self.wal_size(), 0)
        self.assertEqual(self.store.list_current(INBOX, limit=10), ())
        self.assertIsNotNone(old)

    def test_nothing_waiting_is_zero(self):
        # Mutant 229.
        from bio_ce.inbox import finish_pending_cleanups

        self.assertEqual(finish_pending_cleanups(self.store, self.control), 0)
        self.assertIsInstance(finish_pending_cleanups(self.store, self.control), int)


class ImportGapTests(_Data):
    def setUp(self) -> None:
        super().setUp()
        self.planner = ImportPlanner(self.store, self.spaces, profile=r"C:\Users\someone")
        self.service = ImportService(self.store, self.control, self.spaces)

    def preview(self, text: str, destination: str = "personal"):
        return self.planner.preview(parse_text(text), source="chatgpt", destination=destination)

    def test_the_batch_row_names_the_destination_space(self):
        # Mutant 24.
        result = self.service.commit(self.preview("[2025-01-01] - Likes tea with honey."))
        self.assertEqual(self.control.import_batch(result.batch_id)["default_space_id"], "personal")

    def test_a_conflict_review_is_titled_after_the_memory_it_may_change(self):
        # Mutant 32: the existing memory's title, not the imported line's. Rule change, v0.5 V4c (BIO_CE_V05_MODEL.md
        # §3, M9): an entry that may conflict is not imported; the skipped file names the memory (was a review item).
        import json
        existing = self.store.add(PERSONAL_SPACE.curated, title="Rain at night", content="The user likes rain on "
                                  "the roof at night when reading.", source=USER)
        preview = self.preview("[2025-01-03] - Plays chess on Sundays with a neighbour.\n"
                               "[2025-01-04] - The user likes rain on the roof at night when sleeping.")
        self.assertEqual(preview.items[1].state, CONFLICT)
        result = self.service.commit(preview, skipped_folder=Path(tempfile.mkdtemp(dir=self.temp.name)))
        (entry,) = json.loads(Path(result.skipped_file).read_text(encoding="utf-8"))["skipped"]
        self.assertEqual((entry["overlaps"], entry["overlaps_title"]), (existing.memory_id, "Rain at night"))
        self.assertEqual(self.control.import_batch(result.batch_id)["review_ids"], [])

    def test_a_partial_import_reports_what_stopped_it(self):
        # Mutant 18.
        text = "\n".join(f"[2025-01-{(n % 28) + 1:02d}] - Day gap entry {n} " + "abcdefghij"[n % 10] * (3 + n % 7)
                         + f" {n * 7919 % 100003}" for n in range(150))
        result = self.service.commit(self.preview(text), fail_after_chunks=1)
        self.assertEqual((result.status, result.error), ("partial", "interrupted for the test"))

    def test_counts_by_space_include_only_what_was_saved_or_queued(self):
        # Mutants 12, 19, 20.
        self.store.add(PERSONAL_SPACE.curated, title="Tea", content="Likes tea with honey every afternoon.",
                       source=USER)
        self.store.add(PERSONAL_SPACE.curated, title="Rain at night", content="The user likes rain on the roof at "
                       "night when reading.", source=USER)
        # Rule change, v0.5 V4c (BIO_CE_V05_MODEL.md §3, M9): an entry that may conflict (similarity >= 0.82, not
        # the same) is not imported, so it is not counted in a space.
        preview = self.preview("[2025-01-01] - Likes tea with honey every afternoon.\n"  # already there: skipped
                               "[2025-01-02] - Plays chess on Sundays with a neighbour.\n"  # new: saved
                               "[2025-01-04] - The user likes rain on the roof at night when sleeping.")  # not imported
        self.assertEqual([item.state for item in preview.items], ["exists", "new", CONFLICT])
        result = self.service.commit(preview, skipped_folder=Path(tempfile.mkdtemp(dir=self.temp.name)))
        self.assertEqual((result.stored, result.skipped), (1, 1))
        self.assertEqual(result.by_space, {"Personal": 1})

    def test_reconciling_a_whole_batch_does_not_rewrite_its_row(self):
        # Mutant 52 (and -> or): with nothing missing, the batch row is left as it is.
        result = self.service.commit(self.preview("[2025-01-01] - Likes tea.\n[2025-01-02] - Likes jazz."))
        with mock.patch.object(self.control, "update_import_batch") as update:
            self.service._reconciled(result.batch_id)
        update.assert_not_called()


if __name__ == "__main__":
    unittest.main()
