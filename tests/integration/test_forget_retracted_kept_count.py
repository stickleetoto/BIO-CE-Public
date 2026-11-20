# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""V5 (owner 2-E, 2026-11-21): "Forget completely" of a deleted memory says how many kept inbox items go with it.

A memory deleted by an earlier build (or a direct store write) may still have kept items. Forgetting it erases them,
read from its last revision before the deletion, but the confirmation counted from the current revision, which a
deleted memory doesn't have, so it said nothing ("0"). The dialog must name the number the forget then erases, and
an item another memory still keeps is neither counted nor erased."""

from __future__ import annotations

import tempfile
import unittest
from unittest.mock import patch

from bio_ce.control_store import MODE_AUTO_MEMORY
from bio_ce.core.models import SourceProvenance
from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.inbox import kept_scope
from bio_ce.ui.hub.data import RETRACTED
from bio_ce.ui.i18n import set_language
from tests.integration.test_auto_memory_ui import FakeManagedConnections
from tests.tk_support import new_tk_root

HOST = SourceProvenance("ai-auto-memory", "codex:test", {"host": "codex", "stage": "inbox"})
USER = SourceProvenance("user-entered", "test")


class ForgetRetractedKeptCountTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-v5-")
        self.paths = AppDataPaths.under(self.temp.name)
        self.service = DesktopMemoryService(self.paths.user_database)
        self.connections = FakeManagedConnections(self.paths.user_database)
        self.control = self.connections.control
        self.control.set_mode(self.connections.grant.connection_id, MODE_AUTO_MEMORY)
        self.general = self.control.space("general")
        store = self.service._store
        kept = kept_scope(self.general.curated)
        self.items = [store.add(kept, title=f"Kept {index}", content=f"Kept inbox item {index}.", source=HOST).memory_id
                      for index in range(3)]
        # M kept the three; another memory still keeps the third.
        self.memory = store.add(self.general.curated, title="Noodles", content="The user likes ramen.",
                                source=SourceProvenance("user-entered", "test", {"kept": self.items}))
        store.add(self.general.curated, title="Other", content="Another memory made from the third item.",
                  source=SourceProvenance("user-entered", "test", {"kept": [self.items[2]]}))
        # Deleted the old way: the kept items stay.
        store.retract(self.general.curated, self.memory.memory_id, expected_revision_id=self.memory.revision_id,
                      source=USER)
        self.root = new_tk_root()
        self.app = BIOCEDesktop(self.root, self.service, self.paths, self.connections)
        self.root.after_cancel(self.app._maintenance_after)
        set_language("ko")

    def tearDown(self) -> None:
        self.app.tasks.wait(10)
        self.app.editor.load(None)
        self.app.close()
        self.connections.close()
        self.temp.cleanup()

    def test_the_count_of_a_deleted_memory_is_what_forget_erases(self):
        self.assertEqual(self.service.kept_count(self.memory.memory_id), 2)

    def test_the_confirmation_names_the_number_and_forget_erases_that_many(self):
        hub = self.app.memories
        hub.show_state(RETRACTED)
        self.root.update()
        item = next(item for item in hub.items if item.item_id == self.memory.memory_id)
        asked = {}

        def confirm(**options):
            asked.update(options)
            return True

        with patch.object(self.app, "confirm", side_effect=confirm), \
                patch.object(self.service, "forget", wraps=self.service.forget) as forgot:
            self.assertTrue(hub.forget_item(item))
        self.assertIn("보관된 수집함 항목 2개도 지워집니다", " ".join(asked["points"]))
        self.assertEqual(forgot.call_count, 1)
        store = self.service._store
        left = [kept_id for kept_id in self.items
                if any(r.memory_id == kept_id for r in store.list_current(kept_scope(self.general.curated), limit=10))]
        self.assertEqual(left, [self.items[2]], "two erased, the one another memory keeps is left")


if __name__ == "__main__":
    unittest.main()
