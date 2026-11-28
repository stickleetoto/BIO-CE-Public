# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Kept originals go with the memory they were kept for (owner request, 2026-11-16).

Approving a suggestion, or moving an inbox item to the memories, keeps the inbox items it used aside so it can be
undone. When the user deletes the result (Discard for an inbox item, Retract for a memory) or undoes the import
the items came from, those kept items are deleted the way a discard deletes (v0.4.2): secure_delete, the search
index merged, the log folded and emptied. A byte search of the database, its log, the control file, and a backup
made afterwards must not find their text. Each test first finds the text there (positive control).
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
import uuid

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.desktop import DesktopMemoryService
from bio_ce.importer import parse_text
from bio_ce.inbox import inbox_scope, kept_scope
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.storage.backup import pair_path
from tests import legacy_v04
from tests.integration.test_backup_pair_and_discard import file_bytes

GENERAL = MemoryScope("bio-ce-personal", "default")
INBOX = inbox_scope(GENERAL)
HOST = SourceProvenance("ai-host-auto-memory", "codex:test", {"host": "codex", "stage": "inbox"})


def mark() -> str:
    # Short: a long random string reads as a secret token (an import blocks it) and dilutes a merge comparison.
    return f"km{uuid.uuid4().hex[:10]}"


class KeptOriginalsEraseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-kept-erase-")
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

    @property
    def general(self):
        return self.control.space("general")

    def host_saves(self, title: str, content: str, recorded: str = "2026-11-10T10:00:00Z") -> str:
        # v0.5 V5: an inbox item an earlier version saved (tests.legacy_v04, the SQL the removed code used).
        revision = self.service._store.add(INBOX, title=title, content=content, source=HOST, recorded_at=recorded)
        legacy_v04.inbox_seen(self.control, revision.memory_id)
        return revision.memory_id

    def kept(self) -> list[str]:
        return [r.memory_id for r in self.service._store.list_current(kept_scope(INBOX), limit=100)]

    def files(self) -> list[Path]:
        backup = self.service.create_backup(self.root / f"after-{uuid.uuid4().hex[:6]}.sqlite3")
        return [self.database, control_database_for(self.database), backup, pair_path(backup)]

    def assert_found(self, needle: str) -> None:
        self.assertIn(needle.encode("utf-8"), file_bytes(self.database), "positive control: the text is there")

    def assert_gone(self, *needles: str) -> None:
        for path in self.files():
            data = file_bytes(path)
            for needle in needles:
                self.assertNotIn(needle.encode("utf-8"), data, f"{needle} is still in {path.name}")

    # V5 delete (owner 2026-11-28): "discarding a merged item deletes the items kept for it" and "a discarded item
    # leaves no text in the suggestions that used it" are gone with Discard; Forget completely covers the same
    # guarantee (test_forget_completely: kept items, a suggestion draft and backups lose the text).

    def test_retracting_a_kept_memory_deletes_the_items_kept_for_it(self):
        said = mark()
        first = self.host_saves("Tabs", f"The user prefers tabs over spaces in Go code. {said}", "2026-11-01T10:00:00Z")
        second = self.host_saves("Tabs", f"The user prefers tabs over spaces in Go code. {said}")
        # v0.5 V5: the "keep as a memory" suggestion an earlier version approved (it was curation().approve()).
        memory = legacy_v04.approved_suggestion(self.service._store, self.general, [second, first],
                                                title="Tabs", content="The user prefers tabs in Go code.", merge=False)
        self.assertEqual(len(self.kept()), 2)
        self.assert_found(said)
        self.service.retract(self.service.read(memory.memory_id))
        self.assertEqual(self.kept(), [])
        self.assert_gone(said)

    def test_retracting_a_moved_inbox_item_deletes_the_kept_inbox_copy(self):
        said = mark()
        item = self.host_saves("Ramen", f"The user likes miso ramen. {said}")
        memory = legacy_v04.move_inbox(self.service, self.control, item, title="Ramen",
                                       content="The user likes miso ramen.")
        self.assertEqual(self.kept(), [item])  # the inbox copy is kept, not deleted
        self.assert_found(said)
        self.service.retract(self.service.read(memory.memory_id))
        self.assertEqual(self.kept(), [])
        self.assert_gone(said)

    def test_undoing_an_import_deletes_its_items_that_were_kept_aside(self):
        # Rule change, v0.5 V4c (BIO_CE_V05_MODEL.md §3): an import no longer goes to the inbox, so the batch is one
        # an earlier version wrote (tests/v04_import.py); undoing it must still erase what was kept aside for it.
        from tests.v04_import import v04_import
        first, second = mark(), mark()
        batch = v04_import(self.service._store, self.control, self.control.spaces()[0],
                           [f"The team deploys on Fridays. {first}", f"The team deploys on Fridays always. {second}"])
        # v0.5 V5: the merge an earlier version approved (it was curation().approve()), newest item first.
        items = [r.memory_id for r in self.service._store.list_current(INBOX, limit=10)]
        legacy_v04.approved_suggestion(self.service._store, self.general, items,
                                       title="Deploys", content=f"The team deploys on Fridays always. {second}",
                                       merge=True)
        self.assertEqual(len(self.kept()), 1)
        self.service.import_service(self.control, self.spaces).undo(batch.batch_id)
        self.assertEqual(self.kept(), [])
        self.assertEqual(self.service._store.list_current(INBOX, limit=10), ())  # was: service.inbox()
        self.assert_gone(first, second)

    def test_a_retraction_without_kept_items_changes_nothing_else(self):
        """Positive control for the link: retracting an ordinary memory doesn't touch kept items of another."""
        said = mark()
        item = self.host_saves("Ramen", f"The user likes miso ramen. {said}")
        legacy_v04.move_inbox(self.service, self.control, item, title="Ramen", content="The user likes miso ramen.")
        other = self.service.add(title="Editor", content="The user edits in helix.", source_ref="test")
        self.service.retract(other)
        self.assertEqual(self.kept(), [item])
        self.assert_found(said)


if __name__ == "__main__":
    unittest.main()
