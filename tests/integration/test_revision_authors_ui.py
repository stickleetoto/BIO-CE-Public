# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Revision authors on the memory screen (owner instruction 2026-11-21, work A-6; synthetic data, off screen).

The drawer says who saved a memory and who changed it last ("Codex가 저장 · 사용자가 앱에서 수정"), and History names
each revision's author. The AI author shown is the tool BIO CE made the connection for, never a model's own name; a
revision from before authors were recorded says the author is unknown; an undo names the revision it put back and
that revision's author. Korean and English.
"""

from __future__ import annotations

import tempfile
import unittest

from bio_ce.control_store import MODE_AUTO_MEMORY
from bio_ce.core.models import SourceProvenance
from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.inbox import inbox_scope
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from bio_ce.ui import i18n
from bio_ce.ui.hub.data import MEMORIES
from tests import legacy_v04
from tests.integration.test_auto_memory_ui import FakeManagedConnections
from tests.tk_support import new_tk_root

CODEX = {"kind": "ai", "host": "codex", "connection_id": "conn_test", "model_reported": "Claude Code"}


class RevisionAuthorsUiTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-authors-ui-")
        self.addCleanup(temp.cleanup)
        self.paths = AppDataPaths.under(temp.name)
        self.service = DesktopMemoryService(self.paths.user_database)
        self.connections = FakeManagedConnections(self.paths.user_database)
        self.connections.control.set_mode(self.connections.grant.connection_id, MODE_AUTO_MEMORY)
        general = self.connections.control.space("general")
        store = SQLiteMemoryStore(self.paths.user_database)
        # Saved by Codex (its model called itself "Claude Code"), then changed by the user in the app.
        saved = store.add(general.curated, title="Deploy day", content="The user deploys only on Fridays.",
                          source=SourceProvenance("ai-auto-memory", "codex:conn_test", {"author": CODEX}))
        # From before authors were recorded.
        self.legacy = store.add(general.curated, title="Indent", content="Four spaces, never tabs.",
                                source=SourceProvenance("user-entered", "bio-ce-desktop"))
        inbox = store.add(inbox_scope(general.curated), title="Deploy day",
                          content="The user deploys on Thursdays now.",
                          source=SourceProvenance("ai-auto-memory", "codex:conn_test", {"author": CODEX}))
        store.close()
        self.changed = self.service.revise(saved, title="Deploy day", content="The user deploys on Fridays, at noon.",
                                           source_ref="test")
        self.saved = saved
        # Moved into the memory, then undone: an undo that puts revision 2 back.
        # v0.5 V5: the v0.4 move and its undo (tests.legacy_v04, the writes the removed code made)
        moved = legacy_v04.move_inbox(self.service, self.connections.control, inbox.memory_id, title=inbox.title,
                                      content=inbox.content or "", update=self.changed)
        self.reverted = legacy_v04.undo_move_inbox(self.service, self.connections.control, inbox.memory_id, moved)
        self.root = new_tk_root()
        self.addCleanup(self.connections.close)
        self.app = BIOCEDesktop(self.root, self.service, self.paths, self.connections)
        self.addCleanup(self.app.close)
        self.root.after_cancel(self.app._maintenance_after)
        self.root.geometry(f"{self.app.theme.px(1200)}x{self.app.theme.px(760)}+0+0")
        self.hub = self.app.memories
        self.app.show_page("memories")
        self.settle()

    def tearDown(self) -> None:
        i18n.set_language("en")
        self.app.tasks.wait(10)

    def settle(self) -> None:
        for _ in range(5):
            self.root.update()

    def open(self, memory_id: str):
        self.hub.card_clicked(self.hub.grid.cards[f"{MEMORIES}:{memory_id}"])
        self.settle()
        return self.hub.drawer

    def history_rows(self, drawer) -> list[str]:
        drawer.history.set_open(True)
        self.settle()
        texts = []
        for row in drawer.history.body.winfo_children():
            for child in row.winfo_children():
                try:
                    texts.append(str(child.cget("text")))
                except Exception:  # noqa: BLE001 - frames without text
                    pass
        return texts

    def test_the_drawer_says_who_saved_and_who_changed_it_last_in_english(self):
        drawer = self.open(self.saved.memory_id)
        line = drawer.author_label._full
        self.assertEqual(line, "Saved by Codex · changed by an undo")
        self.assertNotIn("Claude Code", line, "a model's own name is never shown as the author")
        rows = " | ".join(self.history_rows(drawer))
        self.assertIn("Revision 4", rows)
        self.assertIn("Undo · back to revision 2 (You (app))", rows)
        self.assertIn("Codex", rows)
        self.assertIn("You (app)", rows)

    def test_a_memory_from_before_authors_were_recorded_says_so(self):
        drawer = self.open(self.legacy.memory_id)
        self.assertEqual(drawer.author_label._full, "Saved by an unknown author")
        self.assertIn("Author unknown", " | ".join(self.history_rows(drawer)))

    def test_korean(self):
        i18n.set_language("ko")  # the drawer's lines are made when it opens, so they come in Korean
        drawer = self.open(self.saved.memory_id)
        self.assertEqual(drawer.author_label._full, "Codex가 저장 · 되돌리기로 수정")
        rows = " | ".join(self.history_rows(drawer))
        self.assertIn("되돌리기 · 버전 2(사용자(앱))로 되돌림", rows)
        self.hub.close_drawer(force=True)
        self.settle()
        drawer = self.open(self.legacy.memory_id)
        self.assertEqual(drawer.author_label._full, "알 수 없는 작성자가 저장")


if __name__ == "__main__":
    unittest.main()
