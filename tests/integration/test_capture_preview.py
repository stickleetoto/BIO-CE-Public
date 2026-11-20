# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The comparison preview of design R2 §5.7 (stage C3, 2026-11-21) on the C0 synthetic conversation files.

- A has what the rules find in what the person typed; A9 the short reply's chosen item; C what Claude Code saved
  to the inbox while the conversation ran (not another host's, not one saved days later);
- a conversation is shown by a number and its dates, never its session ID;
- the marks become counts per list and per rule, and that is all that is written: no sentence, ID, or path;
- in the window, a mark can be taken back, and Save writes the counts."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest

from bio_ce.capture.preview import A, A9, C, build, tally, write_tally
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import SourceProvenance
from bio_ce.inbox import inbox_scope
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from bio_ce.ui.capture_preview import CapturePreview
from bio_ce.ui.theme import Theme
from tests.capture_fixtures import CLAUDE_SESSION, MARK, make
from tests.tk_support import new_tk_root

SINCE = datetime(2026, 12, 1, tzinfo=timezone.utc)


class CapturePreviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-preview-")
        root = Path(self.temp.name)
        self.fixture = make(root)
        self.database = root / "data" / "memories.sqlite3"
        store = SQLiteMemoryStore(self.database)
        self.control = ControlStore(control_database_for(self.database))
        general = self.control.spaces()[0]
        inbox = inbox_scope(general.curated)
        for host, when, title in (("claude", "2026-12-02T09:30:00Z", "Deploy day"),
                                  ("claude", "2026-12-06T09:00:00Z", "Days later"),
                                  ("codex", "2026-12-02T09:10:00Z", "Codex saved")):
            store.add(inbox, title=title, content=f"{title} saved by the spike.",
                      source=SourceProvenance("ai-host-auto-memory", f"{host}:x", {"host": host, "stage": "inbox"}),
                      recorded_at=when)
        store.close()

    def tearDown(self) -> None:
        self.control.close()
        self.temp.cleanup()

    def conversations(self):
        return build(self.fixture.claude_dir, self.database, self.control.spaces(), since=SINCE, profile=None)

    def test_the_three_lists(self):
        (conversation,) = self.conversations()
        lists = {name: [item for item in conversation.items if item.list_name == name] for name in (A, A9, C)}
        self.assertIn(("R3", "다크 모드는 별로야"), {(item.rule_id, item.text) for item in lists[A]})
        self.assertEqual([(item.rule_id, item.text) for item in lists[A9]], [("R9a", "Ship on Monday after review.")])
        self.assertEqual([item.text for item in lists[C]], ["Deploy day saved by the spike."])
        self.assertFalse([item for item in conversation.items if MARK in item.text])
        self.assertEqual(conversation.label, "1")
        self.assertNotIn(CLAUDE_SESSION, repr(conversation))

    def test_only_counts_are_written(self):
        conversations = self.conversations()
        marks = {("1", A, 0): "useful", ("1", A9, 0): "useful", ("1", C, 0): "noise", ("9", A, 0): "useful"}
        counts = tally(marks, conversations)
        self.assertEqual(counts["lists"][A], {"useful": 1})
        self.assertEqual(counts["lists"][C], {"noise": 1})
        self.assertEqual(counts["rules"]["R9a"], {"useful": 1})
        saved = write_tally(Path(self.temp.name) / "out" / "eval.json", counts)
        text = saved.read_text(encoding="utf-8")
        for item in conversations[0].items:
            self.assertNotIn(item.text, text)
        for leaked in (CLAUDE_SESSION, MARK, "garden", str(self.temp.name)):
            self.assertNotIn(leaked, text)

    def test_the_window_marks_takes_back_and_saves_counts(self):
        root = new_tk_root()
        try:
            target = Path(self.temp.name) / "runtime" / "capture-eval.json"
            view = CapturePreview(root, Theme(root), self.conversations(), save_to=target)
            view.pack(fill="both", expand=True)
            root.update()
            view.buttons[("1", A9, 0, "useful")].command()
            view.buttons[("1", C, 0, "noise")].command()
            view.buttons[("1", C, 0, "noise")].command()  # taken back
            self.assertEqual(view.marks, {("1", A9, 0): "useful"})
            saved = json.loads(view.save().read_text(encoding="utf-8"))
            self.assertEqual(saved["lists"][A9], {"useful": 1})
            self.assertEqual(saved["lists"][C], {})
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
