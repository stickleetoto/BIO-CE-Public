# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The hook consent says so when the R2 §5.6 spike adds a Stop hook (BIO_CE_STOP_EXTRACT=1, Claude Code only).

Without the switch the confirmation is exactly as in v0.4.4 ("two hooks ... never save anything themselves"); with
it, Claude Code's confirmation also says that a third hook asks Claude to save into the inbox.
"""

from __future__ import annotations

import tempfile
import unittest
from unittest.mock import patch

from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.host_hooks import STOP_EXTRACT_ENV
from tests.integration.test_auto_memory_ui import FakeManagedConnections
from tests.tk_support import new_tk_root

SPIKE = "Experiment (BIO_CE_STOP_EXTRACT is on)"


class StopSpikeConsentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-spike-consent-")
        self.paths = AppDataPaths.under(self.temp.name)
        self.service = DesktopMemoryService(self.paths.user_database)
        self.connections = FakeManagedConnections(self.paths.user_database)
        self.root = new_tk_root()
        self.app = BIOCEDesktop(self.root, self.service, self.paths, self.connections)
        self.root.after_cancel(self.app._maintenance_after)
        self.app.show_page("connections")
        self.root.update()

    def tearDown(self) -> None:
        self.app.tasks.wait(10)
        self.app.editor.load(None)
        self.app.close()
        self.connections.control.close()
        self.temp.cleanup()

    def points(self, host: str, env: dict) -> str:
        self.connections.env = env
        with patch.object(self.app, "confirm", return_value=False) as asked:
            self.app.connections.toggle_hooks(host)
        return " ".join(asked.call_args.kwargs["points"])

    def test_the_spike_line_only_for_claude_code_with_the_switch_on(self):
        self.assertIn(SPIKE, self.points("claude", {STOP_EXTRACT_ENV: "1"}))
        self.assertNotIn(SPIKE, self.points("claude", {}))
        self.assertNotIn(SPIKE, self.points("claude", {STOP_EXTRACT_ENV: "0"}))
        self.assertNotIn(SPIKE, self.points("codex", {STOP_EXTRACT_ENV: "1"}))  # no Stop hook for Codex
        self.assertIn("never save anything themselves", self.points("claude", {}))  # positive control: v0.4.4 text


if __name__ == "__main__":
    unittest.main()
