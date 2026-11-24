# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v0.5 stage V1 (owner 2026-11-24; BIO_CE_V05_MODEL.md §4): each connection card says how many changes BIO CE
refused in the last 7 days, by reason, and when a brake is on; only a person releases it, with one button.

Refusals are read from the activity log (no new table). Positive control: a connection with no refusal and no brake
shows neither line nor button. Synthetic data only.
"""

from __future__ import annotations

from contextlib import closing
import sqlite3
import tempfile
import unittest

from bio_ce.desktop import AppDataPaths, BIOCEDesktop, DesktopMemoryService
from bio_ce.ui.i18n import set_language
from tests.integration.test_connections_summary import StatusConnections, shown
from tests.integration.test_desktop_ui_redesign import new_root


class RefusalCountTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-v1-refusals-")
        self.paths = AppDataPaths.under(self.temp.name)
        self.service = DesktopMemoryService(self.paths.user_database)
        self.connections = StatusConnections(self.paths.user_database)
        self.root = new_root()
        self.root.geometry("1200x900+0+0")
        self.app = BIOCEDesktop(self.root, self.service, self.paths, self.connections)
        self.page = self.app.pages["connections"]
        self.connections.statuses["claude"] = self.connections.healthy_claude(mode="auto_memory")
        self.control = self.connections.control
        self.cid = self.connections.grant.connection_id

    def tearDown(self) -> None:
        self.app.tasks.wait(10)
        self.app.editor.load(None)
        self.app.close()
        self.connections.close()
        self.temp.cleanup()

    def show(self) -> None:
        self.app.show_page("connections")
        self.page.refresh()
        for _ in range(4):
            self.root.update()

    def card(self, host: str):
        return self.page.cards[host]

    def refuse(self, code: str, *, days_ago: int = 0) -> None:
        self.control.record(host="claude", connection_id=self.cid, action="update", outcome="rejected",
                            detail={"code": code})
        if days_ago:
            with closing(sqlite3.connect(self.control.path)) as raw:
                raw.execute("UPDATE audit_log SET recorded_at = strftime('%Y-%m-%dT%H:%M:%fZ', recorded_at, ?) "
                            "WHERE entry_id = (SELECT MAX(entry_id) FROM audit_log)", (f"-{days_ago} days",))
                raw.commit()

    def test_no_refusal_and_no_brake_show_nothing(self):
        self.show()
        card = self.card("claude")
        self.assertFalse(shown(card.refusal_line))
        self.assertFalse(shown(card.release_button))

    def test_the_last_seven_days_are_counted_by_reason(self):
        self.refuse("brake")
        self.refuse("brake")
        self.refuse("marked_wrong")
        self.refuse("policy", days_ago=8)  # older than 7 days: not counted
        self.show()
        card = self.card("claude")
        self.assertTrue(shown(card.refusal_line))
        text = card.refusal_line.cget("text")
        self.assertIn("3", text)
        self.assertIn("brake 2", text.lower())
        self.assertIn("marked wrong 1", text.lower())
        self.assertNotIn("saving rules", text.lower(), "the old refusal is not counted")

    def test_a_brake_is_said_and_a_person_releases_it(self):
        self.control.trip_brake(self.cid, "retract")
        self.show()
        card = self.card("claude")
        self.assertIn("brake", card.attention_label.cget("text").lower())
        self.assertTrue(shown(card.release_button))
        self.assertIn("brake", card.release_button.text.lower())
        card.release_button.invoke()
        for _ in range(4):
            self.root.update()
        self.assertEqual(self.control.brakes(self.cid), {})
        self.assertFalse(shown(card.release_button))
        self.assertNotIn("brake", card.attention_label.cget("text").lower())
        outcomes = [(entry.action, entry.outcome) for entry in self.control.recent_activity()]
        self.assertIn(("brake", "released"), outcomes)

    def test_korean(self):
        self.refuse("brake")
        self.control.trip_brake(self.cid, "edit")
        self.show()
        card = self.card("claude")
        set_language("ko")
        try:
            card.show_refusals()
            card._show_attention()
            self.assertIn("거절", card.refusal_line.cget("text"))
            self.assertIn("브레이크", card.attention_label.cget("text"))
        finally:
            set_language("en")


if __name__ == "__main__":
    unittest.main()
