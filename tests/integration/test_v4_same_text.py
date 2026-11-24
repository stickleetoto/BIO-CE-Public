# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v0.5 V4a (owner 2026-11-24; BIO_CE_V05_MODEL.md §1.4, M1): "the same memory" means the same text after NFKC,
whitespace and a final full stop or similar only. A text that differs in a digit, in case, or in a symbol inside it
is a different memory: it is stored (and named as similar), an update to it is applied, and an import of it is not
skipped as "already there" (Q4②: no wrong "already there"). Also: an exported file read back stores no space
heading as a memory. Synthetic data only.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from bio_ce.auto_memory import AutoMemoryWriter
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.exporter import ExportOptions, build_export
from bio_ce.importer import EXISTS, ImportPlanner, ImportService, parse_text
from bio_ce.inbox import inbox_scope
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

GENERAL = MemoryScope("bio-ce-personal", "default")
PAIRS = {  # existing, new: different memories
    "digit": ("포트는 8080을 쓴다고 사용자가 말했다.", "포트는 8081을 쓴다고 사용자가 말했다."),
    "digit_en": ("The local dev server for this project listens on port 8080.",
                 "The local dev server for this project listens on port 8081."),
    "case": ("When copying folders the user always passes -R for recursive copies.",
             "When copying folders the user always passes -r for recursive copies."),
    "symbol": ("The user writes the engine of this project in C++ every day.",
               "The user writes the engine of this project in C every day."),
    "version": ("The current release line of the app is version 1.0 for all users.",
                "The current release line of the app is version 10 for all users."),
}
SAME = {  # existing, new: the same memory
    "final stop": ("The user deploys the app on Fridays", "The user deploys the app on Fridays."),
    "spaces": ("The user deploys   the app on Fridays.", " The user deploys the app on Fridays. "),
}


class _Fixture(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-v4-same-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.database = self.root / "data" / "memories.sqlite3"
        SQLiteMemoryStore(self.database).close()
        self.control = ControlStore(control_database_for(self.database))
        self.addCleanup(self.control.close)
        self.grant, _token = self.control.create_grant("codex")
        self.control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)
        self.writer = AutoMemoryWriter(self.database, self.control, scope=GENERAL,
                                       connection_id=self.grant.connection_id)

    def create(self, content: str, title: str = "Fact") -> dict:
        return self.writer.create(title=title, content=content, category="preference", confidence="high",
                                  evidence="user_stated")


class CreateTests(_Fixture):
    def test_a_digit_case_or_symbol_difference_is_stored_and_named_similar(self):
        for label, (old, new) in PAIRS.items():
            with self.subTest(label=label):
                first = self.create(old, title=label)
                self.assertEqual(first["status"], "created", first)
                second = self.create(new, title=label)
                self.assertEqual(second["status"], "created", second)
                self.assertEqual([item["memory_id"] for item in second["similar"]], [first["memory_id"]])
                self.assertIn("only if you are sure", second["next_step"])

    def test_the_same_text_is_already_there(self):
        for label, (old, new) in SAME.items():
            with self.subTest(label=label):
                first = self.create(old, title=label)
                again = self.create(new, title=label)
                # Rule change (V4b, BIO_CE_V05_MODEL.md §10): the status "duplicate" is now "already_exists".
                self.assertEqual((again["status"], again["memory_id"]), ("already_exists", first["memory_id"]))


class UpdateTests(_Fixture):
    def test_a_digit_case_or_symbol_change_is_applied(self):
        for label, (old, new) in PAIRS.items():
            with self.subTest(label=label):
                made = self.create(old, title=f"u-{label}")
                changed = self.writer.update(memory_id=made["memory_id"], expected_revision_id=made["revision_id"],
                                             title=f"u-{label}", content=new, change_type="correction",
                                             confidence="high", evidence="user_stated")
                self.assertEqual(changed["status"], "updated", changed)

    def test_the_same_text_is_unchanged(self):
        made = self.create("The user deploys the app on Fridays", title="Deploy")
        again = self.writer.update(memory_id=made["memory_id"], expected_revision_id=made["revision_id"],
                                   title="Deploy", content="The user deploys the app on Fridays. ",
                                   change_type="refinement", confidence="high", evidence="user_stated")
        self.assertEqual(again["status"], "unchanged")


class ImportTests(_Fixture):
    def preview(self, text: str):
        store = SQLiteMemoryStore(self.database)
        self.addCleanup(store.close)
        return ImportPlanner(store, self.control.spaces()).preview(parse_text(text), source="other",
                                                                    destination="general")

    def test_only_the_same_text_is_skipped(self):
        store = SQLiteMemoryStore(self.database)
        try:
            for label, (old, _new) in PAIRS.items():
                store.add(GENERAL, title=label, content=old, source=SourceProvenance("user-entered", "t"))
        finally:
            store.close()
        lines = "\n".join(f"- {label}: {new}" for label, (_old, new) in PAIRS.items())
        states = {item.content.split(":")[0]: item.state for item in self.preview(lines).items}
        for label in PAIRS:
            with self.subTest(label=label):
                self.assertNotEqual(states[label], EXISTS)
        same = self.preview("- digit: " + PAIRS["digit"][0])
        self.assertEqual([item.state for item in same.items], [EXISTS])


class ExportRoundTripTests(_Fixture):
    def test_space_headings_are_never_stored_as_memories(self):
        alpha = self.control.create_space("Alpha")
        self.control.set_space_description(alpha.space_id, "The Alpha project.")
        store = SQLiteMemoryStore(self.database)
        try:
            user = SourceProvenance("user-entered", "t")
            store.add(GENERAL, title="Units", content="Prefers metric units.", source=user)
            store.add(alpha.curated, title="Build", content="Alpha builds with make.", source=user)
            text = build_export(store, self.control.spaces(), ExportOptions(("general", alpha.space_id)),
                                personal_allowed=False).text
        finally:
            store.close()
        self.assertIn("## Alpha", text)
        parsed = parse_text(text)
        self.assertEqual(sorted(entry.content for entry in parsed.entries),
                         ["Build: Alpha builds with make.", "Units: Prefers metric units."])
        other = self.root / "other" / "memories.sqlite3"
        target = SQLiteMemoryStore(other)
        control = ControlStore(control_database_for(other))
        try:
            preview = ImportPlanner(target, control.spaces()).preview(parsed, source="other", destination="general")
            ImportService(target, control, control.spaces()).commit(preview)
            stored = [revision.content for scope in (GENERAL, inbox_scope(GENERAL))
                      for revision in target.list_current(scope, limit=50)]
        finally:
            target.close()
            control.close()
        self.assertEqual(sorted(stored), ["Build: Alpha builds with make.", "Units: Prefers metric units."])
        self.assertFalse([content for content in stored if "##" in content or "Alpha project" in content])


if __name__ == "__main__":
    unittest.main()
