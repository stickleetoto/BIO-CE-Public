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
from bio_ce.importer import CONFLICT, ImportPlanner, ImportService, parse_text
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from tests import legacy_v04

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


class ForgetGapTests(_Data):
    """Forget completely and the waiting clean-ups: the control file's log is emptied when they finish.

    v0.5 V5: inbox items and suggestion drafts are rows an earlier version left (``tests.legacy_v04``, the SQL the
    removed v0.4 code used); the clean-up of them stays."""

    def wal(self) -> Path:
        return Path(f"{control_database_for(self.database)}-wal")

    def wal_size(self) -> int:
        return self.wal().stat().st_size if self.wal().exists() else 0

    def control_bytes(self) -> bytes:
        path = control_database_for(self.database)
        return path.read_bytes() + (self.wal().read_bytes() if self.wal().exists() else b"")

    def inbox(self, title: str, content: str, *, recorded: str | None = None):
        revision = self.store.add(INBOX, title=title, content=content, source=HOST, recorded_at=recorded or day(1))
        legacy_v04.inbox_seen(self.control, revision.memory_id)
        return revision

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
        self.assertIn(item.memory_id, legacy_v04.inbox_usage(self.control))

    def test_finishing_an_interrupted_clean_up_removes_the_control_files_text_and_empties_its_log(self):
        # Mutants 226 and 230: the suggestion draft that quotes the item loses its text, and the log is emptied.
        from bio_ce.inbox import finish_pending_cleanups

        marker = "day-h-cleanup-marker"
        old = self.inbox("Deploys", f"The team deploys on Fridays. Releases need a tag. {marker}", recorded=day(2))
        new = self.inbox("Deploys", f"The team deploys on Fridays. {marker}", recorded=day(1))
        # Rule change, v0.5 V5: the merge suggestion an earlier version made for the two (it was self.service.find()).
        legacy_v04.add_curation_proposal(
            self.control, action="merge", space_id="general",
            items=[(old.memory_id, old.revision_id), (new.memory_id, new.revision_id)], target=None,
            draft_title="Deploys", draft_content=f"The team deploys on Fridays. Releases need a tag. {marker}",
            reason="similar", batch_id=None, signature="sig-day-h")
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
