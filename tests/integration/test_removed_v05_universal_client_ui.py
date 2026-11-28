# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""V5 split (move only; BIO_CE_V05_MODEL.md §9.3): the tests of test_universal_client_ui.py for a feature v0.5 removes
(review cards, and an edit that comes back as a proposal waiting for review), moved here unchanged with a copy of the
class's set-up and helpers. The V5 delete commit deletes this file.
"""

from __future__ import annotations

import tempfile
import tkinter as tk
import unittest
from unittest.mock import patch

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.engine.external import ExternalEngineAdapter
from bio_ce.ui.hub.data import REVIEWS
from tests.engine_fixtures import SyntheticTransport
from tests.integration.test_auto_memory_ui import FakeManagedConnections
from tests.integration.test_desktop_ui_redesign import FakeConnections
from tests.integration.test_universal_client_ui import CORE_ACTIVE, READS, PendingCommunity
from tests.tk_support import new_tk_root


class UniversalClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-universal-ui-")
        self.paths = AppDataPaths.under(self.temp.name)
        self.service = DesktopMemoryService(self.paths.user_database)
        self.community_note = self.service.add(title="Community only note",
                                               content="Stored only in the Community Engine database.",
                                               source_ref="user-input")
        self.root: tk.Tk | None = None
        self.app: BIOCEDesktop | None = None

    def tearDown(self) -> None:
        if self.app is not None:
            try:
                self.app.tasks.wait(10)
                self.app.editor.load(None)
                self.app.close()
            except tk.TclError:
                self.service.close()
        else:
            self.service.close()
        self.temp.cleanup()

    def open(self, connections=None, **options) -> BIOCEDesktop:
        self.root = new_tk_root()
        self.app = BIOCEDesktop(self.root, self.service, self.paths, connections or FakeConnections(), **options)
        self.root.update()
        return self.app

    def core(self, **transport) -> ExternalEngineAdapter:
        return ExternalEngineAdapter("core", SyntheticTransport(**transport), verified=READS)

    def test_review_cards_are_gated_and_say_nothing_is_stored_yet(self):
        control = ControlStore(control_database_for(self.paths.user_database))
        try:
            control.enqueue_review(host="codex", connection_id="conn_synthetic", kind="create", title="Prefers tea",
                                   content="The user prefers green tea.", review_reason="inferred")
        finally:
            control.close()
        # v0.4.4: reviews are a tab of the memory screen (they moved from Connections).
        app = self.open(FakeManagedConnections(self.paths.user_database))
        app.open_state(REVIEWS)
        cards = app.memories.reviews.review_cards
        self.assertIn("nothing changes before you approve", app.memories.reviews.intro_label.cget("text"))
        self.assertIn("Codex", cards[0].status_text)  # "tool · when · space"
        self.assertTrue(all(button.enabled for button in cards[0].buttons))
        app.close()
        self.service = DesktopMemoryService(self.paths.user_database)
        app = self.open(FakeManagedConnections(self.paths.user_database), engine=self.core(),
                        engine_selection=CORE_ACTIVE)
        app.open_state(REVIEWS)
        self.assertFalse(any(button.enabled for button in app.memories.reviews.review_cards[0].buttons))

    # Pending vs saved ----------------------------------------------------------------

    def test_a_pending_outcome_is_not_shown_as_saved(self):
        app = self.open(engine=PendingCommunity(self.service))
        app.start_new_memory()
        app.title_value.set("Needs review")
        app.content_value.insert("1.0", "This comes back as a proposal.")
        with patch.object(app, "notify") as notified:
            result = app.save_memory()
        self.assertIsNone(result)
        self.assertEqual(notified.call_args.kwargs["title"], "Waiting for your review")
        self.assertNotIn("saved", notified.call_args.kwargs["title"].lower())
        self.assertEqual(self.service.count(), 1, "nothing was stored")
