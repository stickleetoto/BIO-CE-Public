# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Owner decisions 2026-11-30 (late night), for dev7.

1. "Undo what this tool wrote" decides which of the tool's new spaces end up empty from the final state: the memory
   changes undone (a memory the tool made is deleted, one it deleted comes back) and the moves undone together. The
   preview uses the same calculation, so what it lists is what gets archived. (dev6 counted the moves only: a space
   emptied because the tool's own saves were undone stayed, empty.)
2. Bringing back a memory whose space is archived un-archives that space, whichever way it comes back (the person's
   Bring back, undoing an undo batch). The deleted list shows the memories of archived spaces so they can be brought
   back. A space whose name another space took meanwhile comes back with a number ("Name (2)").
Synthetic data only.
"""

from __future__ import annotations

import unittest

from bio_ce.core.models import SourceProvenance
from tests.integration.test_dev6_write_cap_and_move_undo import GENERAL, USER, _Fixture


class FinalStateTests(_Fixture):
    def setUp(self) -> None:
        super().setUp()
        store = self.service._store
        self.note = store.add(GENERAL, title="Note", content="Synthetic note the tool sorts.", source=USER).memory_id
        results = self.mcp(
            ("bio_space_create", {"name": "Sorted", "description": "Notes the tool sorted."}),
            ("bio_space_create", {"name": "Kept", "description": "Things the tool saved."}),
            ("bio_space_create", {"name": "Shared", "description": "The tool's and the person's."}),
            ("bio_memory_move", {"memory_ids": [self.note], "to_space": "Sorted"}),
            ("bio_memory_create", {"title": "Tea", "content": "The user drinks green tea (synthetic).",
                                   "category": "preference", "confidence": "high", "evidence": "user_stated",
                                   "space": "Kept"}),
            ("bio_memory_create", {"title": "Desk", "content": "The user works at a standing desk (synthetic).",
                                   "category": "preference", "confidence": "high", "evidence": "user_stated",
                                   "space": "Shared"}))
        self.assertEqual([r["status"] for r in results], ["created", "created", "created", "done", "created",
                                                          "created"], results)
        self.spaces = {space.display_name: space for space in self.control.spaces()}
        store.add(self.spaces["Shared"].curated, title="Lamp", content="The person's own lamp note (synthetic).",
                  source=USER)

    def names(self) -> list[str]:
        return [space.display_name for space in self.control.spaces()]

    def test_the_preview_counts_the_undone_saves_and_moves_together(self):
        preview = self.bridge.bulk_preview(self.cid, "today")
        self.assertEqual(sorted(space["name"] for space in preview["archive"]), ["Kept", "Sorted"],
                         "Kept is left empty by undoing the tool's save; Shared keeps the person's memory")

    def test_what_the_preview_lists_is_what_is_archived(self):
        preview = self.bridge.bulk_preview(self.cid, "today")
        listed = sorted(space["name"] for space in preview["archive"])
        done = self.bridge.bulk_apply(preview["token"])
        self.assertTrue(done["ok"], done)
        archived = sorted(name for name in ("Sorted", "Kept", "Shared") if name not in self.names())
        self.assertEqual(archived, listed)
        self.assertEqual(done["archived"], len(listed))


class BringBackTests(_Fixture):
    def setUp(self) -> None:
        super().setUp()
        self.project = self.control.create_space("Garden")
        store = self.service._store
        made = store.add(self.project.curated, title="Roses", content="The roses need water on Mondays (synthetic).",
                         source=USER)
        store.retract(self.project.curated, made.memory_id, expected_revision_id=made.revision_id, source=USER)
        self.memory_id = made.memory_id
        self.control.archive_space(self.project.space_id)

    def names(self) -> list[str]:
        return [space.display_name for space in self.control.spaces()]

    def test_the_deleted_list_shows_memories_of_archived_spaces(self):
        rows = self.bridge.deleted("all")["rows"]
        self.assertIn(self.memory_id, [row["id"] for row in rows])

    def test_bringing_one_back_unarchives_its_space(self):
        self.assertNotIn("Garden", self.names())
        result = self.bridge.restore(self.project.space_id, self.memory_id)
        self.assertTrue(result["ok"], result)
        self.assertIn("Garden", self.names())
        self.assertIn(self.memory_id, [row["id"] for row in self.bridge.memories(self.project.space_id)["rows"]])

    def test_a_deleted_memory_of_an_archived_space_can_be_forgotten(self):
        self.dialogs = self.bridge._ctx.dialogs
        self.dialogs.answer = True
        result = self.bridge.forget(self.project.space_id, self.memory_id)
        self.assertTrue(result["ok"], result)
        self.assertNotIn(self.memory_id, [row["id"] for row in self.bridge.deleted("all")["rows"]])
        self.assertNotIn("Garden", self.names(), "forgetting brings nothing back")

    def test_a_name_taken_meanwhile_comes_back_with_a_number(self):
        self.control.create_space("Garden")
        result = self.bridge.restore(self.project.space_id, self.memory_id)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.control.space(self.project.space_id).display_name, "Garden (2)")
        self.assertIsNone(self.control.space(self.project.space_id).archived_at)


class UndoTheUndoTests(_Fixture):
    def test_undoing_the_batch_unarchives_the_space_it_brings_a_memory_back_into(self):
        (made, saved) = self.mcp(
            ("bio_space_create", {"name": "Kept", "description": "Things the tool saved."}),
            ("bio_memory_create", {"title": "Tea", "content": "The user drinks green tea (synthetic).",
                                   "category": "preference", "confidence": "high", "evidence": "user_stated",
                                   "space": "Kept"}))
        preview = self.bridge.bulk_preview(self.cid, "today")
        done = self.bridge.bulk_apply(preview["token"])
        self.assertEqual(done["archived"], 1, done)
        self.assertNotIn("Kept", [space.display_name for space in self.control.spaces()])
        undone = self.bridge.bulk_undo(done["batch_id"])
        self.assertTrue(undone["ok"], undone)
        kept = next((space for space in self.control.spaces() if space.display_name == "Kept"), None)
        self.assertIsNotNone(kept, "Tea came back, so its space came back too")
        self.assertIn(saved["memory_id"], [row["id"] for row in self.bridge.memories(kept.space_id)["rows"]])


if __name__ == "__main__":
    unittest.main()
