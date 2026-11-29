# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The five webview rules (BIO_CE_V05_MODEL.md §8), pinned before the screens exist.

Each test checks what exists now: the constants in bio_ce.webview.rules and the desktop service they name. The parts
that need the wired screens (the page files, the js_api bridge, the window) are skipped with the same reason until
the owner approves the V6 mocks (owner 2026-11-29); the screens' commit turns them on.
"""

from __future__ import annotations

import inspect
import unittest

from bio_ce.desktop import DesktopMemoryService
from bio_ce.webview import rules

WAITING = "the V6 screens are wired only after the owner approves the mocks (owner 2026-11-29)"


def screen_files(*suffixes: str):
    if not rules.SCREEN_FOLDER.is_dir():
        return []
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
        if not files:
            self.skipTest(WAITING)
        for path in files:
            with self.subTest(path=path.name):
                self.assertEqual(rules.forbidden_sinks(path.read_text(encoding="utf-8")), [])

    @unittest.skip(WAITING)
    def test_a_memory_with_markup_shows_as_text_in_the_window(self):
        """A memory whose text is "<b>x</b><img src=x onerror=…>" reads back from the page as that exact text."""


class Rule2NothingOutsideTests(unittest.TestCase):
    def test_the_policy_allows_only_the_apps_own_files(self):
        self.assertEqual(rules.CONTENT_SECURITY_POLICY, "default-src 'self'")

    def test_every_page_carries_the_policy(self):
        pages = screen_files(".html")
        if not pages:
            self.skipTest(WAITING)
        for page in pages:
            with self.subTest(page=page.name):
                self.assertIn(f'content="{rules.CONTENT_SECURITY_POLICY}"', page.read_text(encoding="utf-8"))

    @unittest.skip(WAITING)
    def test_links_new_windows_and_location_changes_are_blocked(self):
        """A link, window.open and a location change in the window leave the page where it is."""


class Rule3AllowListTests(unittest.TestCase):
    def test_the_allow_list_has_no_repeats_and_reads_are_not_writes(self):
        self.assertEqual(len(rules.JS_API), len(set(rules.JS_API)))
        self.assertFalse(set(rules.READ_METHODS) & set(rules.WRITE_METHODS))

    def test_each_write_goes_to_a_desktop_service_method_that_exists(self):
        public = {name for name, _ in inspect.getmembers(DesktopMemoryService, inspect.isfunction)
                  if not name.startswith("_")}
        for write, target in rules.SERVICE_CALLS.items():
            with self.subTest(write=write):
                self.assertIn(target, public)

    def test_permanent_delete_is_a_write_on_the_list(self):
        self.assertLessEqual(rules.PERMANENT_DELETE, set(rules.WRITE_METHODS))

    @unittest.skip(WAITING)
    def test_the_bridge_exposes_exactly_the_allow_list(self):
        """The methods pywebview's js_api exposes are JS_API, no more, no fewer."""


class Rule4OutsideConfirmationTests(unittest.TestCase):
    @unittest.skip(WAITING)
    def test_forget_without_the_os_confirmation_is_refused(self):
        """Calling the bridge's forget with the native confirmation answered No (or not shown) changes nothing."""


class Rule5NoServerTests(unittest.TestCase):
    def test_the_window_starts_without_a_local_server(self):
        self.assertIs(rules.START_OPTIONS["http_server"], False)
        self.assertIs(rules.START_OPTIONS["private_mode"], True)

    @unittest.skip(WAITING)
    def test_the_page_is_a_file_url_and_no_port_listens(self):
        """The window's URL is file:///…/screens/…; the app process listens on no TCP port while it is open."""


if __name__ == "__main__":
    unittest.main()
