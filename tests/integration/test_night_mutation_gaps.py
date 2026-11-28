# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Gaps found by mutation testing of the data-safety paths (night run 2026-11-19, item 8).

Each test kills mutants that the data-safety bundle and the related modules let through: a delete or a move must
touch only the memory it names, in the scope it names, and leave every other memory and its search rows alone.
"""

from __future__ import annotations

from pathlib import Path
import sqlite3
import tempfile
import unittest

from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.inbox import inbox_scope
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

GENERAL = MemoryScope("bio-ce-personal", "default")
OTHER = MemoryScope("bio-ce-personal", "other-space")
OTHER_PROJECT = MemoryScope("another-project", "default")
SOURCE = SourceProvenance("fixture", "fixture:night-mutation", {"synthetic": True})


def _rows(database: Path, sql: str, params=()) -> list[tuple]:
    connection = sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True)
    try:
        return connection.execute(sql, params).fetchall()
    finally:
        connection.close()


class StoreScopeGapTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-night-mut-")
        self.database = Path(self.temp.name) / "memories.sqlite3"
        self.store = SQLiteMemoryStore(self.database)

    def tearDown(self) -> None:
        self.store.close()
        self.temp.cleanup()

    def add(self, scope: MemoryScope, title: str, content: str) -> str:
        return self.store.add(scope, title=title, content=content, source=SOURCE).memory_id

    def memory_rows(self, memory_id: str) -> tuple[int, int, int]:
        return (len(_rows(self.database, "SELECT 1 FROM memories WHERE memory_id = ?", (memory_id,))),
                len(_rows(self.database, "SELECT 1 FROM revisions WHERE memory_id = ?", (memory_id,))),
                len(_rows(self.database, "SELECT 1 FROM memory_fts WHERE memory_id = ?", (memory_id,))))

    def test_erase_with_another_spaces_scope_deletes_nothing(self):
        elsewhere = self.add(OTHER, "Elsewhere", "A synthetic memory in another space.")
        result = self.store.erase(GENERAL, [elsewhere])
        self.assertEqual(result.deleted, 0)
        self.assertEqual(self.memory_rows(elsewhere), (1, 1, 1))

    def test_erase_with_another_projects_scope_deletes_nothing(self):
        elsewhere = self.add(OTHER_PROJECT, "Other project", "A synthetic memory in another project.")
        result = self.store.erase(GENERAL, [elsewhere])
        self.assertEqual(result.deleted, 0)
        self.assertEqual(self.memory_rows(elsewhere), (1, 1, 1))

    # v0.5 V5: back from test_removed_v05_night_mutation_gaps.py: store.purge stays (the clean-up of inbox items an
    # earlier version left uses it, inbox.finish_pending_cleanups).
    def test_purge_with_another_inbox_scope_deletes_nothing(self):
        elsewhere = self.add(inbox_scope(OTHER), "Other inbox", "A synthetic inbox item in another space.")
        result = self.store.purge(inbox_scope(GENERAL), [elsewhere])
        self.assertEqual(result.deleted, 0)
        self.assertEqual(self.memory_rows(elsewhere), (1, 1, 1))

    def test_erase_leaves_every_other_memory_and_its_search_rows(self):
        gone = self.add(GENERAL, "Forget me", "Synthetic text that goes.")
        stays = self.add(GENERAL, "Keep me", "Synthetic lighthouse text that stays.")
        revised = self.store.revise(GENERAL, stays, expected_revision_id=self.store.read(GENERAL, stays).revision_id,
                                    title="Keep me", content="Synthetic lighthouse text, revised.", source=SOURCE)
        self.assertEqual(self.store.erase(GENERAL, [gone]).deleted, 1)
        self.assertEqual(self.memory_rows(gone), (0, 0, 0))
        self.assertEqual(self.memory_rows(stays), (1, 2, 2))
        self.assertEqual(self.store.read(GENERAL, stays).revision_id, revised.revision_id)
        self.assertEqual([hit.memory_id for hit in self.store.search(GENERAL, "lighthouse")], [stays])

    def test_move_from_a_scope_the_memory_is_not_in_moves_nothing(self):
        elsewhere = self.add(OTHER, "Elsewhere", "A synthetic memory in another space.")
        other_project = self.add(OTHER_PROJECT, "Other project", "A synthetic memory in another project.")
        target = MemoryScope("bio-ce-personal", "target-space")
        self.assertEqual(self.store.move(GENERAL, target, [elsewhere, other_project]), 0)
        self.assertEqual(self.store.read(OTHER, elsewhere).memory_id, elsewhere)
        self.assertEqual(self.store.read(OTHER_PROJECT, other_project).memory_id, other_project)
        self.assertEqual(_rows(self.database, "SELECT project, namespace FROM memory_fts WHERE memory_id = ?",
                               (elsewhere,)), [(OTHER.project, OTHER.namespace)])

    def test_move_changes_only_the_named_memorys_search_rows(self):
        moved = self.add(GENERAL, "Moving", "Synthetic text that moves.")
        stays = self.add(GENERAL, "Staying", "Synthetic text that stays.")
        self.assertEqual(self.store.move(GENERAL, OTHER, [moved]), 1)
        self.assertEqual(_rows(self.database, "SELECT project, namespace FROM memory_fts WHERE memory_id = ?",
                               (stays,)), [(GENERAL.project, GENERAL.namespace)])
        self.assertEqual(_rows(self.database, "SELECT project, namespace FROM memories WHERE memory_id = ?",
                               (stays,)), [(GENERAL.project, GENERAL.namespace)])


class StoreAddValidationGapTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-night-mut-add-")
        self.database = Path(self.temp.name) / "memories.sqlite3"
        self.store = SQLiteMemoryStore(self.database)

    def tearDown(self) -> None:
        self.store.close()
        self.temp.cleanup()

    def count(self) -> int:
        return len(_rows(self.database, "SELECT 1 FROM memories"))

    def test_add_with_an_existing_id_is_refused_and_never_replaces_that_memory(self):
        from bio_ce.core.models import RevisionConflictError

        first = self.store.add(GENERAL, memory_id="mem_night_mutation_dup", title="Original", content="Kept.",
                               source=SOURCE)
        with self.assertRaises(RevisionConflictError):
            self.store.add(GENERAL, memory_id="mem_night_mutation_dup", title="Intruder", content="Must not win.",
                           source=SOURCE)
        current = self.store.read(GENERAL, first.memory_id)
        self.assertEqual((current.revision_id, current.content), (first.revision_id, "Kept."))
        self.assertEqual(len(_rows(self.database, "SELECT 1 FROM revisions")), 1)

    def test_add_keeps_an_empty_body(self):
        added = self.store.add(GENERAL, title="Title only", content="", source=SOURCE)
        self.assertEqual(self.store.read(GENERAL, added.memory_id).content, "")

    def test_add_refuses_a_validity_interval_that_ends_before_it_starts_and_stores_nothing(self):
        from bio_ce.core.models import ValidationError

        with self.assertRaises(ValidationError):
            self.store.add(GENERAL, title="Backwards", content="Synthetic.", source=SOURCE,
                           valid_from="2026-02-01T00:00:00Z", valid_until="2026-01-01T00:00:00Z")
        self.assertEqual(self.count(), 0)

    def test_add_refuses_a_source_that_is_not_a_provenance_and_stores_nothing(self):
        from bio_ce.core.models import ValidationError

        with self.assertRaises(ValidationError):
            self.store.add(GENERAL, title="Bad source", content="Synthetic.", source="not-a-provenance")
        self.assertEqual(self.count(), 0)


class _NoLoopRoot:
    """A window that is closing: scheduling a timer fails."""

    def after(self, _ms, _callback):
        raise RuntimeError("no event loop")

    def after_cancel(self, _name):
        raise AssertionError("no timer was made")


class _ClosingApp:
    def __init__(self) -> None:
        self.root = _NoLoopRoot()
        self.notices: list[tuple] = []

    def notify(self, *args, **kwargs):
        self.notices.append((args, kwargs))


class PendingDeleteGapTests(unittest.TestCase):
    def test_without_an_event_loop_the_delete_runs_at_once_and_is_never_left_waiting(self):
        from bio_ce.ui.pending import PendingDeletes

        app = _ClosingApp()
        pending = PendingDeletes(app)
        ran: list[str] = []
        pending.defer(("m1",), lambda: ran.append("deleted"), message="Deleted", title="Deleted")
        self.assertEqual(ran, ["deleted"])  # run now, not left behind with no timer
        self.assertEqual(pending.hidden(), frozenset())
        self.assertFalse(pending.undo())
        self.assertEqual(app.notices, [])  # no Undo is offered for a delete that already ran


if __name__ == "__main__":
    unittest.main()
