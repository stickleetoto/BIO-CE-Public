# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The Korean app shows no internal value or English on the Suggestions tab with candidates found in conversations
(spare F, 2026-11-21; the owner's leak rule of 2026-11-17). The screen-wide scan has no candidate in its data, so
this one adds three (one close to a memory, one loosely related, one with nothing similar) and scans the tab, with
the user's own words (titles, texts, quotes) taken out first."""

from __future__ import annotations

from datetime import datetime, timezone
import tempfile
import unittest

from bio_ce.control_store import MODE_AUTO_MEMORY
from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.ui.i18n import set_language
from tests.integration.test_auto_memory_ui import FakeManagedConnections
from tests.tk_support import new_tk_root
from tests.ui_text_scan import leaks, shown_texts

MEMORIES = [("보리차", "사용자는 매일 아침 보리차를 마신다."), ("녹차", "사용자는 사무실에서 오후에 녹차를 마신다.")]
CANDIDATES = [("아침 차", "사용자는 아침마다 보리차 한 잔을 마신다."), ("오후 차", "사용자는 오후에 녹차를 마신다."),
              ("배포", "사용자는 금요일에는 배포하지 않는다.")]


class CaptureTextLeakTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-capture-leaks-")
        self.paths = AppDataPaths.under(self.temp.name)
        self.service = DesktopMemoryService(self.paths.user_database)
        for title, text in MEMORIES:
            self.service.add(title=title, content=text, source_ref="test")
        self.connections = FakeManagedConnections(self.paths.user_database)
        self.control = self.connections.control
        self.control.set_mode(self.connections.grant.connection_id, MODE_AUTO_MEMORY)
        self.root = new_tk_root()
        self.app = BIOCEDesktop(self.root, self.service, self.paths, self.connections)
        self.root.after_cancel(self.app._maintenance_after)
        set_language("ko")
        self.app.retranslate() if hasattr(self.app, "retranslate") else None
        capture = self.service.capture(self.control, self.app.spaces())
        general = next(space for space in self.app.spaces() if space.is_general)
        for title, text in CANDIDATES:
            capture.submit(general, title=title, content=text, rule_id="R4", host="claude-code", quote=text,
                           now=datetime.now(timezone.utc))

    def tearDown(self) -> None:
        self.app.tasks.wait(10)
        self.app.editor.load(None)
        self.app.close()
        self.connections.close()
        self.temp.cleanup()

    def test_the_candidate_cards_show_no_internal_value_or_english(self):
        self.app.open_check("capture")  # D-110: a chip of "To check" (was the Suggestions tab)
        for _ in range(5):
            self.root.update()
        self.app.tasks.wait(10)  # dev7: the cards are prepared off the Tk thread
        self.root.update()
        view = self.app.memories.suggestions
        self.assertEqual(len(view.capture_cards), 3, "positive control: all three cards are drawn")
        for card in view.capture_cards.values():
            if card.more is not None:
                card.toggle_more()  # the folded ones too
        self.root.update()
        cards = [(path, text) for path, text in shown_texts(self.root) if "capturecard" in path.lower()]
        self.assertTrue(cards, "positive control: the scan reads the cards")
        user_data = [part for pair in MEMORIES + CANDIDATES for part in pair]
        self.assertEqual(leaks(cards, user_data), [])


if __name__ == "__main__":
    unittest.main()
