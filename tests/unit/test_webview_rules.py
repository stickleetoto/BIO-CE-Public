# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The five webview rules (BIO_CE_V05_MODEL.md §8), on the screen files, the bridge and the window settings.

The checks that need a real WebView2 window (markup shown as text, navigation blocked, no port) are in
tests/integration/test_webview_window.py (marked ui).
"""

from __future__ import annotations

import inspect
import re
import unittest
from pathlib import Path

from bio_ce.connections import MCPConnectionManager
from bio_ce.control_store import ControlStore
from bio_ce.desktop import DesktopMemoryService
from bio_ce.webview import app, bridge, rules


def screen_files(*suffixes: str):
    return sorted(p for p in rules.SCREEN_FOLDER.rglob("*") if p.suffix.lower() in suffixes)


class Rule1TextOnlyTests(unittest.TestCase):
    def test_the_scanner_finds_every_html_sink(self):
        sample = ("a.innerHTML = t; b.outerHTML = t; c.insertAdjacentHTML('beforeend', t); document.write(t); "
                  "document.writeln(t); d.textContent = t;")
        self.assertEqual(rules.forbidden_sinks(sample),
                         ["innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "document.writeln"])
        self.assertEqual(rules.forbidden_sinks("node.textContent = memory.content"), [])

    def test_no_screen_file_uses_an_html_sink(self):
        files = screen_files(".js", ".html")
        self.assertTrue(any(p.suffix == ".js" for p in files), "the screens have scripts")
        for path in files:
            with self.subTest(path=path.name):
                self.assertEqual(rules.forbidden_sinks(path.read_text(encoding="utf-8")), [])

    def test_no_screen_script_evaluates_text(self):
        for path in screen_files(".js"):
            text = path.read_text(encoding="utf-8")
            with self.subTest(path=path.name):
                self.assertIsNone(re.search(r"\beval\s*\(|new Function\s*\(|setTimeout\s*\(\s*[\"'`]", text))


class Rule2NothingOutsideTests(unittest.TestCase):
    def test_the_policy_allows_only_the_apps_own_files(self):
        self.assertEqual(rules.CONTENT_SECURITY_POLICY, "default-src 'self'")

    def test_every_page_carries_the_policy_and_loads_only_local_files(self):
        pages = screen_files(".html")
        self.assertTrue(pages)
        for page in pages:
            text = page.read_text(encoding="utf-8")
            with self.subTest(page=page.name):
                self.assertIn(f'content="{rules.CONTENT_SECURITY_POLICY}"', text)
                self.assertNotIn("<script>", text, "no inline script")
                self.assertNotIn("style=", text, "no inline style")
                for target in re.findall(r'(?:src|href)="([^"]+)"', text):
                    self.assertFalse(re.match(r"^[a-z]+:", target), target)
                    self.assertTrue((page.parent / target).is_file(), target)

    def test_only_the_screen_file_may_be_navigated_to(self):
        own = app.screen_url()
        self.assertTrue(own.startswith("file:///"))
        self.assertTrue(app.allowed_navigation(own))
        self.assertTrue(app.allowed_navigation(own + "#settings"))
        for other in ("https://example.com/", "file:///C:/Windows/win.ini", own.replace("index.html", "other.html"),
                      "data:text/html,hi", "javascript:alert(1)"):
            with self.subTest(uri=other):
                self.assertFalse(app.allowed_navigation(other))


class Rule3AllowListTests(unittest.TestCase):
    def test_the_bridge_exposes_exactly_the_allow_list(self):
        public = {name for name, member in inspect.getmembers(bridge.Bridge)
                  if not name.startswith("_") and callable(member)}
        self.assertEqual(public, set(rules.JS_API))
        self.assertEqual(len(rules.JS_API), len(set(rules.JS_API)))
        self.assertFalse(set(rules.READ_METHODS) & set(rules.WRITE_METHODS))

    def test_each_write_goes_to_a_service_method_that_exists(self):
        owners = {"service": DesktopMemoryService, "control": ControlStore, "connections": MCPConnectionManager,
                  "dialogs": app.NativeDialogs}
        for write, (owner, method) in rules.SERVICE_CALLS.items():
            with self.subTest(write=write):
                if owner == "app":
                    continue
                self.assertTrue(callable(getattr(owners[owner], method, None)), f"{owner}.{method}")

    def test_the_bridge_never_reaches_below_the_service(self):
        text = Path(bridge.__file__).read_text(encoding="utf-8")
        for below in ("SQLiteMemoryStore", "._store", "sqlite3.connect", "from bio_ce.storage"):
            with self.subTest(below=below):
                self.assertNotIn(below, text)

    def test_the_person_writes_no_memory_text(self):
        # Owner 2026-11-30: no add and no edit for the person.
        for name in ("add", "revise", "add_memory", "edit", "retract"):
            self.assertNotIn(name, rules.JS_API)

    def test_permanent_delete_is_a_write_on_the_list(self):
        self.assertLessEqual(rules.PERMANENT_DELETE, set(rules.WRITE_METHODS))


class Rule5NoServerTests(unittest.TestCase):
    def test_the_window_starts_without_a_local_server(self):
        self.assertIs(rules.START_OPTIONS["http_server"], False)
        self.assertIs(rules.START_OPTIONS["private_mode"], True)
        self.assertTrue(app.screen_url().startswith("file:///"), "a file, not http://127.0.0.1")


if __name__ == "__main__":
    unittest.main()
