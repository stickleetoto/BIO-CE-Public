# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""D-158, the cause (owner 2026-12-04): pywebview's EdgeChrome.on_navigation_completed injects its script again after
every navigation, also one the screens' guard cancelled (rule 2). That replaces window.pywebview: its API is empty for a
moment and a call already on its way never gets its answer (the window test: 3 of 3 failed with "not a function", and
after BIO.call waited, 1 of 3 still had no answer). bio_ce.webview.app keeps the page's pywebview when a navigation was
cancelled and the page is still the screen file; every other navigation goes to pywebview as before.
"""

from __future__ import annotations

import unittest
from unittest import mock

try:
    from webview.platforms import edgechromium
except Exception:  # noqa: BLE001 - not on this platform
    edgechromium = None

from bio_ce.webview import app as webapp


class _Args:
    def __init__(self, ok: bool) -> None:
        self.IsSuccess = ok


class _Sender:
    def __init__(self, source: str) -> None:
        self.Source = source


class _Window:
    ishtml = False
    pywebview_window = object()


@unittest.skipIf(edgechromium is None, "pywebview's WebView2 backend is not here")
class BlockedNavigationTests(unittest.TestCase):
    def completed(self, source: str, ok: bool) -> int:
        with mock.patch.object(edgechromium, "inject_pywebview") as inject:
            edgechromium.EdgeChrome.on_navigation_completed(_Window(), _Sender(source), _Args(ok))
        return inject.call_count

    def test_a_cancelled_navigation_on_the_screen_keeps_the_pages_pywebview(self):
        self.assertEqual(self.completed(webapp.screen_url(), ok=False), 0)

    def test_the_screen_loading_still_gets_pywebview(self):
        self.assertEqual(self.completed(webapp.screen_url(), ok=True), 1)

    def test_any_other_page_is_left_to_pywebview(self):
        self.assertEqual(self.completed("https://example.com/", ok=False), 1)


if __name__ == "__main__":
    unittest.main()
