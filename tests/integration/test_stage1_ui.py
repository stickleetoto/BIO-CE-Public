# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""LLM-only stage 1 on the memory screen (owner 2026-11-22; synthetic data, off screen): a deleted memory has "Bring
back"; a memory has "Mark wrong" (its text untouched, the drawer says it is marked) and its History rows "Back to
this version" (no text typed by the person)."""

from __future__ import annotations

import tempfile
import unittest
from unittest.mock import patch

from bio_ce.authorship import author_of
from bio_ce.control_store import MODE_AUTO_MEMORY
from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.ui.hub.data import MEMORIES, RETRACTED
from tests.integration.test_auto_memory_ui import FakeManagedConnections
from tests.tk_support import new_tk_root


class StageOneUiTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-stage1-ui-")
        self.addCleanup(temp.cleanup)
        self.paths = AppDataPaths.under(temp.name)
        self.service = DesktopMemoryService(self.paths.user_database)
        self.connections = FakeManagedConnections(self.paths.user_database)
        self.addCleanup(self.connections.close)
        self.connections.control.set_mode(self.connections.grant.connection_id, MODE_AUTO_MEMORY)
        self.deploy = self.service.add(title="Deploy day", content="The user deploys on Fridays.", source_ref="t")
        self.changed = self.service.revise(self.deploy, title="Deploy day", content="The user deploys on Thursdays.",
                                           source_ref="t")
        gone = self.service.add(title="Old phone", content="The phone number was 555-0100.", source_ref="t")
        self.gone = self.service.retract(gone)
        self.gone_id = gone.memory_id
        self.root = new_tk_root()
        self.app = BIOCEDesktop(self.root, self.service, self.paths, self.connections)
        self.addCleanup(self.app.close)
        self.root.after_cancel(self.app._maintenance_after)
        self.root.geometry(f"{self.app.theme.px(1200)}x{self.app.theme.px(760)}+0+0")
        self.hub = self.app.memories
        self.app.show_page("memories")
        self.settle()

    def tearDown(self) -> None:
        self.app.tasks.wait(10)

    def settle(self) -> None:
        for _ in range(5):
            self.root.update()

    def open(self, state: str, memory_id: str):
        self.hub.show_state(state)
        self.settle()
        item = next(item for item in self.hub.items if item.item_id == memory_id)
        self.assertTrue(self.hub.open_item(item))
        self.settle()
        return self.hub.drawer

    def test_a_deleted_memory_can_be_brought_back(self):
        drawer = self.open(RETRACTED, self.gone_id)
        self.assertTrue(drawer.restore_button.winfo_ismapped())
        drawer.restore_button.invoke()
        self.settle()
        back = self.service.read(self.gone_id)
        self.assertEqual(back.content, "The phone number was 555-0100.")
        self.assertEqual(author_of(back)["kind"], "revert")

    def test_mark_wrong_leaves_the_text_and_says_so(self):
        drawer = self.open(MEMORIES, self.deploy.memory_id)
        self.assertEqual(drawer.wrong_button.text, "Mark wrong")
        drawer.wrong_button.invoke()
        self.settle()
        self.assertTrue(self.service.flag_of(self.connections.control, self.deploy.memory_id))
        self.assertEqual(self.service.read(self.deploy.memory_id).revision_id, self.changed.revision_id)
        drawer = self.open(MEMORIES, self.deploy.memory_id)
        self.assertIn("marked wrong", str(drawer.inbox_meta.cget("text")))
        self.assertTrue(drawer.inbox_meta.winfo_ismapped(), "on its own line, not cut off after the authors")
        drawer.wrong_button.invoke()
        self.settle()
        self.assertFalse(self.service.flag_of(self.connections.control, self.deploy.memory_id))

    def test_back_to_an_earlier_version_from_history(self):
        drawer = self.open(MEMORIES, self.deploy.memory_id)
        drawer.history.set_open(True)
        self.settle()
        links = [child for row in drawer.history.body.winfo_children() for child in row.winfo_children()
                 if getattr(child, "text", None) == "Back to this version"]
        self.assertEqual(len(links), 1, "the current version has none")
        with patch.object(self.app, "confirm", return_value=True):
            links[0].invoke()
        self.settle()
        current = self.service.read(self.deploy.memory_id)
        self.assertEqual(current.content, self.deploy.content)
        self.assertEqual(author_of(current), {"kind": "revert", "reverted_to": self.deploy.revision_id})


if __name__ == "__main__":
    unittest.main()
