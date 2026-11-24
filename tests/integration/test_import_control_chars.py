# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Control characters in an import (owner, 2026-11-19): line breaks and tabs stay, every other C0 control becomes a
space, and the preview says how many changed.

Before the day work (item E) one such character made its whole chunk of 100 entries fail at saving. The store
refuses C0 controls except tab, CR, and LF; an import splits lines first, so an entry never holds CR or LF.
"""

from __future__ import annotations

import tempfile
import unittest

from bio_ce.control_store import MODE_AUTO_MEMORY
from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.importer import parse_text
from bio_ce.spaces import PERSONAL_SPACE
from tests.integration.test_auto_memory_ui import FakeManagedConnections
from tests.integration.test_desktop_ui_redesign import new_root

TEXT = ("[2025-01-12] - The user\x01 likes\ttabs\x07 in Go code.\n"
        "[2025-01-13] - The team ships on Fridays.\r\n"
        "[2025-01-14] - Every\x00other\x1b control\x0b goes\x0c.\n")


class ControlCharacterParseTests(unittest.TestCase):
    def test_tabs_stay_other_controls_become_spaces_and_are_counted(self):
        entries = parse_text(TEXT).entries
        self.assertEqual([entry.content for entry in entries],
                         ["The user  likes\ttabs  in Go code.", "The team ships on Fridays.",
                          "Every other  control  goes ."])
        self.assertEqual([entry.replaced for entry in entries], [2, 0, 4])

    def test_every_c0_control_but_tab_line_feed_and_carriage_return_is_replaced(self):
        for code in range(0x20):
            with self.subTest(code=code):
                (entry,) = parse_text(f"- A{chr(code)}B ends here.").entries if code not in (0x0a, 0x0d) else \
                    (None,)
                if entry is None:
                    continue  # a line break splits the entry; never a character of one
                expected = "A\tB ends here." if code == 0x09 else "A B ends here."
                self.assertEqual((entry.content, entry.replaced), (expected, 0 if code == 0x09 else 1))

    def test_nothing_else_changes(self):
        (entry,) = parse_text("- 사용자는 é 와 😀, DEL\x7f 그대로.").entries
        self.assertEqual(entry.content, "사용자는 é 와 😀, DEL\x7f 그대로.")  # only C0 controls (not DEL)
        self.assertEqual(entry.replaced, 0)


class ControlCharacterImportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-import-controls-")
        self.paths = AppDataPaths.under(self.temp.name)
        self.service = DesktopMemoryService(self.paths.user_database)
        self.connections = FakeManagedConnections(self.paths.user_database)
        self.control = self.connections.control
        self.control.set_mode(self.connections.grant.connection_id, MODE_AUTO_MEMORY)
        self.root = new_root()
        self.app = BIOCEDesktop(self.root, self.service, self.paths, self.connections)
        self.root.update()
        self.app.show_page("import")
        self.page = self.app.importer
        self.root.update()

    def tearDown(self) -> None:
        self.app.tasks.wait(10)
        self.app.editor.load(None)
        self.app.close()
        self.connections.close()
        self.temp.cleanup()

    def preview(self, text: str) -> None:
        self.page.set_text(text)
        self.assertTrue(self.page.choose_destination("general"))
        self.page.start_preview()
        self.app.tasks.wait(30)
        self.root.update()

    def test_the_preview_says_how_many_changed_and_the_text_saved_is_what_it_showed(self):
        self.preview(TEXT)
        self.assertEqual(self.page.preview.summary()["replaced"], 6)
        self.assertTrue(self.page.replaced_note.winfo_manager())
        self.assertEqual(self.page.replaced_note.cget("text"),
                         "6 invisible control characters became blanks. Line breaks and tabs stay as they are.")
        shown = [item.content for item in self.page.preview.items]
        spaces = (*self.control.spaces(), PERSONAL_SPACE)
        self.service.import_service(self.control, spaces).commit(self.page.preview)
        # Rule change, v0.5 V4c (BIO_CE_V05_MODEL.md §3): imported entries are memories of the space at once (they
        # were in its inbox).
        general = next(space for space in spaces if space.space_id == "general")
        saved = sorted(item.content for item in self.service._store.list_current(general.curated, limit=50))
        self.assertEqual(saved, sorted(shown))
        self.assertIn("The user  likes\ttabs  in Go code.", saved)  # the tab is stored as it was

    def test_without_control_characters_there_is_no_line(self):
        self.preview("[2025-01-13] - The team ships on Fridays.\n")
        self.assertEqual(self.page.preview.summary()["replaced"], 0)
        self.assertFalse(self.page.replaced_note.winfo_manager())


if __name__ == "__main__":
    unittest.main()
