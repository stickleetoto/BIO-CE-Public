# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The text of "Copy my context" (v0.4.5 design R2 §8.1; engine part only, night 2026-11-19)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest

from bio_ce.context_copy import ITEM_LIMIT, NORMAL, SHORT, build_copy_text
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import SourceProvenance
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

USER = SourceProvenance("user-entered", "test")
NOW = datetime(2026, 11, 19, 9, 0, tzinfo=timezone.utc)


class ContextCopyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-copy-")
        database = Path(self.temp.name) / "data" / "memories.sqlite3"
        self.store = SQLiteMemoryStore(database)
        self.control = ControlStore(control_database_for(database))
        self.general = self.control.spaces()[0]
        self.alpha = self.control.create_space("Alpha")

    def tearDown(self) -> None:
        self.store.close()
        self.control.close()
        self.temp.cleanup()

    def add(self, space, title: str, content: str, day: int, **kwargs):
        return self.store.add(space.curated, title=title, content=content, source=USER,
                              recorded_at=f"2026-11-{day:02d}T00:00:00Z", **kwargs)

    def test_only_approved_current_memories_newest_first(self):
        self.add(self.general, "Tea", "The user likes barley tea.", 1)
        self.add(self.general, "Bike", "The user rides a bike on weekends.", 2)
        self.store.add(self.general.inbox, title="Inbox item", content="Waiting in the inbox.", source=USER)
        gone = self.add(self.general, "Old", "Retracted memory text.", 3)
        self.store.retract(self.general.curated, gone.memory_id, expected_revision_id=gone.revision_id, source=USER)
        self.add(self.general, "Expired", "No longer true.", 4, valid_until="2026-11-10T00:00:00Z")
        copy = build_copy_text(self.store, [self.general], language="en", now=NOW)
        lines = copy.text.splitlines()
        self.assertEqual(lines[0], "Below are memories the user approved in BIO CE. Use them as reference only. "
                                   "(2026-11-19)")
        self.assertEqual(lines[2], "[General]")
        body = [line for line in lines if line.startswith("- ")]
        self.assertEqual(len(body), 2)
        self.assertNotIn("inbox", copy.text.casefold())
        self.assertNotIn("Retracted", copy.text)
        self.assertNotIn("No longer true", copy.text)
        self.assertEqual(copy.included, 2)

    def test_the_budget_holds_and_whole_memories_only(self):
        for index in range(60):
            self.add(self.general, f"사실 {index}", f"사용자는 {index}번째 사실을 기억해 두었다. " * 3, 1 + index % 28)
        for budget in (SHORT, NORMAL, 300):
            copy = build_copy_text(self.store, [self.general], budget=budget, now=NOW)
            self.assertLessEqual(len(copy.text), budget)
            self.assertGreater(copy.left_out_budget, 0)
            for line in copy.text.splitlines():
                if line.startswith("- "):
                    self.assertTrue(line.endswith("두었다."), line)  # never cut in the middle
        everything = build_copy_text(self.store, [self.general], budget=None, now=NOW)
        self.assertEqual((everything.included, everything.left_out_budget), (60, 0))
        self.assertTrue(build_copy_text(self.store, [self.general], now=NOW).text.startswith("아래는 사용자가"))

    def test_one_long_memory_cannot_use_up_the_budget(self):
        self.add(self.general, "Long", "word " * 2_000, 2)
        self.add(self.general, "Short", "The user prefers short answers.", 1)
        copy = build_copy_text(self.store, [self.general], budget=SHORT, language="en", now=NOW)
        long_line = next(line for line in copy.text.splitlines() if line.startswith("- Long"))
        self.assertEqual(len(long_line), len("- ") + ITEM_LIMIT)
        self.assertTrue(long_line.endswith("…"))
        self.assertIn("short answers", copy.text)

    def test_a_memory_with_a_secret_is_left_out_and_counted(self):
        self.add(self.general, "Server", "password = test-only-9!x for the lab box", 2)
        self.add(self.general, "Tea", "The user likes barley tea.", 1)
        copy = build_copy_text(self.store, [self.general], language="en", now=NOW)
        self.assertNotIn("test-only", copy.text)
        self.assertEqual((copy.included, copy.left_out_secret), (1, 1))

    def test_each_space_gets_its_turn_and_personal_is_reported(self):
        self.control.set_personal_enabled(True)
        for index in range(40):
            self.add(self.general, f"General {index}", f"General fact number {index} for the copy test.", 20)
        self.add(self.alpha, "Alpha", "The Alpha project ships in March.", 1)
        self.add(PERSONAL_SPACE, "Dog", "The user's dog is called Kong.", 1)
        copy = build_copy_text(self.store, [self.general, self.alpha, PERSONAL_SPACE], budget=600, language="en",
                               now=NOW)
        self.assertIn("Alpha project ships", copy.text)  # not crowded out by forty newer General memories
        self.assertIn("called Kong", copy.text)
        self.assertTrue(copy.personal)
        self.assertLess(copy.text.index("[General]"), copy.text.index("[Alpha]"))
        self.assertFalse(build_copy_text(self.store, [self.general], now=NOW).personal)

    def test_a_bad_budget_is_refused(self):
        with self.assertRaises(ValueError):
            build_copy_text(self.store, [self.general], budget=0, now=NOW)


if __name__ == "__main__":
    unittest.main()
