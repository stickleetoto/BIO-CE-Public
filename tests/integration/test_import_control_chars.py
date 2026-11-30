# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Control characters in an import (owner, 2026-11-19): line breaks and tabs stay, every other C0 control becomes a
space, and the preview says how many changed.

Before the day work (item E) one such character made its whole chunk of 100 entries fail at saving. The store
refuses C0 controls except tab, CR, and LF; an import splits lines first, so an entry never holds CR or LF.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.desktop import AppDataPaths, DesktopMemoryService
from bio_ce.importer import parse_text
from bio_ce.webview import texts as screen_texts
from bio_ce.webview.bridge import Bridge, Context
from tests.integration.test_webview_bridge import FakeDialogs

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
    """v0.5 V7: through the webview bridge (Settings → Import) instead of the Tk import page."""

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-import-controls-")
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.paths = AppDataPaths.under(self.folder / "BIO-CE")
        self.service = DesktopMemoryService(self.paths.user_database)
        self.addCleanup(self.service.close)
        self.control = ControlStore(control_database_for(self.paths.user_database))
        self.addCleanup(self.control.close)
        self.control.set_ui_language("en")
        self.dialogs = FakeDialogs()
        self.bridge = Bridge(Context(paths=self.paths, dialogs=self.dialogs, service=self.service,
                                     control=self.control))

    def preview(self, text: str) -> dict:
        source = self.folder / "export.txt"
        source.write_bytes(text.encode("utf-8"))
        self.dialogs.ask_open_file = lambda kinds=None: str(source)
        result = self.bridge.import_preview("chatgpt", "general")
        self.assertTrue(result["ok"], result)
        return result

    def test_the_preview_says_how_many_changed_and_the_text_saved_is_what_it_showed(self):
        result = self.preview(TEXT)
        self.assertEqual(result["replaced"], 6)
        self.assertEqual(screen_texts.texts("en")["import.replaced"].format(count=result["replaced"]),
                         "6 invisible control characters became blanks. Line breaks and tabs stay as they are.")
        shown = [item["content"] for item in result["items"]]
        self.assertTrue(self.bridge.import_commit(result["token"])["ok"])
        # Rule change, v0.5 V4c (BIO_CE_V05_MODEL.md §3): imported entries are memories of the space at once (they
        # were in its inbox).
        general = next(space for space in self.control.spaces() if space.space_id == "general")
        saved = sorted(item.content for item in self.service._store.list_current(general.curated, limit=50))
        self.assertEqual(saved, sorted(shown))
        self.assertIn("The user  likes\ttabs  in Go code.", saved)  # the tab is stored as it was

    def test_without_control_characters_there_is_no_line(self):
        self.assertEqual(self.preview("[2025-01-13] - The team ships on Fridays.\n")["replaced"], 0)


if __name__ == "__main__":
    unittest.main()
