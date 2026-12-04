# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""D-158 (owner 2026-12-04): after a navigation the screens block, pywebview empties ``window.pywebview.api`` for a
moment and fills it again. A call in that moment failed with "pywebview.api.<name> is not a function" (the window test
failed 3 of 3 after a reboot on 2026-12-04: Object.keys(pywebview.api) went from 55 to 0 right before its call).

BIO.call now waits, up to five seconds, for the function to be there; if it never comes, the call fails as before
(an error the page shows). Checked in Node with a stand-in pywebview whose API arrives late, and in the real window
(test_webview_window, which now calls through BIO.call as the screens do).
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from bio_ce.webview import rules

DOM = rules.SCREEN_FOLDER / "js" / "dom.js"

HARNESS = """
globalThis.window = globalThis;
globalThis.document = {addEventListener() {}, getElementById() { return null; }};
%s
BIO.toast = () => {};
const results = {};
(async () => {
  // The API arrives 0.6 s after the call (as after a blocked navigation).
  window.pywebview = {api: {}};
  setTimeout(() => { window.pywebview.api.forget = async (a, b) => ({ok: false, refused: true, args: [a, b]}); }, 600);
  results.late = await BIO.call("forget", "general", "mem_x");
  // A function that never comes: the call ends with an error after the wait.
  const started = Date.now();
  results.never = await BIO.call("no_such_function");
  results.never_ms = Date.now() - started;
  // Already there: no waiting.
  window.pywebview.api.texts = async () => ({ok: true});
  const t0 = Date.now();
  results.ready = await BIO.call("texts");
  results.ready_ms = Date.now() - t0;
  console.log(JSON.stringify(results));
})();
"""


@unittest.skipUnless(shutil.which("node"), "Node.js is not here (the page's BIO.call is checked in Node)")
class ApiWaitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "d158.js"
            script.write_text(HARNESS % DOM.read_text(encoding="utf-8"), encoding="utf-8")
            done = subprocess.run(["node", str(script)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        cls.done = done
        cls.results = json.loads(done.stdout.strip().splitlines()[-1]) if done.returncode == 0 and done.stdout.strip() else {}

    def test_a_call_while_the_api_is_being_filled_again_waits_for_it(self):
        self.assertEqual(self.done.returncode, 0, self.done.stderr)
        self.assertEqual(self.results["late"], {"ok": False, "refused": True, "args": ["general", "mem_x"]})

    def test_a_function_that_never_comes_still_fails_after_the_wait(self):
        never = self.results["never"]
        self.assertFalse(never["ok"])
        self.assertIn("not a function", never["error"])
        self.assertGreaterEqual(self.results["never_ms"], 4500, "it waited about five seconds first")
        self.assertLess(self.results["never_ms"], 8000)

    def test_a_ready_function_is_called_at_once(self):
        self.assertEqual(self.results["ready"], {"ok": True})
        self.assertLess(self.results["ready_ms"], 200)


if __name__ == "__main__":
    unittest.main()
