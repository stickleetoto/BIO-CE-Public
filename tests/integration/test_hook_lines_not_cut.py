# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Owner 2026-12-05 (item 7): a hook never shows a memory cut off by its length cap.

The session-start (3,500 characters) and prompt (1,500) contexts used to be cut at the cap, so the last memory line
could end in the middle. Now a memory line that does not fit whole is left out, together with the ones after it, and
one line says how many did not fit and that bio_memory_list shows them. The caps stay as they are.

Synthetic data in a scratch folder only.
"""

from __future__ import annotations

import io
import json
from pathlib import Path
import re
import tempfile
import unittest

from bio_ce import host_hooks
from bio_ce.authorship import user_author, with_author
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.host_hooks import HookRequest, run_hook
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

GENERAL = MemoryScope("bio-ce-personal", "default")
MEMORY_LINE = re.compile(r"^- .+ \[(mem_[0-9a-f]{32})\] \((?:today|\d+ days? ago)\)$")
MORE_LINE = re.compile(r"^(\d+) more BIO CE memor(?:y|ies) did not fit here: use bio_memory_list")


class HookFitTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(prefix="bio-ce-hook-fit-")
        self.addCleanup(folder.cleanup)
        self.database = Path(folder.name) / "BIO-CE" / "data" / "memories.sqlite3"
        store = SQLiteMemoryStore(self.database)
        source = with_author(SourceProvenance("user-entered", "test"), user_author())
        self.ids = []
        for number in range(12):
            title = f"Garden plan {number} " + "with a long title about seeds and soil " * 6
            content = f"The user plans garden bed {number}. " + "Water the seeds in the evening. " * 10
            self.ids.append(store.add(GENERAL, title=title[:400], content=content, source=source).memory_id)
        store.close()
        with ControlStore(control_database_for(self.database)) as control:
            self.grant, self.token = control.create_grant("claude")
            control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)

    def context(self, event: str, payload: dict) -> str:
        out = io.StringIO()
        request = HookRequest(event, "claude", self.database, self.grant.connection_id, self.token, None, None)
        self.assertEqual(run_hook(request, io.StringIO(json.dumps(dict(payload, permission_mode="default"))), out), 0)
        return json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"]

    def check(self, context: str, cap: int, chosen: int) -> None:
        self.assertLessEqual(len(context), cap)
        lines = context.split("\n")
        memory_lines = [line for line in lines if line.startswith("- Garden plan")]
        self.assertTrue(memory_lines, "at least one memory fits")
        for line in memory_lines:
            self.assertRegex(line, MEMORY_LINE, "every memory line is whole")
        more = [MORE_LINE.match(line) for line in lines if MORE_LINE.match(line)]
        self.assertEqual(len(more), 1, context[-400:])
        self.assertEqual(int(more[0].group(1)), chosen - len(memory_lines))

    def test_the_session_start_leaves_out_what_does_not_fit_and_says_how_many(self):
        context = self.context("session-start", {"session_id": "s1", "cwd": "C:\\work\\elsewhere"})
        self.check(context, host_hooks.SESSION_CONTEXT_LIMIT, chosen=8)  # no folder match: the 8 newest of General

    def test_the_prompt_leaves_out_what_does_not_fit_and_says_how_many(self):
        context = self.context("user-prompt", {"session_id": "s1", "prompt": "garden seeds soil plan"})
        self.check(context, host_hooks.PROMPT_CONTEXT_LIMIT, chosen=3)
        self.assertIn("BIO CE Auto memory is on.", context, "the lines after the memories stay")


if __name__ == "__main__":
    unittest.main()
