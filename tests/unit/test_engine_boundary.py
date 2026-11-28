# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The desktop UI reaches memories only through the engine contract.

The only direct desktop-service calls allowed in ``bio_ce.ui`` are the
Community-only operations that the contract never routes to another engine
(backup, restore, review decisions, and since v0.4.2 the inbox and the space
picker) and closing the service. Each of them is gated by a capability in the
UI: the inbox by the review action, the space picker by browse.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path


UI = Path(__file__).resolve().parents[2] / "src" / "bio_ce" / "ui"
ALLOWED_SERVICE_CALLS = {
    "create_backup", "restore_backup", "approve_review", "reject_review", "close",
    # v0.4.2 inbox and spaces (Community-only, like the review queue)
    "inbox", "similar_curated", "move_inbox", "discard_inbox", "discard_proposal", "run_inbox_expiry", "use_space",
    # v0.4.3 moving memories between spaces (Community-only; gated by the edit action)
    "move_memories",
    # v0.4.3 import (Community-only, like the inbox it writes to; gated by the create action)
    "import_planner", "import_service",
    # v0.4.3 sorting suggestions (Community-only, like the inbox; gated by the review action)
    "curation",
    # v0.4.3 export as text (Community-only; gated by the browse action)
    "export_text",
    # v0.4.5 "Copy my context" (design R2 §8.1; Community-only, read only; gated by the browse action)
    "copy_text",
    # v0.4.5 candidates found in conversations (design R2 stage C4; Community-only, gated by the review action)
    "capture",
    # v0.4.5 candidates expire after 14 days and held ones come up, also while capture is off (R2 §7.1-§7.2)
    "capture_upkeep",
    # v0.5 V5 (BIO_CE_V05_MODEL.md §5.2, M8): the 14-day text expiry of candidates an earlier version left, and the
    # retry of a "forget completely" clean-up (both were inside run_inbox_expiry and capture_upkeep above)
    "expire_old_candidates", "finish_cleanups",
    # v0.4.3 how many inbox items are kept for an undo (Community-only, read only; said in the delete dialogs)
    "kept_count",
    # v0.4.5 LLM-only stage 1 (owner 2026-11-22, a rule change): the "wrong" mark, bringing a deleted memory back,
    # back to a version, revision authors (Community-only; the mark lives in the connection file)
    "flag_of", "flag_wrong", "clear_flag", "restore_retracted", "revert_to", "undo_by_retracting", "authors",
    # v0.4.5 LLM-only stage 2 (owner approval 2026-11-24, item F, a rule change): undo what one AI connection wrote
    # in a period, as one batch that can itself be undone (Community-only; the batches live in the connection file)
    "bulk_revert_preview", "bulk_revert_apply", "bulk_revert_undo", "bulk_revert_batches",
    # v0.5 V3, a rule change made without the owner's approval at the time (the commit wrapper found the dialog
    # using the store); approved by the owner after the report on 2026-11-24 evening: the one-time migration of
    # what waited outside the memories (Community-only; its batch lives in the connection file)
    "migration_counts", "migrate_to_memories", "migrate_clear_all", "undo_migration",
    # v0.4.4 Forget completely, also for retracted memories, which only it lists (Community-only; gated by retract)
    "forget", "retracted", "retracted_count",
    # v0.4.4 move table: undo "To memories"; a proposed change added as a new memory (Community-only)
    "undo_move_inbox", "approve_review_as_new",
    # v0.4.4 U4: sort and filter facts (created date, sensitive mark), export of the chosen cards (read only)
    "memory_facts", "export_selected",
}


class EngineBoundaryTests(unittest.TestCase):
    def test_the_ui_never_opens_a_memory_store_or_sqlite_directly(self):
        for path in UI.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            with self.subTest(path=path.name):
                self.assertNotIn("SQLiteMemoryStore", text)
                self.assertNotIn("._store", text)
                self.assertIsNone(re.search(r"^\s*import sqlite3|^\s*from sqlite3", text, re.MULTILINE))

    def test_direct_service_calls_are_only_the_community_only_operations(self):
        used: set[str] = set()
        for path in UI.rglob("*.py"):
            used |= set(re.findall(r"\.service\.(\w+)\(", path.read_text(encoding="utf-8")))
        self.assertTrue(used <= ALLOWED_SERVICE_CALLS, used - ALLOWED_SERVICE_CALLS)


if __name__ == "__main__":
    unittest.main()
