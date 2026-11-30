# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""V5 (owner 2-E, 2026-11-21): "Forget completely" of a deleted memory says how many kept inbox items go with it.

A memory deleted by an earlier build (or a direct store write) may still have kept items. Forgetting it erases them,
read from its last revision before the deletion, but the confirmation counted from the current revision, which a
deleted memory doesn't have, so it said nothing ("0"). The confirmation must name the number the forget then erases,
and an item another memory still keeps is neither counted nor erased.

v0.5 V7: the Tk screens are gone; the confirmation is the one Windows shows for the webview screens (rule 4)."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import SourceProvenance
from bio_ce.desktop import AppDataPaths, DesktopMemoryService
from bio_ce.inbox import kept_scope
from bio_ce.webview.bridge import Bridge, Context
from tests.integration.test_webview_bridge import FakeDialogs

HOST = SourceProvenance("ai-auto-memory", "codex:test", {"host": "codex", "stage": "inbox"})
USER = SourceProvenance("user-entered", "test")


class ForgetRetractedKeptCountTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-v5-")
        self.addCleanup(temp.cleanup)
        self.paths = AppDataPaths.under(Path(temp.name) / "BIO-CE")
        self.service = DesktopMemoryService(self.paths.user_database)
        self.addCleanup(self.service.close)
        self.control = ControlStore(control_database_for(self.paths.user_database))
        self.addCleanup(self.control.close)
        self.control.set_ui_language("ko")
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
        self.dialogs = FakeDialogs(answer=True)
        self.bridge = Bridge(Context(paths=self.paths, dialogs=self.dialogs, service=self.service,
                                     control=self.control))

    def left(self) -> list[str]:
        current = self.service._store.list_current(kept_scope(self.general.curated), limit=10)
        return [kept_id for kept_id in self.items if any(r.memory_id == kept_id for r in current)]

    def test_the_count_of_a_deleted_memory_is_what_forget_erases(self):
        self.assertEqual(self.service.kept_count(self.memory.memory_id), 2)

    def test_the_confirmation_names_the_number_and_forget_erases_that_many(self):
        result = self.bridge.forget(self.general.space_id, self.memory.memory_id)
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(self.dialogs.asked), 1)
        self.assertIn("수집함 항목 2개도 지워집니다", self.dialogs.asked[0][1])
        self.assertEqual(self.left(), [self.items[2]], "two erased, the one another memory keeps is left")

    def test_declining_erases_nothing(self):
        self.dialogs.answer = False
        self.assertFalse(self.bridge.forget(self.general.space_id, self.memory.memory_id)["ok"])
        self.assertEqual(self.left(), self.items)


if __name__ == "__main__":
    unittest.main()
