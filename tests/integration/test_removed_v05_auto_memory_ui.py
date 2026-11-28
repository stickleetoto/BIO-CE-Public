# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""V5 split (move only; BIO_CE_V05_MODEL.md §9.3): the tests of test_auto_memory_ui.py for a feature v0.5 removes (the
review queue on the dashboard, the sidebar and the "To check" tab), moved here unchanged with a copy of the class's
set-up. The V5 delete commit deletes this file.
"""

from __future__ import annotations

import tempfile
import unittest
from unittest.mock import patch

from bio_ce.control_store import MODE_AUTO_MEMORY
from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.ui.dialogs import ReviewEditDialog
from bio_ce.ui.hub.data import REVIEWS
from tests.integration.test_auto_memory_ui import FakeManagedConnections, review_item
from tests.integration.test_desktop_ui_redesign import new_root


class AutoMemoryConnectionsPageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-auto-ui-")
        self.paths = AppDataPaths.under(self.temp.name)
        self.service = DesktopMemoryService(self.paths.user_database)
        self.connections = FakeManagedConnections(self.paths.user_database)
        self.root = new_root()
        self.app = BIOCEDesktop(self.root, self.service, self.paths, self.connections)
        self.root.update()

    def tearDown(self) -> None:
        self.app.tasks.wait(10)
        self.app.editor.load(None)
        self.app.close()
        self.connections.close()
        self.temp.cleanup()

    def test_pending_reviews_show_on_dashboard_and_sidebar_and_host_status_is_not_clipped(self):
        app, control = self.app, self.connections.control
        app.show_page("dashboard")
        self.root.update()
        self.assertEqual(app.dashboard.review_value.cget("text"), "0")
        self.assertFalse(app.nav["memories"].badge.winfo_manager(), "no badge while nothing waits")
        for index in range(3):
            control.enqueue_review(host="codex", connection_id=self.connections.grant.connection_id, kind="create",
                                   title=f"Synthetic review {index}", content="synthetic", review_reason="test")
        app.show_page("memories")
        app.show_page("dashboard")
        self.root.update()
        # v0.4.4 owner decision Q1: the one number is the review queue, on Memories (where the reviews are now).
        self.assertEqual(app.dashboard.review_value.cget("text"), "3")
        self.assertEqual(app.nav["memories"].badge.cget("text"), "3")
        self.assertTrue(app.nav["memories"].badge.winfo_manager())
        self.assertFalse(app.nav["connections"].badge.winfo_manager(), "Connections shows no count any more")
        app.review_detail_target = None
        # D-110 (owner 2026-11-21): the number's link opens the "To check" tab, where reviews come first (was: the
        # Reviews tab).
        app.dashboard.review_detail.invoke()
        self.assertIs(app.current, app.memories)
        self.assertEqual((app.memories.state, app.memories.check_filter), ("check", "all"))
        self.assertEqual(len(app.memories.reviews.review_cards), 3)
        app.show_page("dashboard")
        # The status pill sits on its own line under the host name, inside the card.
        control.set_mode(self.connections.grant.connection_id, MODE_AUTO_MEMORY)
        app.hosts_changed()
        self.root.update()
        pill = app.dashboard.host_rows["codex"]
        card = app.dashboard.connections_card
        self.assertLessEqual(pill.winfo_rootx() + pill.winfo_reqwidth(), card.winfo_rootx() + card.winfo_width())
        self.assertGreaterEqual(pill.winfo_rootx(), card.winfo_rootx())

    def test_review_queue_approve_edit_retract_and_reject(self):
        app = self.app
        control = self.connections.control
        existing = self.service.add(title="Lab server", content="The lab server is build-07.", source_ref="user-input")
        common = dict(host="codex", connection_id=self.connections.grant.connection_id)
        first = control.enqueue_review(kind="create", title="Prefers short answers",
                                       content="The user prefers short answers.", review_reason="inferred", **common)
        second = control.enqueue_review(kind="create", title="Uses a standing desk",
                                        content="The user might use a standing desk.", review_reason="medium",
                                        **common)
        control.enqueue_review(kind="retract", title=existing.title, content=None, memory_id=existing.memory_id,
                               expected_revision_id=existing.revision_id,
                               review_reason="retraction always needs the user's approval", **common)
        control.enqueue_review(kind="create", title="Rejected idea", content="Synthetic idea to reject.",
                               review_reason="medium", **common)
        # v0.4.4: the review queue is the Reviews tab of the memory screen (moved from Connections).
        app.open_state(REVIEWS)
        page = app.memories.reviews
        # D-110: the reviews are sections of "To check" (was: "Reviews 4" on a tab of their own).
        self.assertEqual(app.memories.tabs["check"].text, "To check 4")
        self.assertEqual(app.memories.check_counts["change"], 1)
        self.assertEqual(app.memories.check_counts["new"], 3)

        page.approve(review_item(app, first))
        self.assertEqual(self.service.count(), 2)

        with patch.object(ReviewEditDialog, "ask", return_value=("Uses a standing desk", "The user uses a "
                                                                  "standing desk every afternoon.")):
            page.approve(review_item(app, second), edit=True)
        titles = {revision.title: revision for revision in self.service.list()}
        self.assertIn("every afternoon", titles["Uses a standing desk"].content)
        self.assertTrue(titles["Uses a standing desk"].source.metadata["edited"])

        retract = next(item for item in control.reviews() if item.kind == "retract")
        with patch.object(app, "confirm", return_value=True):
            page.approve(review_item(app, retract.review_id))
        self.assertNotIn("Lab server", {revision.title for revision in self.service.list()})

        page.reject(review_item(app, control.reviews()[0].review_id))
        self.assertEqual(control.pending_review_count(), 1, "a reject waits for Undo like a delete")
        app.pending.flush()
        self.assertEqual(control.pending_review_count(), 0)
        self.assertEqual(app.memories.tabs["check"].text, "To check 0")  # D-110 (was "Reviews 0")
        app.show_page("connections")
        self.assertTrue(app.connections.activity_list.winfo_children())

    def test_a_stale_review_card_cannot_apply_or_reject_a_handled_item(self):
        # U1-D1/D2: a card shown before the item was handled must not save it and must not raise.
        app = self.app
        control = self.connections.control
        review_id = control.enqueue_review(kind="create", title="Prefers tea", content="The user prefers green tea.",
                                           review_reason="inferred", host="codex",
                                           connection_id=self.connections.grant.connection_id)
        app.open_state(REVIEWS)
        page = app.memories.reviews
        stale = review_item(app, review_id)
        page.reject(stale)
        app.pending.flush()
        with patch.object(app, "notify") as notified:
            page.approve(stale)
        self.assertEqual(self.service.count(), 0, "a rejected suggestion was saved")
        self.assertEqual(notified.call_args.args[0], "warning")
        with patch.object(app, "notify") as notified:
            page.reject(stale)  # used to raise ControlStoreError out of the Tk callback
            app.pending.flush()
        self.assertEqual(notified.call_args.args[0], "warning")
        self.assertIn("already handled", notified.call_args.args[1])
        self.assertEqual(control.pending_review_count(), 0)


if __name__ == "__main__":
    unittest.main()
