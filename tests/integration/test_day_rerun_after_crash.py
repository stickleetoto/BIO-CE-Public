# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""DAY 2026-11-19 item B: running an import, a merge, or a backup again after a crash between its two files.

The night run (tests/integration/test_night_kill_recovery.py) found three half-written states, each where one
operation writes memories.sqlite3 and control.sqlite3 (or two backup files) one after the other. These tests stop
each operation exactly there in process (the second write raises, as a crash would leave it) and then do what the
user does next: run it again, undo it, or make the next backup. Expected: every entry once, nothing lost, an undo
removes all of it, and no file that looks like a whole backup is half of one. Synthetic data only.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import random
import tempfile
import time
import unittest
from unittest import mock

from bio_ce.control_store import ControlStore, ControlStoreError, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.curation import MERGE, CurationError, CurationService, kept_scope
from bio_ce.desktop import DesktopMemoryService
from bio_ce.importer import ImportPlanner, ImportService, parse_text
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.storage import backup as backup_module
from bio_ce.storage.backup import PAIR_MATCHED, automatic_backups, check_pair, pair_path
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

INBOX = MemoryScope("bio-ce-personal", "default.inbox")
HOST = SourceProvenance("ai-host-auto-memory", "codex:test", {"host": "codex", "stage": "inbox"})
NOW = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)


class _Crash(RuntimeError):
    """Stands in for the process ending at this point."""


