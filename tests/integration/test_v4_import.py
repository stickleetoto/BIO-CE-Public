# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v0.5 V4c (owner 2026-11-24; BIO_CE_V05_MODEL.md §3, M9, M12): importing without the inbox or the review queue.

- The same text (§1.4) is skipped as "already there"; every other entry becomes a memory in the chosen space at once,
  written by the import. A text with a local path is imported like any other (M12).
- An entry that may conflict with a memory (similarity >= 0.82 in the same space, not the same text) is not imported:
  it is listed with its reason and the memory it overlaps in BIO-CE-import-skipped-<date>.json, in a folder outside
  the data folder. Nothing is overwritten and nothing waits for review.
- Undoing an import retracts what it made (each can be brought back) as one batch of the bulk-revert records, named
  after the import; what changed since is kept. A batch an earlier version put in the inbox is still undone as then.
Synthetic data only.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest

from bio_ce import bulk_revert
from bio_ce.authorship import author_of
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.importer import CONFLICT, EXISTS, NEW, SOURCE_TYPE, ImportPlanner, ImportService, parse_text
from bio_ce.inbox import inbox_scope
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

GENERAL = MemoryScope("bio-ce-personal", "default")
USER = SourceProvenance("user-entered", "test")


class _Fixture(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-v4-import-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.database = self.root / "data" / "memories.sqlite3"
        self.store = SQLiteMemoryStore(self.database)
        self.addCleanup(self.store.close)
        self.control = ControlStore(control_database_for(self.database))
        self.addCleanup(self.control.close)
        self.alpha = self.control.create_space("Alpha")
        self.spaces = (*self.control.spaces(), PERSONAL_SPACE)
        self.planner = ImportPlanner(self.store, self.spaces, profile=r"C:\Users\someone")
        self.service = ImportService(self.store, self.control, self.spaces)
        self.folder = self.root / "chosen folder"
        self.folder.mkdir()

    def preview(self, text: str, destination: str = "general"):
        return self.planner.preview(parse_text(text), source="other", destination=destination)

    def current(self, scope: MemoryScope) -> list[str]:
        return sorted(revision.content for revision in self.store.list_current(scope, limit=100))


class CommitTests(_Fixture):
    def test_new_entries_become_memories_in_the_chosen_space_written_by_the_import(self):
        preview = self.preview("- The user drinks green tea in the morning.\n- The user plans releases on Mondays.",
                               destination=self.alpha.space_id)
        self.assertEqual([item.state for item in preview.items], [NEW, NEW])
        result = self.service.commit(preview, skipped_folder=self.folder)
        self.assertEqual((result.status, result.stored, result.skipped), ("complete", 2, 0))
        self.assertIsNone(result.skipped_file)
        self.assertEqual(self.current(self.alpha.curated), ["The user drinks green tea in the morning.",
                                                            "The user plans releases on Mondays."])
        self.assertEqual(self.current(inbox_scope(self.alpha.curated)), [])
        for revision in self.store.list_current(self.alpha.curated, limit=10):
            self.assertEqual(author_of(revision)["kind"], "import")
            self.assertNotIn("stage", revision.source.metadata)
        self.assertEqual(self.control.reviews(), ())
        self.assertEqual(list(self.folder.iterdir()), [], "no file when nothing was skipped")

    def test_a_text_with_a_local_path_is_imported_like_any_other(self):
        preview = self.preview(r"- The user keeps the project in D:\work\atlas\src.")
        self.assertEqual([item.state for item in preview.items], [NEW])
        self.assertTrue(preview.items[0].checked)
        self.service.commit(preview, skipped_folder=self.folder)
        self.assertEqual(self.current(GENERAL), [r"The user keeps the project in D:\work\atlas\src."])

    def test_the_same_text_is_already_there(self):
        self.store.add(GENERAL, title="Tea", content="The user drinks green tea in the morning.", source=USER)
        preview = self.preview("- The user drinks green tea in the morning.")
        self.assertEqual([item.state for item in preview.items], [EXISTS])

    def test_an_entry_that_may_conflict_is_skipped_and_listed_in_a_file(self):
        existing = self.store.add(GENERAL, title="Deploy", content="The user deploys the app on Fridays at noon.",
                                  source=USER)
        preview = self.preview("- The user deploys the app on Fridays at night.\n- The user likes the color teal.")
        self.assertEqual([item.state for item in preview.items], [CONFLICT, NEW])
        self.assertFalse(preview.items[0].checked)
        result = self.service.commit(preview, skipped_folder=self.folder)
        self.assertEqual((result.stored, result.skipped), (1, 1))
        day = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d")
        self.assertEqual(Path(result.skipped_file), self.folder / f"BIO-CE-import-skipped-{day}.json")
        listed = json.loads(Path(result.skipped_file).read_text(encoding="utf-8"))
        self.assertEqual([(entry["text"], entry["overlaps"]) for entry in listed["skipped"]],
                         [("The user deploys the app on Fridays at night.", existing.memory_id)])
        self.assertTrue(listed["skipped"][0]["reason"])
        self.assertEqual(self.store.read(GENERAL, existing.memory_id).revision_id, existing.revision_id)
        self.assertEqual(self.control.reviews(), ())
        self.assertEqual(self.current(GENERAL), ["The user deploys the app on Fridays at noon.",
                                                 "The user likes the color teal."])

    def test_the_skipped_file_is_never_written_into_the_data_folder(self):
        self.store.add(GENERAL, title="Deploy", content="The user deploys the app on Fridays at noon.", source=USER)
        preview = self.preview("- The user deploys the app on Fridays at night.")
        with self.assertRaises(ValueError):
            self.service.commit(preview, skipped_folder=self.database.parent)


class UndoTests(_Fixture):
    def test_undo_retracts_what_the_import_made_keeps_what_changed_and_can_be_undone(self):
        result = self.service.commit(self.preview("- The user likes the color teal.\n- The user walks to work."),
                                     skipped_folder=self.folder)
        made = {revision.content: revision for revision in self.store.list_current(GENERAL, limit=10)}
        walk = made["The user walks to work."]
        self.store.revise(GENERAL, walk.memory_id, expected_revision_id=walk.revision_id, title=walk.title,
                          content="The user walks to work on dry days.", source=USER)
        outcome = self.service.undo(result.batch_id)
        self.assertEqual((outcome["retracted"], outcome["kept"]), (1, 1))
        self.assertEqual(self.current(GENERAL), ["The user walks to work on dry days."])
        teal = made["The user likes the color teal."]
        self.assertEqual(len(self.store.retracted_history(GENERAL, teal.memory_id)), 2, "it can be brought back")
        batch, items = self.control.bulk_revert(outcome["revert_batch"])
        self.assertEqual(batch["connection_id"], f"import:{result.batch_id}")
        self.assertEqual([row["memory_id"] for row in items], [teal.memory_id])
        self.assertEqual(self.control.import_batch(result.batch_id)["status"], "undone")
        bulk_revert.undo(self.store, self.control, outcome["revert_batch"])  # the undo is a batch too
        self.assertIn("The user likes the color teal.", self.current(GENERAL))

    def test_a_batch_an_earlier_version_put_in_the_inbox_is_still_undone(self):
        inbox = inbox_scope(GENERAL)
        self.control.create_import_batch("imp_0123456789abcdef", source="other", default_space_id="general",
                                         created_at="2026-11-01T00:00:00.000000Z")
        old = self.store.add(inbox, title="Teal", content="The user likes the color teal.", source=SourceProvenance(
            SOURCE_TYPE, "import:other", {"batch_id": "imp_0123456789abcdef", "stage": "inbox", "line_no": 1}))
        self.control.update_import_batch("imp_0123456789abcdef", memory_ids=[(1, old.memory_id)])
        outcome = self.service.undo("imp_0123456789abcdef")
        self.assertEqual((outcome["removed"], outcome["retracted"]), (1, 0))
        self.assertEqual(self.current(inbox), [])


if __name__ == "__main__":
    unittest.main()
