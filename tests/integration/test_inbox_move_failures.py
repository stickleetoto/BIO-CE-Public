# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""D-114 (owner 2026-11-25; data_safety): a move from the inbox to the memories that fails never loses the item, and
says why.

``DesktopMemoryService.move_inbox`` is three steps, each its own transaction: the memory is added (or updated), the
inbox item goes to the kept area, the move is recorded. A failure is injected at each step (the error D-114 showed:
"database disk image is malformed"). Whatever step fails:

- the inbox item still exists exactly once, in the inbox or in its kept area, with the revision it had;
- no row is deleted;
- the cause is recorded (which step, the exception, SQLite's code) without any memory text, and the app's move
  action keeps the same reason for its "Not moved" answer.

What is left when a later step fails is pinned as it is today (the memory made, the item still in the inbox): the
move is not one transaction. Synthetic data only.
"""

from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.db_diagnostics import diagnostics_path
from bio_ce.desktop import DesktopMemoryService
from bio_ce.inbox import inbox_scope, kept_scope

GENERAL = MemoryScope("bio-ce-personal", "default")
INBOX = inbox_scope(GENERAL)
KEPT = kept_scope(INBOX)
HOST = SourceProvenance("ai-auto-memory", "codex:test", {"host": "codex", "stage": "inbox"})
SAID = "The user likes miso ramen with extra corn. marker-d114-7k2"


def malformed() -> sqlite3.DatabaseError:
    error = sqlite3.DatabaseError("database disk image is malformed")
    error.sqlite_errorcode, error.sqlite_errorname = 11, "SQLITE_CORRUPT"
    return error


class _MoveCase(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-move-fail-")
        self.addCleanup(temp.cleanup)
        self.database = Path(temp.name) / "data" / "memories.sqlite3"
        self.service = DesktopMemoryService(self.database)
        self.addCleanup(self.service.close)
        self.control = ControlStore(control_database_for(self.database))
        self.addCleanup(self.control.close)
        self.store = self.service._store
        self.food = self.service.add(title="Food", content="The user likes noodles.", source_ref="test")
        self.item = self.store.add(INBOX, title="Ramen", content=SAID, source=HOST)
        self.rows_before = self.counts()

    def counts(self) -> tuple[int, int]:
        with closing(sqlite3.connect(f"{self.database.as_uri()}?mode=ro", uri=True)) as raw:
            return (raw.execute("SELECT count(*) FROM memories").fetchone()[0],
                    raw.execute("SELECT count(*) FROM revisions").fetchone()[0])

    def where(self) -> dict:
        """Where the item is and what was made from it."""
        location = self.store.location(self.item.memory_id)
        made = [revision for revision in self.store.list_current(GENERAL, limit=50)
                if revision.source.metadata.get("from_inbox") == self.item.memory_id]
        return {"item_namespace": location[1] if location else None, "made": [r.title for r in made]}

    def assert_item_whole(self) -> None:
        location = self.store.location(self.item.memory_id)
        self.assertIsNotNone(location, "the inbox item is gone")
        scope = MemoryScope(*location)
        self.assertIn(scope, (INBOX, KEPT))
        current = self.store.read(scope, self.item.memory_id)
        self.assertEqual((current.revision_id, current.content), (self.item.revision_id, SAID))
        memories, revisions = self.counts()
        self.assertGreaterEqual(memories, self.rows_before[0], "a memory row was deleted")
        self.assertGreaterEqual(revisions, self.rows_before[1], "a revision row was deleted")

    def recorded(self) -> list[dict]:
        path = diagnostics_path(self.database)
        if not path.is_file():
            return []
        text = path.read_text(encoding="utf-8")
        self.assertNotIn("marker-d114-7k2", text, "the record holds memory text")
        self.assertNotIn("miso ramen", text)
        return [json.loads(line) for line in text.splitlines() if '"inbox.move"' in line]

    def move(self, **options):
        return self.service.move_inbox(self.control, self.item.memory_id, title="Ramen", content=SAID, **options)


class MoveFailureTests(_MoveCase):
    def test_the_add_fails_nothing_changed_and_the_cause_is_recorded(self):
        with mock.patch.object(self.store, "add", side_effect=malformed()):
            with self.assertRaises(sqlite3.DatabaseError) as raised:
                self.move()
        self.assert_item_whole()
        self.assertEqual(self.where(), {"item_namespace": INBOX.namespace, "made": []})
        self.assertEqual(self.counts(), self.rows_before)
        (record,) = self.recorded()
        self.assertEqual((record["step"], record["error"], record["sqlite_errorname"]),
                         ("add", "DatabaseError", "SQLITE_CORRUPT"))
        self.assertEqual(record["left"], {"item": "inbox", "memory_made": False})
        self.assertTrue(any("step add" in note for note in getattr(raised.exception, "__notes__", [])))
        self.assertEqual(self.move().title, "Ramen")  # and the same move works afterwards

    def test_reading_the_item_fails_and_nothing_changed(self):
        with mock.patch.object(self.store, "read", side_effect=malformed()):
            with self.assertRaises(sqlite3.DatabaseError):
                self.move()
        self.assertEqual(self.counts(), self.rows_before)
        (record,) = self.recorded()
        self.assertEqual((record["step"], record["left"]), ("read", {"item": "inbox", "memory_made": False}))
        self.assert_item_whole()

    def test_updating_a_memory_fails_and_the_memory_is_as_it_was(self):
        with mock.patch.object(self.store, "revise", side_effect=malformed()):
            with self.assertRaises(sqlite3.DatabaseError):
                self.move(update=self.food)
        self.assert_item_whole()
        self.assertEqual(self.store.read(GENERAL, self.food.memory_id).revision_id, self.food.revision_id)
        self.assertEqual(self.recorded()[0]["step"], "revise")

    def test_keeping_the_item_aside_fails_the_memory_is_made_and_the_item_is_still_in_the_inbox(self):
        with mock.patch.object(self.store, "move", side_effect=malformed()):
            with self.assertRaises(sqlite3.DatabaseError):
                self.move()
        self.assert_item_whole()
        # As it is today: both exist (the move is not one transaction); nothing is lost.
        self.assertEqual(self.where(), {"item_namespace": INBOX.namespace, "made": ["Ramen"]})
        (record,) = self.recorded()
        self.assertEqual((record["step"], record["left"]), ("keep_aside", {"item": "inbox", "memory_made": True}))

    def test_recording_the_move_fails_the_memory_is_made_and_the_item_is_kept_aside(self):
        with mock.patch.object(self.control, "record", side_effect=sqlite3.OperationalError("disk I/O error")):
            with self.assertRaises(sqlite3.OperationalError):
                self.move()
        self.assert_item_whole()
        self.assertEqual(self.where(), {"item_namespace": KEPT.namespace, "made": ["Ramen"]})
        (record,) = self.recorded()
        self.assertEqual((record["step"], record["left"]), ("record", {"item": "kept", "memory_made": True}))

    def test_an_error_that_is_not_from_sqlite_is_recorded_too(self):
        with mock.patch.object(self.store, "add", side_effect=PermissionError("access denied")):
            with self.assertRaises(PermissionError):
                self.move()
        (record,) = self.recorded()
        self.assertEqual((record["step"], record["error"], record["sqlite_errorname"]), ("add", "PermissionError", None))
        self.assert_item_whole()

    def test_a_refused_secret_is_not_a_failure_to_record(self):
        with self.assertRaises(ValueError):
            self.service.move_inbox(self.control, self.item.memory_id, title="Key",
                                    content="The deploy token is ghp_" + "A1b2C3d4" * 5)
        self.assertEqual(self.recorded(), [])
        self.assert_item_whole()


class ActionReasonTests(_MoveCase):
    """The app action (``HubActions.to_memories``) answers False for several reasons; the reason is kept in
    ``last_refusal``. No window: the action object with a stand-in for the app."""

    def setUp(self) -> None:
        super().setUp()
        from types import SimpleNamespace

        from bio_ce.ui.hub.actions import HubActions
        from bio_ce.ui.hub.data import INBOX as INBOX_STATE, HubItem

        self.app = mock.Mock()
        self.app.service = self.service
        self.app.connection_manager = SimpleNamespace(control=self.control)
        self.app.require_action.return_value = True
        self.app.edit_before_saving.return_value = ("Ramen", SAID)
        self.actions = HubActions(SimpleNamespace(app=self.app, close_drawer_for=mock.Mock()))
        self.shown = HubItem(INBOX_STATE, f"{INBOX_STATE}:{self.item.memory_id}", self.item.memory_id, None, "Ramen",
                             SAID, self.item.recorded_at)

    def test_a_failed_step_is_the_reason_and_the_person_is_told(self):
        with mock.patch.object(self.store, "add", side_effect=malformed()), \
                mock.patch.object(self.service, "similar_curated", return_value=None):
            self.assertFalse(self.actions.to_memories(self.shown))
        reason = self.actions.last_refusal
        self.assertEqual((reason["why"], reason["error"], reason["sqlite_errorname"]),
                         ("error", "DatabaseError", "SQLITE_CORRUPT"))
        self.assertTrue(any("step add" in note for note in reason["notes"]))
        self.assertEqual(self.app.notify.call_args.args[0], "error")
        self.assert_item_whole()

    def test_each_quiet_answer_has_its_reason_and_a_move_clears_it(self):
        self.app.require_action.return_value = False
        self.assertFalse(self.actions.to_memories(self.shown))
        self.assertEqual(self.actions.last_refusal, {"why": "not_allowed"})
        self.app.require_action.return_value = True
        self.app.edit_before_saving.return_value = None
        self.assertFalse(self.actions.to_memories(self.shown))
        self.assertEqual(self.actions.last_refusal, {"why": "edit_cancelled"})
        self.app.edit_before_saving.return_value = ("Ramen", SAID)
        with mock.patch.object(self.service, "similar_curated", return_value=None):
            self.assertTrue(self.actions.to_memories(self.shown))
        self.assertIsNone(self.actions.last_refusal)
        self.assertEqual(self.where(), {"item_namespace": KEPT.namespace, "made": ["Ramen"]})


if __name__ == "__main__":
    unittest.main()
