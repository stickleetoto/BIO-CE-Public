# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The "To check" tab (design BIO_CE_V045_REVIEW_TAB_DESIGN.md, plan A approved by the owner on 2026-11-21, D-110).

- two tabs: Memories and To check; To check holds the reviews, the candidates found in conversations, the cleanup
  suggestions, and the inbox in one list, most urgent first: memory changes, new memories to check, found in
  conversations, cleanup suggestions, then the inbox, folded;
- chips filter by section; the inbox chip opens the inbox's card view;
- "all at once" exists only for cleanup suggestions: never for memory changes, retractions, or candidates;
- the tab's number and the dashboard's leave the folded inbox out; the inbox's number stands small beside the
  dashboard's."""

from __future__ import annotations

from datetime import datetime, timezone
import os
import tempfile
import unittest
from unittest.mock import patch

from bio_ce.control_store import MODE_AUTO_MEMORY
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.inbox import inbox_scope
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from bio_ce.ui.hub.data import INBOX
from tests.integration.test_auto_memory_ui import FakeManagedConnections
from tests.integration.test_desktop_ui_redesign import new_root

GENERAL = MemoryScope("bio-ce-personal", "default")
HOST = SourceProvenance("ai-auto-memory", "codex:test", {"host": "codex", "guess": True, "stage": "inbox"})


def packed(widget) -> list:
    return [child for child in widget.pack_slaves()]


class CheckTabTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-check-tab-")
        self.paths = AppDataPaths.under(self.temp.name)
        store = SQLiteMemoryStore(self.paths.user_database)
        self.existing = store.add(GENERAL, title="Lab server", content="The lab server is build-07.",
                                  source=SourceProvenance("user-entered", "test"))
        self.inbox_item = store.add(inbox_scope(GENERAL), title="Weekly sync",
                                    content="The team syncs every Monday morning about releases.", source=HOST)
        store.close()
        self.service = DesktopMemoryService(self.paths.user_database)
        self.connections = FakeManagedConnections(self.paths.user_database)
        self.control = self.connections.control
        self.control.set_mode(self.connections.grant.connection_id, MODE_AUTO_MEMORY)
        common = dict(host="codex", connection_id=self.connections.grant.connection_id)
        self.control.enqueue_review(kind="create", title="Prefers short answers",
                                    content="The user prefers short answers.", review_reason="inferred", **common)
        self.control.enqueue_review(kind="update", title="Lab server", content="The lab server is build-09.",
                                    memory_id=self.existing.memory_id,
                                    expected_revision_id=self.existing.revision_id, review_reason="medium", **common)
        self.root = new_root()
        with patch.dict(os.environ, {"BIO_CE_UI_LANGUAGE": "ko"}):
            self.app = BIOCEDesktop(self.root, self.service, self.paths, self.connections)
        self.root.after_cancel(self.app._maintenance_after)
        self.root.update()
        capture = self.service.capture(self.control, self.app.spaces())
        general = next(space for space in self.app.spaces() if space.is_general)
        self.candidate = capture.submit(general, title="", content="배포는 금요일에만 하자", rule_id="R4",
                                        host="claude-code", now=datetime.now(timezone.utc))
        self.hub = self.app.memories

    def tearDown(self) -> None:
        self.app.tasks.wait(10)
        self.app.editor.load(None)
        self.app.close()
        self.connections.close()
        self.temp.cleanup()

    def open(self, part: str = "all"):
        self.app.open_check(part)
        self.root.update()
        self.app.tasks.wait(10)  # dev7: the candidate cards are prepared off the Tk thread
        self.root.update()
        return self.hub.check

    def test_two_tabs_and_the_sections_in_order_with_the_inbox_folded(self):
        view = self.open()
        self.assertEqual(list(self.hub.tabs), ["memories", "check"])
        self.assertEqual(self.hub.tabs["check"].text, "확인할 것 3", "2 reviews + 1 candidate, not the inbox")
        body = view.scroll.body
        self.assertEqual(packed(body), [view.reviews, view.suggestions, view.inbox])
        headers = [child.cget("text") for child in view.reviews.list.pack_slaves()
                   if child.winfo_class() == "Label"]
        self.assertEqual(headers, ["기억 바꾸기 · 1개", "새 기억 확인 · 1개"], "changes before guesses")
        self.assertIn(self.candidate.candidate_id, view.suggestions.capture_cards)
        self.assertFalse(view.inbox.opened, "the inbox is folded")
        self.assertEqual(view.inbox_items[0].item_id, self.inbox_item.memory_id)
        self.assertEqual(self.hub.check_chips.chips[INBOX].text, "수집함 1")

    def test_chips_show_one_section_and_the_inbox_chip_opens_its_cards(self):
        view = self.open("capture")
        self.assertEqual(packed(view.scroll.body), [view.suggestions])
        self.assertEqual(packed(view.suggestions), [view.suggestions.capture_box])
        view = self.open("change")
        self.assertEqual(packed(view.scroll.body), [view.reviews])
        self.assertEqual([item.record.kind for item in view.reviews.items], ["update"])
        view = self.open("new")
        self.assertEqual([item.record.kind for item in view.reviews.items], ["create"])
        self.hub.check_chips.chips[INBOX].invoke()
        self.root.update()
        self.assertEqual(self.hub.state, INBOX)
        self.assertEqual(self.hub.tabs["check"].variant, "tab_selected")
        self.assertIn(f"inbox:{self.inbox_item.memory_id}", self.hub.grid.cards)
        self.hub.tabs["check"].invoke()
        self.root.update()
        self.assertEqual((self.hub.state, self.hub.check_filter), ("check", "all"), "the tab itself: everything")

    def test_all_at_once_only_for_cleanup_suggestions(self):
        view = self.open()
        suggestions = view.suggestions
        self.assertIs(suggestions.approve_all.master.master, suggestions.suggest_part)
        for card in suggestions.capture_cards.values():
            self.assertFalse(hasattr(card, "approve_all"))
        texts = " ".join(child.cget("text") for child in _labels(view.reviews))
        self.assertNotIn("모두", texts, "no approve-all for memory changes or guesses")

    def test_the_folded_inbox_keeps_and_opens(self):
        view = self.open()
        with patch.object(self.hub.do, "to_memories", return_value=True) as kept:
            next(b for b in _buttons(view.inbox_rows) if b.text == "기억으로").invoke()
        kept.assert_called_once()
        next(b for b in _buttons(view.inbox_rows) if b.text == "열기").invoke()
        self.root.update()
        self.assertEqual(self.hub.state, INBOX)
        self.assertTrue(self.hub.drawer_open)

    def test_the_dashboard_counts_to_check_without_the_inbox(self):
        self.app.show_page("dashboard")
        self.app.refresh_badges()
        self.root.update()
        dashboard = self.app.dashboard
        self.assertEqual(dashboard.review_value.cget("text"), "3")
        self.assertEqual(dashboard.inbox_value.cget("text"), "수집함 1")
        self.assertEqual(self.app.nav["memories"].badge_count, 2, "the sidebar badge stays the review queue")
        dashboard.review_detail.invoke()
        self.root.update()
        self.assertEqual((self.hub.state, self.hub.check_filter), ("check", "all"))


def _labels(widget):
    for child in widget.winfo_children():
        if child.winfo_class() == "Label":
            yield child
        yield from _labels(child)


def _buttons(widget):
    from bio_ce.ui.widgets import Button

    for child in widget.winfo_children():
        if isinstance(child, Button):
            yield child
        yield from _buttons(child)


if __name__ == "__main__":
    unittest.main()
