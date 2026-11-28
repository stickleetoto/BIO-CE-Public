# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""V5 split (move only; BIO_CE_V05_MODEL.md §9.3): the test of test_personal_space.py for a feature v0.5 removes
(moving inbox items into another space's inbox), moved here unchanged with a copy of the class's set-up. The V5 delete
commit deletes this file.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from bio_ce.control_store import ControlStore
from bio_ce.core.models import MemoryScope, ValidationError
from bio_ce.desktop import DesktopMemoryService
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from tests.integration.test_personal_space import PERSONAL, PERSONAL_INBOX
from tests.integration.test_spaces_mcp_and_hooks import GENERAL, USER


class PersonalMoveTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-personal-move-")
        self.database = Path(self.temp.name) / "data" / "memories.sqlite3"
        self.service = DesktopMemoryService(self.database)
        self.control = ControlStore(self.database.with_name("control.sqlite3"))

    def tearDown(self) -> None:
        self.service.close()
        self.control.close()
        self.temp.cleanup()

    def test_inbox_items_move_to_the_other_inbox_and_stages_never_mix(self):
        store = SQLiteMemoryStore(self.database)
        item = store.add(MemoryScope(GENERAL.project, "default.inbox"), title="Clinic", content="Dentist on Monday.",
                         source=USER)
        with self.assertRaises(ValidationError):
            store.move(GENERAL, PERSONAL_INBOX, [item.memory_id])
        store.close()
        result = self.service.move_memories(self.control, [item.memory_id], PERSONAL, inbox=True)
        self.assertEqual(result["moved"], 1)
        self.service.use_space(PERSONAL)
        self.assertEqual([r.memory_id for r in self.service.inbox()], [item.memory_id])
