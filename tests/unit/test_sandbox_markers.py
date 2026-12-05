# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Owner 2026-12-05: the test sandbox takes out the variables an AI app sets for the programs it starts and that BIO
CE reads, so a run inside such an app (Claude Code sets CLAUDECODE=1) gives the same results as CI."""

from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import sys
import unittest

from bio_ce import host_hooks
from tests import sandbox

REPOSITORY = Path(__file__).resolve().parents[2]


class SandboxMarkerTests(unittest.TestCase):
    def test_the_sandbox_list_is_what_the_product_reads(self):
        product = {"CLAUDECODE"} | {name for name, _tool in host_hooks.FOREIGN_HOOK_MARKERS}
        self.assertEqual(set(sandbox.AI_APP_MARKERS), product)
        source = (REPOSITORY / "src" / "bio_ce" / "host_hooks.py").read_text(encoding="utf-8")
        read = set(re.findall(r'environ\.get\("([A-Z][A-Z_]+)"\)', source))
        self.assertTrue(read <= product | {"LOCALAPPDATA"}, read)  # a new marker read here must be in the list

    def test_none_is_set_in_a_test_process(self):
        for name in sandbox.AI_APP_MARKERS:
            self.assertNotIn(name, os.environ)

    def test_a_program_a_test_starts_does_not_get_them(self):
        code = "import os, sys; sys.stdout.write(','.join(k for k in sys.argv[1:] if k in os.environ))"
        done = subprocess.run([sys.executable, "-c", code, *sandbox.AI_APP_MARKERS], capture_output=True, text=True,
                              timeout=60)
        self.assertEqual(done.stdout, "")


if __name__ == "__main__":
    unittest.main()
