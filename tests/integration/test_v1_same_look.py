# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v0.5 stage V1 (owner 2026-11-24; BIO_CE_V05_MODEL.md §7): every connection looks the same.

The Connections cards no longer rate a host ("Available", "Limited", "Not verified", "automatic recall isn't
supported"). The real differences are stated as facts only in the diagnostics: whether recall runs at the start of a
conversation, how the skill is installed, Codex's /hooks approval. How to set a host up stays.

v0.5 V7: the Tk cards are gone (this was test_v1_same_look_ui); the webview screens' words are checked instead.
"""

from __future__ import annotations

import re
import unittest

from bio_ce import connections
from bio_ce.connections import DESKTOP
from bio_ce.ui.i18n import en, ko
from bio_ce.webview import texts as screen_texts

RATING = re.compile(r"\b(?:limited|not verified|unverified|available)\b|isn't supported|제한|검증 안 됨|지원하지 않",
                    re.IGNORECASE)
HOSTS = ("claude", "codex", DESKTOP)


class SameLookTests(unittest.TestCase):
    def test_no_connection_word_of_the_screens_rates_a_host(self):
        for language in ("ko", "en"):
            words = screen_texts.texts(language)
            with self.subTest(language=language):
                rated = {key: value for key, value in words.items()
                         if key.startswith("conn.") and RATING.search(value)}
                self.assertEqual(rated, {})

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
