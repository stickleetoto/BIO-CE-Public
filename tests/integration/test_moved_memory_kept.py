# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""V4 (owner priority for v0.4.5, 2026-11-19): a memory moved to another space takes its kept inbox items along when
it is deleted or forgotten.

A memory made from an inbox item keeps the item in its space's kept area ("<space>.inbox.kept") so the move can be
undone. Moving the memory to another space leaves that kept item where it was. Before this fix, deleting or
forgetting the memory in its new space looked only in the new space's kept area, so the item, with the same text,
stayed in the database for good (no list shows it, no expiry removes it): Forget completely did not keep its
promise. Kept items are now found by id in whichever space's kept area holds them. rc4's rule still holds across
spaces: an item another memory still keeps stays.
"""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
import uuid

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import MemoryNotFoundError, SourceProvenance
from bio_ce.desktop import DesktopMemoryService
from bio_ce.inbox import kept_scope
from tests import legacy_v04
from tests.integration.test_backup_pair_and_discard import file_bytes

HOST = SourceProvenance("ai-host-auto-memory", "codex:test", {"host": "codex", "stage": "inbox"})


def mark() -> str:
    return f"mv{uuid.uuid4().hex[:10]}"


class MovedMemoryKeptTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-moved-kept-")
        self.database = Path(self.temp.name) / "data" / "memories.sqlite3"
        self.service = DesktopMemoryService(self.database)
        self.store = self.service._store
        self.control = ControlStore(control_database_for(self.database))
        self.general = self.control.spaces()[0]
        self.alpha = self.control.create_space("Alpha")
        self.service.use_space(self.general.curated)

    def tearDown(self) -> None:
        self.service.close()
        self.control.close()
        self.temp.cleanup()

    def moved_memory(self, said: str):
        """An inbox item made into a memory in General, then the memory moved to Alpha."""
        revision = self.store.add(self.general.inbox, title="Invoices", content=f"Invoices go out on day one. {said}",
                                  source=HOST)
        legacy_v04.inbox_seen(self.control, revision.memory_id)  # v0.5 V5: as v0.4 made it (tests.legacy_v04)
        made = legacy_v04.move_inbox(self.service, self.control, revision.memory_id, title="Invoices",
                                     content=f"Invoices go out on day one. {said}")
        self.service.move_memories(self.control, [made.memory_id], self.alpha.curated)
        self.service.use_space(self.alpha.curated)
        self.assertEqual(self.store.read(kept_scope(self.general.inbox), revision.memory_id).memory_id,
                         revision.memory_id, "positive control: the kept item stays in General's kept area")
        return revision.memory_id, self.service.read(made.memory_id)

    def rows_named(self, memory_id: str) -> list:
        with closing(sqlite3.connect(f"file:{self.database}?mode=ro", uri=True)) as raw:
            return raw.execute("SELECT namespace FROM memories WHERE memory_id = ?", (memory_id,)).fetchall()

    def test_forgetting_a_moved_memory_erases_its_kept_item_in_the_old_space(self):
        said = mark()
        item, memory = self.moved_memory(said)
        self.assertEqual(self.service.kept_count(memory.memory_id), 1, "the confirmation counts it")
        result = self.service.forget(memory, control=self.control)
        self.assertEqual(result.kept, 1)
        self.assertTrue(result.completed)
        self.assertEqual(self.rows_named(item), [])
        for path in (self.database, control_database_for(self.database)):
            self.assertFalse(said.encode() in file_bytes(path), f"{said} is still in {path.name}")

    def test_deleting_a_moved_memory_discards_its_kept_item_in_the_old_space(self):
        item, memory = self.moved_memory(mark())
        self.service.retract(memory, control=self.control)
        self.assertEqual(self.rows_named(item), [])

    def test_an_item_another_memory_still_keeps_stays_across_spaces(self):
        """rc4's rule: Undo gives the item back, it is used again in General, and the first memory (moved) goes."""
        said = mark()
        revision = self.store.add(self.general.inbox, title="Tea", content=f"The user drinks barley tea. {said}",
                                  source=HOST)
        legacy_v04.inbox_seen(self.control, revision.memory_id)
        first = legacy_v04.move_inbox(self.service, self.control, revision.memory_id, title="Tea",
                                      content=f"The user drinks barley tea. {said}")
        # first retracted, still lists it
        legacy_v04.undo_move_inbox(self.service, self.control, revision.memory_id, first)
        other = self.service.add(title="Drinks", content="The user drinks water.", source_ref="test")
        legacy_v04.move_inbox(self.service, self.control, revision.memory_id, title="Drinks",
                              content=f"The user drinks barley tea. {said}", update=other)
        self.store.move(self.general.curated, self.alpha.curated, [first.memory_id])  # the retracted one moves
        self.service.use_space(self.alpha.curated)
        (retracted,) = [r.last for r in self.service.retracted() if r.last.memory_id == first.memory_id]
        self.service.forget(retracted, control=self.control)
        self.assertEqual(self.store.read(kept_scope(self.general.inbox), revision.memory_id).content,
                         f"The user drinks barley tea. {said}")

    def test_a_memory_that_was_not_moved_still_works_as_before(self):
        """Positive control: in its own space the kept item goes with it, as in v0.4.4."""
        revision = self.store.add(self.general.inbox, title="Ramen", content="The user likes miso ramen.", source=HOST)
        legacy_v04.inbox_seen(self.control, revision.memory_id)
        made = legacy_v04.move_inbox(self.service, self.control, revision.memory_id, title="Ramen",
                                     content="The user likes miso ramen.")
        self.service.forget(self.service.read(made.memory_id), control=self.control)
        with self.assertRaises(MemoryNotFoundError):
            self.store.read(kept_scope(self.general.inbox), revision.memory_id)


if __name__ == "__main__":
    unittest.main()
