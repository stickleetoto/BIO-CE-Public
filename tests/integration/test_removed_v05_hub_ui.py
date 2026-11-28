# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""V5 split (move only; BIO_CE_V05_MODEL.md §9.3): the test of test_hub_ui.py for a feature v0.5 removes (dragging an
inbox card to another space's inbox), moved here unchanged with a copy of the class's set-up and the helpers it uses.
The V5 delete commit deletes this file.
"""

from __future__ import annotations

import tempfile
import unittest

from bio_ce.control_store import MODE_AUTO_MEMORY
from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.inbox import inbox_scope
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from bio_ce.ui.hub.data import INBOX, MEMORIES
from tests.integration.test_auto_memory_ui import FakeManagedConnections
from tests.integration.test_hub_ui import HOST
from tests.tk_support import new_tk_root


class HubUiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-hub-ui-")
        self.paths = AppDataPaths.under(self.temp.name)
        self.service = DesktopMemoryService(self.paths.user_database)
        self.connections = FakeManagedConnections(self.paths.user_database)
        self.control = self.connections.control
        self.control.set_mode(self.connections.grant.connection_id, MODE_AUTO_MEMORY)
        self.control.set_personal_enabled(True)
        self.general = self.control.space("general")
        self.first = self.service.add(title="Editor", content="The user edits in helix with a dark theme.",
                                      source_ref="test")
        self.second = self.service.add(title="Indent", content="Four spaces, never tabs.", source_ref="test")
        gone = self.service.add(title="Old phone", content="The user's phone number was 555-0100.",
                                source_ref="test")
        self.gone = self.service.retract(gone)
        self.gone_id = gone.memory_id
        self.service.use_space(PERSONAL_SPACE.curated)
        self.private = self.service.add(title="Running", content="The user runs every morning.", source_ref="test")
        self.service.use_space(self.general.curated)
        store = SQLiteMemoryStore(self.paths.user_database)
        self.inbox_item = store.add(inbox_scope(self.general.curated), title="Weekly sync",
                                    content="The team syncs on Mondays.", source=HOST)
        store.close()
        self.root = new_tk_root()
        self.app = BIOCEDesktop(self.root, self.service, self.paths, self.connections)
        self.root.after_cancel(self.app._maintenance_after)
        self.root.geometry(f"{self.app.theme.px(1200)}x{self.app.theme.px(760)}+0+0")
        self.hub = self.app.memories
        self.app.show_page("memories")
        self.settle()

    def tearDown(self) -> None:
        self.app.tasks.wait(10)
        self.app.editor.load(None)
        self.app.close()
        self.connections.close()
        self.temp.cleanup()

    def settle(self) -> None:
        for _ in range(5):
            self.root.update()

    def card(self, memory_id: str, state: str = MEMORIES):
        return self.hub.grid.cards[f"{state}:{memory_id}"]

    def test_an_inbox_card_can_be_dragged_to_another_space_inbox(self):
        hub = self.hub
        hub.show_state(INBOX)
        item = self.card(self.inbox_item.memory_id, INBOX).item
        self.assertTrue(hub.drag.begin([item]))
        self.assertEqual(hub.drag.finish("personal"), 1)
        self.service.use_space(PERSONAL_SPACE.curated)
        self.assertEqual([i.title for i in self.service.inbox()], ["Weekly sync"])
