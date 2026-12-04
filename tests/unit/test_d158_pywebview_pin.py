# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""D-158's fix depends on pywebview's inside (owner 2026-12-04: "if pywebview changes and the fix no longer applies,
a test must fail").

bio_ce.webview.app.keep_page_after_blocked_navigation replaces the method EdgeChrome.on_navigation_completed of
pywebview's WebView2 backend when the module loads. That works only while pywebview (a) is the pinned version, (b) binds
that method by name as the WebView2 NavigationCompleted handler when it builds a window, and (c) injects its script
from it. Each test below fails when one of these stops being true, so a pywebview update can't quietly undo D-158.
"""

from __future__ import annotations

import importlib.metadata
import inspect
from pathlib import Path
import re
import unittest

try:
    from webview.platforms import edgechromium
except Exception:  # noqa: BLE001 - not on this platform
    edgechromium = None

from bio_ce.webview import app as webapp

LOCK = Path(__file__).resolve().parents[2] / "requirements-webview.lock.txt"


@unittest.skipIf(edgechromium is None, "pywebview's WebView2 backend is not here")
class PywebviewPinTests(unittest.TestCase):
    def test_pywebview_is_the_pinned_version(self):
        pinned = re.search(r"^pywebview==([^\s]+)", LOCK.read_text(encoding="utf-8"), re.MULTILINE).group(1)
        self.assertEqual(importlib.metadata.version("pywebview"), pinned,
                         "pywebview changed: check that D-158's fix still applies, then update this pin")

    def test_pywebview_binds_the_handler_the_fix_replaces(self):
        source = inspect.getsource(edgechromium.EdgeChrome.__init__)
        self.assertIn("self.webview.NavigationCompleted += self.on_navigation_completed", source)

    def test_the_replaced_handler_is_the_one_that_injects_the_script(self):
        source = inspect.getsource(edgechromium)
        handler = source[source.index("def on_navigation_completed"):]
        end = handler.find("\n    def ", 1)  # in 6.2.1 it is the module's last method
        handler = handler if end < 0 else handler[:end]
        self.assertIn("inject_pywebview(", handler)

    def test_the_fix_is_in_place_once_the_app_module_is_loaded(self):
        self.assertTrue(getattr(webapp, "keep_page_after_blocked_navigation", None))
        self.assertTrue(getattr(edgechromium.EdgeChrome.on_navigation_completed, "_bio_ce_keeps_page", False))


if __name__ == "__main__":
    unittest.main()
