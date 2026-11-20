# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""A candidate is visible to no AI tool before it is approved (design R2 §12 "C4 시험"; docs/conversation-capture.md):
it is not in a search (memories or the inbox), not in the session-start or prompt hooks' context; after approval
it is (positive control)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest

from bio_ce.capture.judge import NEW, USER, Judgement
from bio_ce.capture.service import CaptureService
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.host_hooks import SESSION_START, USER_PROMPT, HookRequest, build_context
from bio_ce.inbox import inbox_scope
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

WORD = "zephyrfold"  # a made-up word only the candidate has
TEXT = f"The user keeps the {WORD} garden notes in Markdown."


class NotVisibleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-capture-hidden-")
        self.database = Path(self.temp.name) / "data" / "memories.sqlite3"
        self.store = SQLiteMemoryStore(self.database)
        self.control = ControlStore(control_database_for(self.database))
        self.grant, self.token = self.control.create_grant("claude")
        self.control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)
        self.space = self.control.spaces()[0]
        self.service = CaptureService(self.store, self.control, self.control.spaces())
        self.candidate = self.service.submit(self.space, title="", content=TEXT, rule_id="R3", host="claude-code",
                                             quote=TEXT, now=datetime.now(timezone.utc))

    def tearDown(self) -> None:
        self.store.close()
        self.control.close()
        self.temp.cleanup()

    def seen(self) -> list[str]:
        found = []
        for scope in (self.space.curated, inbox_scope(self.space.curated)):
            found += [hit.title + hit.preview for hit in self.store.search(scope, WORD, limit=10)]
        for event, payload in ((SESSION_START, {"session_id": "s", "cwd": "C:/work", "source": "startup"}),
                               (USER_PROMPT, {"session_id": "s", "cwd": "C:/work", "prompt": f"what about {WORD}?"})):
            request = HookRequest(event, "claude", self.database, self.grant.connection_id, self.token)
            found.append(build_context(request, payload))
        return [text for text in found if WORD in text]

    def test_before_approval_no_search_or_hook_sees_it_and_after_it_does(self):
        self.assertEqual(self.candidate.status, "pending")
        self.assertEqual(self.seen(), [])
        self.service.approve(self.candidate.candidate_id, Judgement(NEW, USER, title="Notes", content=TEXT))
        self.assertTrue(self.seen(), "positive control: the approved memory is found")


if __name__ == "__main__":
    unittest.main()
