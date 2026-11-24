# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v0.5 stage V1 (owner 2026-11-24; BIO_CE_V05_MODEL.md §7): every connection looks the same.

The Connections cards, their dialogs and the dashboard no longer rate a host ("Available", "Limited", "Not
verified", "automatic recall isn't supported"). The real differences are stated as facts only in the diagnostics
(Advanced → Diagnose): whether recall runs at the start of a conversation, how the skill is installed, Codex's
/hooks approval. How to set a host up (Codex's code-mode option, the Claude app's restart and skill ZIP) stays.
Synthetic data only.
"""

from __future__ import annotations

import re
import tempfile
import tkinter as tk
import unittest

from bio_ce import connections
from bio_ce.connections import DESKTOP, HostStatus
from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.ui.i18n import en, ko
from bio_ce.ui.pages.dashboard import host_pill
from tests.integration.test_connections_summary import StatusConnections
from tests.integration.test_desktop_ui_redesign import new_root

RATING = re.compile(r"\b(?:limited|not verified|unverified|available)\b|isn't supported|제한|검증 안 됨|지원하지 않",
                    re.IGNORECASE)
HOSTS = ("claude", "codex", DESKTOP)


def texts(widget: tk.Misc) -> list[str]:
    found = []
    try:
        value = widget.cget("text")
        if value:
            found.append(str(value))
    except tk.TclError:
        pass
    for child in widget.winfo_children():
        found.extend(texts(child))
    return found


class SameLookTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-v1-same-look-")
        self.addCleanup(self.temp.cleanup)
        self.paths = AppDataPaths.under(self.temp.name)
        self.service = DesktopMemoryService(self.paths.user_database)
        self.connections = StatusConnections(self.paths.user_database)
        self.root = new_root()
        self.root.geometry("1200x900+0+0")
        self.app = BIOCEDesktop(self.root, self.service, self.paths, self.connections)
        self.page = self.app.pages["connections"]
        cid = self.connections.grant.connection_id
        for host in HOSTS:
            self.connections.statuses[host] = HostStatus(host, True, True, mode="auto_memory", connection_id=cid,
                                                         hooks_installed=host != DESKTOP, skill="current")

    def tearDown(self) -> None:
        self.app.tasks.wait(10)
        self.app.editor.load(None)
        self.app.close()
        self.connections.close()

    def test_no_card_rates_its_host(self):
        self.app.show_page("connections")
        self.page.refresh()
        for host in HOSTS:
            card = self.page.cards[host]
            card.details.set_open(True)
        for _ in range(4):
            self.root.update()
        for host in HOSTS:
            with self.subTest(host=host):
                card = self.page.cards[host]
                rated = [text for text in texts(card) if RATING.search(text)]
                self.assertEqual(rated, [])
                self.assertFalse(hasattr(card, "support_pill"))

    def test_the_dashboard_says_auto_memory_the_same_way_for_every_host(self):
        pills = {host: host_pill(self.connections.statuses[host]) for host in HOSTS}
        self.assertEqual(len(set(pills.values())), 1, pills)
        self.assertEqual(pills["codex"][1], "success")

    def test_the_rating_strings_are_gone(self):
        for key in ("connections.auto_support", "svc.support.available", "svc.support.limited",
                    "svc.support.unverified", "svc.support.claude", "svc.support.claude_desktop",
                    "svc.support.codex", "svc.support.codex_shown", "svc.support.codex_user_set",
                    "connections.auto.point_support", "connections.attention.limited",
                    "connections.attention.unverified", "dashboard.host.auto_limited", "connections.line.no_recall",
                    "connections.setup.point_desktop_parts"):
            with self.subTest(key=key):
                self.assertNotIn(key, en.STRINGS)
                self.assertNotIn(key, ko.STRINGS)


class HostFactTests(unittest.TestCase):
    def test_diagnostics_state_facts_without_rating(self):
        for host in HOSTS:
            with self.subTest(host=host):
                fact = connections.host_facts(host)
                self.assertTrue(fact)
                self.assertIsNone(RATING.search(fact), fact)
        self.assertIn("no session hooks", connections.host_facts(DESKTOP))
        self.assertIn("/hooks", connections.host_facts("codex"))
        self.assertIn("at the start of a conversation", connections.host_facts("claude"))
        self.assertFalse(hasattr(connections, "AUTO_MEMORY_SUPPORT"))


if __name__ == "__main__":
    unittest.main()
