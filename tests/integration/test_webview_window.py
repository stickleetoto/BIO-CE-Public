# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The webview rules in a real WebView2 window (BIO_CE_V05_MODEL.md §8), on synthetic data (marked ui).

One window is opened for the class: the app's own screen file, the app's bridge, the app's navigation guard. Then:

1. a memory whose text is markup is shown as that exact text, and no element is made from it;
2. a link, window.open and a location change leave the page where it is (the guard cancels them);
4. Forget completely asked from the page, with Windows' confirmation answered "No", erases nothing;
5. the page is a file URL (no local server) and the process listens on no TCP port.
"""

from __future__ import annotations

from contextlib import closing
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest

from bio_ce.authorship import user_author, with_author
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import SourceProvenance
from bio_ce.desktop import AppDataPaths, DesktopMemoryService
from bio_ce.webview import app as webapp
from bio_ce.webview.bridge import Bridge, Context
from bio_ce.webview.runtime import webview2_version

MARKUP = "<b>bold</b><img src=x onerror=\"document.title='hacked'\">"


class _No:
    def __init__(self) -> None:
        self.asked = 0

    def confirm_native(self, title, message):
        self.asked += 1
        return False


def listening_ports(pid: int) -> list[str]:
    done = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, timeout=60)
    return [line for line in done.stdout.splitlines() if "LISTENING" in line and line.split()[-1] == str(pid)]


@unittest.skipUnless(os.name == "nt" and webview2_version(), "needs Windows with the WebView2 runtime")
class WebviewWindowTests(unittest.TestCase):
    results: dict = {}

    @classmethod
    def setUpClass(cls) -> None:
        import webview

        temp = tempfile.TemporaryDirectory(prefix="bio-ce-webview-window-")
        cls.addClassCleanup(temp.cleanup)
        paths = AppDataPaths.under(Path(temp.name) / "BIO-CE")
        service = DesktopMemoryService(paths.user_database)
        control = ControlStore(control_database_for(paths.user_database))
        control.set_ui_language("en")
        source = with_author(SourceProvenance("user-entered", "t"), user_author())
        general = next(s for s in control.spaces() if s.is_general)
        made = service._store.add(general.curated, title=MARKUP, content=MARKUP, source=source)
        cls.database, cls.memory_id = paths.user_database, made.memory_id
        dialogs = _No()
        bridge = Bridge(Context(paths=paths, dialogs=dialogs, service=service, control=control))
        webview.settings["ALLOW_FILE_URLS"] = False
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = False
        window = webview.create_window("BIO CE window test", url=webapp.screen_url(), js_api=bridge,
                                       width=1000, height=700, background_color="#0f1013")
        results = cls.results

        def run() -> None:
            try:
                webapp.guard_navigation(window)
                time.sleep(3)
                results["url"] = window.evaluate_js("window.location.href")
                results["titles"] = window.evaluate_js("Array.from(document.querySelectorAll('.row-title')).map(n => n.textContent)")
                results["elements"] = window.evaluate_js("document.querySelectorAll('#list img, #list b').length")
                window.evaluate_js("document.querySelector('.row').click()")
                time.sleep(1)
                results["drawer"] = window.evaluate_js("document.querySelector('.drawer-body').textContent")
                results["title_after"] = window.evaluate_js("document.title")
                window.evaluate_js("window.open('https://example.com/')")
                window.evaluate_js("var a = document.createElement('a'); a.href = 'https://example.com/'; document.body.appendChild(a); a.click()")
                window.evaluate_js("window.location.href = 'https://example.com/'")
                time.sleep(2)
                results["url_after"] = window.evaluate_js("window.location.href")
                # evaluate_js does not wait for a promise: the answer is kept in the page and read after. Through
                # BIO.call, as the screens call (D-158: it waits while pywebview fills its API again after the
                # navigations above; a direct pywebview.api call there failed 3 of 3 on 2026-12-04).
                window.evaluate_js(
                    f"BIO.call('forget', BIO.memories.spaces.find(s => s.general).id, '{cls.memory_id}')"
                    ".then(r => { window.__forget = r; })")
                for _ in range(100):  # the answer, within 10 s (BIO.call waits at most 5 s for the API)
                    time.sleep(0.1)
                    if window.evaluate_js("window.__forget !== undefined"):
                        break
                results["forget"] = window.evaluate_js("window.__forget")
                results["asked"] = dialogs.asked
                results["ports"] = listening_ports(os.getpid())
            except Exception as exc:  # noqa: BLE001 - reported by the tests
                results["error"] = repr(exc)
            finally:
                window.destroy()

        started = threading.Event()

        def loaded() -> None:
            if not started.is_set():
                started.set()
                threading.Thread(target=run, daemon=True).start()

        window.events.loaded += loaded
        threading.Timer(90, window.destroy).start()
        webview.start(gui="edgechromium", **{k: v for k, v in webapp.rules.START_OPTIONS.items() if k != "gui"})
        service.close()
        control.close()

    def test_no_error_while_driving_the_window(self):
        self.assertNotIn("error", self.results, self.results.get("error"))

    def test_rule1_markup_is_shown_as_text(self):
        self.assertIn(MARKUP, self.results.get("titles", []))
        self.assertEqual(self.results.get("elements"), 0, "no element made from a memory")
        self.assertEqual(self.results.get("drawer"), MARKUP)
        self.assertNotEqual(self.results.get("title_after"), "hacked", "no handler from a memory ran")

    def test_rule2_links_windows_and_location_changes_stay_on_the_page(self):
        self.assertEqual(self.results.get("url_after"), webapp.screen_url())

    def test_rule4_forget_from_the_page_needs_windows_confirmation(self):
        forget = self.results.get("forget") or {}
        self.assertTrue(forget.get("refused"), forget)
        self.assertEqual(self.results.get("asked"), 1)
        with closing(sqlite3.connect(self.database)) as raw:
            left = raw.execute("SELECT COUNT(*) FROM revisions WHERE memory_id = ?", (self.memory_id,)).fetchone()[0]
        self.assertEqual(left, 1, "nothing was erased")

    def test_rule5_a_file_page_and_no_listening_port(self):
        self.assertEqual(self.results.get("url"), webapp.screen_url())
        self.assertEqual(self.results.get("ports"), [], "the app listens on no TCP port")


if __name__ == "__main__":
    unittest.main()
