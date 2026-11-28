# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""V5 split (move only; BIO_CE_V05_MODEL.md §9.3): the test of test_night_mutation_gaps.py for a feature v0.5 removes
(purging inbox items), moved here unchanged with a copy of the class's set-up and helpers. The V5 delete commit deletes
this file.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from bio_ce.core.models import MemoryScope
from bio_ce.inbox import inbox_scope
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from tests.integration.test_night_mutation_gaps import GENERAL, OTHER, SOURCE, _rows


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

    def test_purge_with_another_inbox_scope_deletes_nothing(self):
        elsewhere = self.add(inbox_scope(OTHER), "Other inbox", "A synthetic inbox item in another space.")
        result = self.store.purge(inbox_scope(GENERAL), [elsewhere])
        self.assertEqual(result.deleted, 0)
        self.assertEqual(self.memory_rows(elsewhere), (1, 1, 1))
