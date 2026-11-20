# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The dashboard's capture lines (design R2 §7.2: "N candidates found in conversations", "N expired this week") fit
in the review card, in English and Korean, at the minimum window and at 1200 px where the card is narrowest (four
cards in a row). The layout audit's own data has no candidate, so it never showed these lines; the English expired
line was found cut off ("candidate expired this wee") in the self screen check of 2026-11-21."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
import tempfile
import unittest
from unittest.mock import patch

from bio_ce.control_store import MODE_AUTO_MEMORY
from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.ui import i18n
from bio_ce.ui.app import MINIMUM_SIZE
from tests.integration.test_auto_memory_ui import FakeManagedConnections
from tests.integration.test_desktop_ui_redesign import new_root
from tests.ui_audit import audit


class CaptureDashboardLayoutTests(unittest.TestCase):
    def check(self, language: str, size: tuple[int, int] | None) -> list[str]:
        with tempfile.TemporaryDirectory(prefix="bio-ce-capture-dash-") as temp:
            paths = AppDataPaths.under(temp)
            service = DesktopMemoryService(paths.user_database)
            connections = FakeManagedConnections(paths.user_database)
            control = connections.control
            control.set_mode(connections.grant.connection_id, MODE_AUTO_MEMORY)
            root = new_root()
            with patch.dict(os.environ, {"BIO_CE_UI_LANGUAGE": language}):
                app = BIOCEDesktop(root, service, paths, connections)
            try:
                root.after_cancel(app._maintenance_after)
                theme = app.theme
                width, height = size or (theme.px(MINIMUM_SIZE[0]), theme.px(MINIMUM_SIZE[1]))
                root.wm_maxsize(10**4, 10**4)
                root.geometry(f"{width}x{height}+0+0")
                app.show_page("dashboard")  # drawn first with nothing waiting: four cards in a row
                for _ in range(8):
                    root.update()
                general = next(space for space in app.spaces() if space.space_id == "general")
                capture = service.capture(control, app.spaces())
                now = datetime.now(timezone.utc)
                for index in range(12):  # two digits waiting
                    capture.submit(general, title="", content=f"The user keeps receipt number {index} in a box.",
                                   rule_id="R3", host="claude-code", now=now)
                for index in range(11):  # two digits expired this week
                    capture.submit(general, title="", content=f"Old candidate {index} about the garden plan.",
                                   rule_id="R3", host="claude-code", now=now - timedelta(days=15))
                capture.expire(now)
                waiting, expired = app.dashboard.show_capture()  # as after a pass, without a resize
                self.assertGreaterEqual((waiting, expired), (10, 10))
                for _ in range(8):
                    root.update()
                problems = [problem for problem in audit(root, "dashboard", vertical=False)
                            if "candidate" in problem or "후보" in problem]
                for line in (app.dashboard.capture_line, app.dashboard.expired_line):
                    if line.winfo_reqwidth() > line.master.winfo_width():
                        problems.append(f"{line.text!r}: needs {line.winfo_reqwidth()} px, the card gives "
                                        f"{line.master.winfo_width()}")
                return problems
            finally:
                app.tasks.wait(10)
                app.close()
                connections.close()
                i18n.set_language("en")

    def test_the_capture_lines_fit(self):
        for language in ("en", "ko"):
            for size in (None, (1200, 800)):
                with self.subTest(language=language, size=size):
                    self.assertEqual(self.check(language, size), [])


if __name__ == "__main__":
    unittest.main()
