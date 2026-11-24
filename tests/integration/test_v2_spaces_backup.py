# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v0.5 V2e (owner 2026-11-24; BIO_CE_V05_MODEL.md §6.3, M18): a backup carries the spaces' description, recall
kind and aliases, and the moves; a restore brings back description, recall and aliases (the current file's values
win) but not the moves. An older backup without them restores with no description and the kind's default.
Synthetic data only.
"""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.desktop import DesktopMemoryService


class SpacesBackupTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-v2-backup-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.service, self.control = self.folder("old-pc")
        self.alpha = self.control.create_space("Alpha")
        self.control.set_space_description(self.alpha.space_id, "The Alpha project.")
        self.control.set_space_recall(self.alpha.space_id, "always")
        self.control.add_space_alias(self.alpha.space_id, "알파")
        memory = self.service.add(title="Note", content="A note to move.", source_ref="t")
        self.control.record_space_move(memory_id=memory.memory_id, source=self.service.scope,
                                       target=self.alpha.curated, connection_id=None)
        self.backup = self.root / "backup.sqlite3"
        self.service.create_backup(self.backup)

    def folder(self, name: str):
        service = DesktopMemoryService(self.root / name / "data" / "memories.sqlite3")
        self.addCleanup(service.close)
        control = ControlStore(control_database_for(service.database))
        self.addCleanup(control.close)
        return service, control

    def moves(self, control: ControlStore) -> int:
        with closing(sqlite3.connect(control.path)) as raw:
            return raw.execute("SELECT COUNT(*) FROM space_moves").fetchone()[0]

    def test_a_new_folder_gets_description_recall_and_aliases_but_not_the_moves(self):
        service, control = self.folder("new-pc")
        service.restore_backup(self.backup, control=control)
        alpha = control.space(self.alpha.space_id)
        self.assertEqual((alpha.description, alpha.recall_kind), ("The Alpha project.", "always"))
        self.assertEqual(control.space_aliases()[self.alpha.space_id], ["알파"])
        self.assertEqual(self.moves(control), 0)

    def test_the_current_files_values_win(self):
        self.control.set_space_description(self.alpha.space_id, "Changed since the backup.")
        self.control.set_space_recall(self.alpha.space_id, "relevant")
        self.service.restore_backup(self.backup, control=self.control)
        alpha = self.control.space(self.alpha.space_id)
        self.assertEqual((alpha.description, alpha.recall_kind), ("Changed since the backup.", "project"))
        self.assertEqual(self.moves(self.control), 1, "this file's moves stay")

    def test_an_older_backup_restores_with_defaults(self):
        pair = self.backup.with_name(self.backup.stem + ".control.sqlite3")
        with closing(sqlite3.connect(pair)) as raw:  # as a v0.4.x pair file: none of the v0.5 parts
            raw.execute("ALTER TABLE spaces DROP COLUMN description")
            raw.execute("ALTER TABLE spaces DROP COLUMN recall")
            raw.execute("DROP TABLE space_aliases")
            raw.execute("DROP TABLE space_moves")
            raw.commit()
        service, control = self.folder("new-pc")
        service.restore_backup(self.backup, control=control)
        alpha = control.space(self.alpha.space_id)
        self.assertEqual((alpha.description, alpha.recall_kind), ("", "project"))
        self.assertEqual(control.space_aliases(), {})


if __name__ == "__main__":
    unittest.main()
