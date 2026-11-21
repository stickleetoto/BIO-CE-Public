# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""dev7 bundle (owner 2026-11-21): the candidate cards' quick check and five similar memories (``judge.card_view``,
a search per card, about 450 ms each at 100k memories) are worked out off the Tk thread, over a store of the
worker's own (an SQLite connection is never shared across threads). Meanwhile "Found in conversations" shows one
line; a refresh that comes while a computation runs never draws the earlier, stale cards."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from bio_ce.capture import judge
from bio_ce.control_store import MODE_AUTO_MEMORY
from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.ui.i18n import t
from tests.integration.test_auto_memory_ui import FakeManagedConnections
from tests.integration.test_desktop_ui_redesign import new_root

FIRST = "다크 모드는 별로야"
SECOND = "배포는 금요일에만 하자"
THIRD = "Write the release notes in English, every time"


def _labels(widget):
    for child in widget.winfo_children():
        if child.winfo_class() == "Label":
            yield child
        yield from _labels(child)


class CaptureCardsWorkerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-capture-worker-")
        self.paths = AppDataPaths.under(self.temp.name)
        self.service = DesktopMemoryService(self.paths.user_database)
        self.connections = FakeManagedConnections(self.paths.user_database)
        self.control = self.connections.control
        self.control.set_mode(self.connections.grant.connection_id, MODE_AUTO_MEMORY)
        self.root = new_root()
        self.app = BIOCEDesktop(self.root, self.service, self.paths, self.connections)
        self.root.update()
        self.app.tasks.wait(10)
        capture = self.service.capture(self.control, self.app.spaces())
        general = next(space for space in self.app.spaces() if space.is_general)
        now = datetime.now(timezone.utc)
        self.made = [capture.submit(general, title="", content=text, rule_id="R4", host="claude-code", quote=text,
                                    now=now + timedelta(minutes=index), session_id=f"s{index}")
                     for index, text in enumerate((FIRST, SECOND, THIRD))]
        self.threads: list[threading.Thread] = []
        self.release = threading.Event()
        self.release.set()
        self.hold_first_worker = False
        self._first_worker: threading.Thread | None = None
        original = judge.card_view

        def recording(*args, **kwargs):
            current = threading.current_thread()
            self.threads.append(current)
            if self.hold_first_worker and current is not threading.main_thread():
                if self._first_worker is None:
                    self._first_worker = current
                if current is self._first_worker:
                    self.release.wait(10)
            return original(*args, **kwargs)

        # Both names: the view may call it through the capture service or directly.
        patches = [patch("bio_ce.capture.judge.card_view", recording),
                   patch("bio_ce.capture.service.card_view", recording)]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def tearDown(self) -> None:
        self.release.set()
        self.app.tasks.wait(10)
        self.app.editor.load(None)
        self.app.close()
        self.connections.close()
        self.temp.cleanup()

    def open_tab(self, *, wait: bool = True):
        self.app.open_check("capture")
        self.root.update()
        if wait:
            self.app.tasks.wait(10)
            self.root.update()
        return self.app.memories.suggestions

    def test_card_views_are_not_worked_out_on_the_tk_thread(self):
        view = self.open_tab()
        self.assertEqual(set(view.capture_cards), {candidate.candidate_id for candidate in self.made},
                         "positive control: every card is drawn")
        self.assertTrue(self.threads, "card_view ran")
        self.assertNotIn(threading.main_thread(), self.threads, "never on the Tk thread")

    def test_a_line_shows_while_the_cards_are_prepared(self):
        self.release.clear()
        self.hold_first_worker = True
        view = self.open_tab(wait=False)
        shown = [label.cget("text") for label in _labels(view.capture_box)]
        self.assertIn(t("capture.preparing"), shown)
        self.assertEqual(view.capture_cards, {}, "no card before its view is ready")
        self.release.set()
        self.app.tasks.wait(10)
        self.root.update()
        shown = [label.cget("text") for label in _labels(view.capture_box)]
        self.assertNotIn(t("capture.preparing"), shown, "the line goes when the cards come")
        self.assertEqual(len(view.capture_cards), 3)

    def test_a_refresh_meanwhile_never_draws_stale_cards(self):
        self.release.clear()
        self.hold_first_worker = True
        view = self.open_tab(wait=False)  # the first computation waits, with all three candidates
        gone = self.made[0].candidate_id
        with patch.object(self.app.pending, "hidden", return_value={f"capture:{gone}"}):
            view.refresh()  # the second one: two candidates
            deadline = time.monotonic() + 10
            while not view.capture_cards and time.monotonic() < deadline:
                self.root.update()
                time.sleep(0.01)
            self.assertEqual(set(view.capture_cards), {c.candidate_id for c in self.made[1:]})
            self.release.set()  # the stale computation ends after the newer one was drawn
            self.app.tasks.wait(10)
            self.root.update()
        self.assertNotIn(gone, view.capture_cards, "the earlier computation's cards are not drawn")
        self.assertEqual(set(view.capture_cards), {c.candidate_id for c in self.made[1:]})
        from bio_ce.ui.hub.captured import CaptureCard
        drawn = [child for child in view.capture_box.winfo_children() if isinstance(child, CaptureCard)]
        self.assertEqual(len(drawn), 2, "each card drawn once")


if __name__ == "__main__":
    unittest.main()
