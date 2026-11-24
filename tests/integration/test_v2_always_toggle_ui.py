# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v0.5 V2 (owner 2026-11-24): Settings → Spaces has one "Always recalled" switch per space, for the person only
(no MCP path changes it). General starts on, a project space off. Synthetic data only."""

from __future__ import annotations

import tempfile
import unittest

from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from tests.integration.test_auto_memory_ui import FakeManagedConnections
from tests.integration.test_desktop_ui_redesign import new_root


class AlwaysToggleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-v2-always-")
        self.paths = AppDataPaths.under(self.temp.name)
        self.service = DesktopMemoryService(self.paths.user_database)
        self.connections = FakeManagedConnections(self.paths.user_database)
        self.root = new_root()
        self.app = BIOCEDesktop(self.root, self.service, self.paths, self.connections)
        self.root.update()
        self.settings = self.app.pages["settings"]

    def tearDown(self) -> None:
        self.app.tasks.wait(10)
        self.app.editor.load(None)
        self.app.close()
        self.connections.close()
        self.temp.cleanup()

    def test_the_person_switches_always_on_and_off(self):
        control = self.connections.control
        alpha = control.create_space("Alpha App")
        self.app.show_page("settings")
        self.settings.render_spaces()
        self.root.update()
        self.assertIn("on", self.settings.recall_buttons["general"].text)
        self.assertIn("off", self.settings.recall_buttons[alpha.space_id].text)
        self.settings.recall_buttons[alpha.space_id].invoke()
        self.root.update()
        self.assertEqual(control.space(alpha.space_id).recall_kind, "always")
        self.assertIn("on", self.settings.recall_buttons[alpha.space_id].text)
        self.settings.recall_buttons[alpha.space_id].invoke()
        self.root.update()
        self.assertEqual(control.space(alpha.space_id).recall_kind, "project")


if __name__ == "__main__":
    unittest.main()
