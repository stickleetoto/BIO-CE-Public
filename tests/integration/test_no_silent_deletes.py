# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Invariant (owner request, 2026-11-16): no user action physically removes a memory row, except an explicit delete
(retracting a memory: its kept originals go with it, Undo import, Forget completely: v0.4.4). v0.5 V5: Discard and the
inbox expiry are gone; the migration and the daily pass are checked as actions that never remove a row.

Every action runs on one synthetic database; the memory and revision rows are compared before and after. Restore
replaces the database by design, so every row it removes must be in the backup it makes first. A positive control
runs an action that deletes a row on purpose and expects the check to catch it.
"""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.desktop import DesktopMemoryService
from bio_ce.exporter import ExportOptions
from bio_ce.importer import parse_text
from bio_ce.inbox import inbox_scope
from bio_ce.spaces import PERSONAL_SPACE
from tests import legacy_v04

GENERAL = MemoryScope("bio-ce-personal", "default")
INBOX = inbox_scope(GENERAL)
HOST = SourceProvenance("ai-host-auto-memory", "codex:test", {"host": "codex", "stage": "inbox"})


def rows(database: Path) -> dict[str, set[str]]:
    with closing(sqlite3.connect(f"file:{database}?mode=ro", uri=True)) as raw:
        memories = {f"{m}@{ns}" for m, ns in raw.execute("SELECT memory_id, namespace FROM memories")}
        revisions = {r for (r,) in raw.execute("SELECT revision_id FROM revisions")}
    return {"memories": {item.split("@")[0] for item in memories}, "revisions": revisions,
            "placed": memories}


class NoSilentDeletesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-no-silent-deletes-")
        self.root = Path(self.temp.name)
        self.database = self.root / "data" / "memories.sqlite3"
        self.service = DesktopMemoryService(self.database)
        self.control = ControlStore(control_database_for(self.database))
        self.control.set_personal_enabled(True)
        self.violations: list[str] = []

    def tearDown(self) -> None:
        self.service.close()
        self.control.close()
        self.temp.cleanup()

    @property
    def spaces(self):
        return (*self.control.spaces(), PERSONAL_SPACE)

    def host_saves(self, title: str, content: str) -> str:
        store = self.service._store  # what the MCP server of an earlier version did for a host in collect mode
        revision = store.add(INBOX, title=title, content=content, source=HOST)
        legacy_v04.inbox_seen(self.control, revision.memory_id)  # v0.5 V5: tests.legacy_v04
        return revision.memory_id

    def check(self, name: str, action, *, deletes: bool = False, restore: bool = False) -> object:
        before = rows(self.database)
        result = action()
        after = rows(self.database)
        gone_memories = before["memories"] - after["memories"]
        gone_revisions = before["revisions"] - after["revisions"]
        if restore:
            backups = sorted((self.database.parent / "backups").glob("auto-before-restore-*.sqlite3"))
            kept = rows(backups[-1]) if backups else {"memories": set(), "revisions": set()}
            gone_memories -= kept["memories"]
            gone_revisions -= kept["revisions"]
        if (gone_memories or gone_revisions) and not deletes:
            self.violations.append(f"{name}: removed {len(gone_memories)} memory rows, {len(gone_revisions)} "
                                   f"revision rows")
        return result

    def every_action(self) -> None:
        check = self.check
        note = check("add a memory", lambda: self.service.add(title="Editor", content="The user edits in helix.",
                                                              source_ref="test"))
        check("edit a memory", lambda: self.service.revise(note, title="Editor", content="The user edits in helix "
                                                           "with a dark theme.", source_ref="test"))
        for title, text in (("Deploys", "The team deploys on Fridays. Releases need a tag."),
                            ("Deploys", "The team deploys on Fridays."),
                            ("Coffee", "The user now drinks one cup of coffee every morning and green tea after "
                                       "lunch."),
                            ("Plants", "The user waters the balcony plants every Sunday morning."),
                            ("Plants", "The user waters the balcony plants every Sunday morning without fail."),
                            ("Invoices", "Invoices go out to clients on the first business day of a month."),
                            ("Invoices", "Invoices go out on the first business day of a month without fail.")):
            check("a host saves to the inbox", lambda t=title, x=text: self.host_saves(t, x))
        check("add a memory", lambda: self.service.add(title="Coffee", content="The user drinks two cups of coffee "
                                                       "every morning.", source_ref="test"))
        # v0.5 V5 (BIO_CE_V05_MODEL.md §9): sorting suggestions, the inbox move and Discard are gone (their steps
        # were here). An item an earlier version moved to the memories still has a kept original (tests.legacy_v04).
        item = self.host_saves("Ramen", "The user likes miso ramen with extra corn.")
        legacy_v04.move_inbox(self.service, self.control, item, title="Ramen",
                              content="The user likes miso ramen with extra corn.")
        target = self.service.add(title="Personal note", content="Something about the user.", source_ref="test")
        check("move a memory to Personal",
              lambda: self.service.move_memories(self.control, [target.memory_id], PERSONAL_SPACE.curated))
        planner = self.service.import_planner(self.spaces, size_limit=2000)
        preview = planner.preview(parse_text("[2025-02-01] - The user speaks Korean.\n[unknown] - The user is "
                                             "left-handed."), source="chatgpt", destination="general")
        batch = check("import", lambda: self.service.import_service(self.control, self.spaces).commit(preview))
        # Rule change, v0.5 V5 (§9.1): the export has no inbox option any more (was include_inbox=True).
        check("export", lambda: self.service.export_text(self.spaces, ExportOptions(space_ids=("general",)),
                                                         personal_allowed=True))
        backup = check("create a backup", lambda: self.service.create_backup(self.root / "manual.sqlite3"))
        check("add a memory", lambda: self.service.add(title="After backup", content="Added after the backup.",
                                                       source_ref="test"))
        check("restore a backup", lambda: self.service.restore_backup(backup, control=self.control), restore=True)
        check("turn Personal off", lambda: self.control.set_personal_enabled(False))
        check("turn Personal on", lambda: self.control.set_personal_enabled(True))
        # Rule change, v0.5 V5: the daily pass is no delete any more (it was "the inbox expiry pass", deletes=True):
        # the inbox expiry is gone; only a clean-up the person chose finishes, and candidates lose their text.
        check("the daily pass", lambda: (self.service.finish_cleanups(self.control),
                                         self.service.expire_old_candidates(self.control)))
        # v0.5: the one-time migration never removes a row, in either choice, nor its undo (§5).
        outcome = check("the migration: to memories",
                        lambda: self.service.migrate_to_memories(self.control, self.root / "exports"))
        check("undo the migration", lambda: self.service.undo_migration(self.control, outcome.batch_id))
        self.host_saves("Left over", "An inbox item an earlier version left after the first migration.")
        check("the migration: clear all", lambda: self.service.migrate_clear_all(self.control, self.root / "exports"))
        # Explicit deletes: allowed to remove rows.
        check("undo the import", lambda: self.service.import_service(self.control, self.spaces).undo(
            batch.batch_id), deletes=True)
        current = self.service.read(note.memory_id)
        check("retract a memory", lambda: self.service.retract(current), deletes=True)
        self.assertIn(note.memory_id, rows(self.database)["memories"])  # retraction never removes the memory itself
        doomed = self.service.add(title="Forget me", content="The user asked BIO CE to forget this.",
                                  source_ref="test")
        check("forget completely", lambda: self.service.forget(doomed, control=self.control), deletes=True)
        self.assertNotIn(doomed.memory_id, rows(self.database)["memories"])  # positive: forgetting removes the row
        (retracted,) = [r for r in self.service.retracted() if r.last.memory_id == note.memory_id]
        check("forget a retracted memory", lambda: self.service.forget(retracted.last, control=self.control),
              deletes=True)
        self.assertNotIn(note.memory_id, rows(self.database)["memories"])

    def test_no_action_removes_a_row_unless_it_is_a_delete(self):
        self.every_action()
        self.assertEqual(self.violations, [], "\n".join(self.violations))

    def test_the_check_catches_an_action_that_deletes_on_purpose(self):
        """Positive control: an ordinary-looking action that purges a row is reported."""
        item = self.host_saves("Doomed", "This inbox item is purged by a careless action.")
        self.check("careless action", lambda: self.service._store.purge(INBOX, [item]))
        self.assertEqual(len(self.violations), 1)
        self.assertIn("careless action: removed 1 memory rows", self.violations[0])


if __name__ == "__main__":
    unittest.main()