class _Data(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-day-b-")
        self.database = Path(self.temp.name) / "data" / "memories.sqlite3"
        self.store = SQLiteMemoryStore(self.database)
        self.control = ControlStore(control_database_for(self.database))
        self.control.set_personal_enabled(True)
        self.spaces = (*self.control.spaces(), PERSONAL_SPACE)

    def tearDown(self) -> None:
        self.store.close()
        self.control.close()
        self.temp.cleanup()

    def contents(self, scope: MemoryScope) -> list[str]:
        found, offset = [], 0
        while True:
            page = self.store.list_current(scope, limit=500, offset=offset)
            found.extend(r.content or "" for r in page)
            if len(page) < 500:
                return found
            offset += len(page)


class ImportRerunTests(_Data):
    ENTRIES = 250  # three chunks of 100

    def setUp(self) -> None:
        super().setUp()
        self.planner = ImportPlanner(self.store, self.spaces)
        self.service = ImportService(self.store, self.control, self.spaces)
        # Each entry has made-up words of its own: entries that differ only by a number look like repeats to a new
        # preview (seen by the night run; a similarity rule, not part of this check).
        rng = random.Random(19)
        words = ["".join(rng.choice("bcdfghjklmnpqrstvwz") + rng.choice("aeiou") for _ in range(3))
                 for _ in range(self.ENTRIES * 6)]
        self.text = "\n".join(f"[2025-01-{(n % 28) + 1:02d}] - " + " ".join(words[n * 6:n * 6 + 6]) + "."
                              for n in range(self.ENTRIES))

    def crash_after_second_chunk(self):
        """Chunk 2 is committed in memories.sqlite3, its ids never reach the batch row."""
        preview = self.planner.preview(parse_text(self.text), source="chatgpt", destination="personal")
        original = self.control.update_import_batch
        calls = {"ids": 0}

        def update(batch_id, **values):
            if values.get("memory_ids") is not None:
                calls["ids"] += 1
                if calls["ids"] == 2:
                    raise _Crash("stopped between the chunk and its batch row")
            return original(batch_id, **values)

        with mock.patch.object(self.control, "update_import_batch", side_effect=update):
            result = self.service.commit(preview)
        self.assertEqual(result.status, "partial")
        # Rule change, v0.5 V4c (BIO_CE_V05_MODEL.md §3): imported entries are memories of the space at once (they
        # were in its inbox); the crash and its repair are the same.
        self.assertEqual(len(self.contents(PERSONAL_SPACE.curated)), 200)  # two chunks are really saved
        return preview, result

    def test_a_retry_with_the_batch_id_saves_every_entry_once(self):
        preview, first = self.crash_after_second_chunk()
        second = self.service.commit(preview, batch_id=first.batch_id)
        self.assertEqual(second.status, "complete")
        contents = self.contents(PERSONAL_SPACE.curated)  # V4c rule change: memories, not the inbox
        self.assertEqual((len(contents), len(set(contents))), (self.ENTRIES, self.ENTRIES))  # once each
        self.assertEqual(len(self.control.import_batch(first.batch_id)["memory_ids"]), self.ENTRIES)

    def test_importing_the_file_again_saves_every_entry_once(self):
        self.crash_after_second_chunk()
        preview = self.planner.preview(parse_text(self.text), source="chatgpt", destination="personal")
        if preview.selected():
            self.service.commit(preview)
        contents = self.contents(PERSONAL_SPACE.curated)  # V4c rule change: memories, not the inbox
        self.assertEqual((len(contents), len(set(contents))), (self.ENTRIES, self.ENTRIES))

    def test_undo_after_the_crash_removes_everything_the_batch_saved(self):
        _preview, first = self.crash_after_second_chunk()
        outcome = self.service.undo(first.batch_id)
        # V4c rule change (§3): undo retracts the memories the batch made (they can be brought back).
        self.assertEqual(self.contents(PERSONAL_SPACE.curated), [])
        self.assertEqual(outcome["retracted"], 200)

    def test_reconciling_twice_changes_nothing(self):
        _preview, first = self.crash_after_second_chunk()
        once = self.service._reconciled(first.batch_id)
        twice = self.service._reconciled(first.batch_id)
        self.assertEqual(once["memory_ids"], twice["memory_ids"])
        self.assertEqual(len(once["memory_ids"]), 200)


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


class BackupRerunTests(_Data):
    def setUp(self) -> None:
        super().setUp()
        self.store.add_many([(MemoryScope("bio-ce-personal", "default"), f"Bulk {n}", f"Bulk day memory {n}.",
                              SourceProvenance("user-entered", "test")) for n in range(50)])
        self.store.checkpoint()
        self.desktop = DesktopMemoryService(self.database)
        self.folder = self.database.parent / "backups"

    def tearDown(self) -> None:
        self.desktop.close()
        super().tearDown()

    def test_a_crash_between_the_two_files_leaves_no_memory_file_without_its_pair(self):
        original = backup_module._place
        calls = {"n": 0}

        def place(temporary, destination):
            calls["n"] += 1
            original(temporary, destination)
            if calls["n"] == 1:
                raise _Crash("stopped between the two renames")

        with mock.patch.object(backup_module, "_place", side_effect=place):
            with self.assertRaises(_Crash):
                self.desktop.automatic_backup("before-move", control=self.control)
        self.assertEqual(automatic_backups(self.folder), [])  # nothing that looks like a backup
        # The next backup is a whole matched pair, and old leftovers go once they are old enough.
        made = self.desktop.automatic_backup("before-move", control=self.control)
        self.assertEqual(check_pair(made)[0], PAIR_MATCHED)
        self.assertEqual(automatic_backups(self.folder), [made])

    def test_leftovers_go_only_when_old_and_never_a_whole_backup(self):
        whole = self.desktop.automatic_backup("before-move", control=self.control)
        mine = self.folder / "my-own.sqlite3"
        mine.write_bytes(whole.read_bytes())
        lone = self.folder / "auto-before-move-20260101-000000-000000.control.sqlite3"
        lone.write_bytes(pair_path(whole).read_bytes())
        temporary = self.folder / ".bio-ce-backup-abc123.sqlite3"
        temporary.write_bytes(whole.read_bytes())
        restore_temp = self.folder / ".bio-ce-restore-abc123.sqlite3"  # not a backup leftover: never touched
        restore_temp.write_bytes(b"x")
        fresh = backup_module.clean_backup_leftovers(self.folder)
        self.assertEqual(fresh, 0)  # too new: a backup may still be in progress
        later = time.time() + backup_module.LEFTOVER_AGE_SECONDS + 60
        self.assertEqual(backup_module.clean_backup_leftovers(self.folder, now=later), 2)
        self.assertFalse(lone.exists())
        self.assertFalse(temporary.exists())
        for kept in (whole, pair_path(whole), mine, restore_temp):
            self.assertTrue(kept.exists(), kept.name)
        self.assertEqual(check_pair(whole)[0], PAIR_MATCHED)
        self.assertEqual(backup_module.clean_backup_leftovers(self.folder, now=later), 0)  # twice: no change


if __name__ == "__main__":
    unittest.main()
