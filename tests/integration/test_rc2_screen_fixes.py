# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""What the rc1 comparison with the Tk screens found missing on the webview screens (owner 2026-12-03, "fix now"):

- the import history and "Undo import" (the release notes promise an import can be undone; ``importer.undo`` had no
  way in from the screens);
- a restore refused because of a leftover -wal explains it as the start screen does (the Tk app explained and closed);
- the export can include Personal when the person picks it (it could not be exported at all);
- four confirmations the Tk screens asked and the webview skipped: Pause all, Personal on/off, applying "Undo what
  this tool wrote", and the migration's "Clear all"; dialogs stack, so a confirmation inside a dialog keeps it.
"""

from __future__ import annotations

from pathlib import Path
import re
import tempfile
import unittest
from unittest import mock

from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.storage.sidecars import NOT_WRITTEN_HERE, LeftoverSidecarsError
from bio_ce.webview import rules
from tests.integration.test_webview_bridge import USER, FakeDialogs, _Fixture

JS = rules.SCREEN_FOLDER / "js"


class FileDialogs(FakeDialogs):
    def __init__(self, open_path: Path | None = None, save_path: Path | None = None) -> None:
        super().__init__(answer=True)
        self.open_path, self.save_path = open_path, save_path

    def ask_open_file(self, kinds=None):
        return str(self.open_path) if self.open_path else None

    def ask_save_file(self, name):
        return str(self.save_path) if self.save_path else None


class _Files(_Fixture):
    def setUp(self) -> None:
        super().setUp()
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-rc2-files-")
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.dialogs = FileDialogs()
        self.bridge._ctx.dialogs = self.dialogs


class ImportHistoryTests(_Files):
    def imported(self) -> str:
        source = self.folder / "from another AI.txt"
        source.write_text("- The user prefers dark mode.\n- The user lives near the river.\n", encoding="utf-8")
        self.dialogs.open_path = source
        preview = self.bridge.import_preview("other", self.general.space_id)
        self.assertTrue(preview["ok"], preview)
        self.assertTrue(self.bridge.import_commit(preview["token"])["ok"])
        listed = self.bridge.imports()
        self.assertTrue(listed["ok"], listed)
        return listed["rows"][0]["batch_id"]

    def titles(self) -> list[str]:
        return sorted(row["title"] for row in self.rows())

    def test_each_import_is_listed_with_its_count_and_state(self):
        self.imported()
        row = self.bridge.imports()["rows"][0]
        self.assertEqual((row["status"], row["memories"], row["source"]), ("complete", 2, "other"))
        self.assertTrue(row["created_at"])
        self.assertTrue(row["can_undo"])

    def test_undo_import_deletes_what_it_brought_in_and_can_be_brought_back(self):
        batch = self.imported()
        before = self.titles()
        self.assertEqual(len(before), 4)  # Tea, Editor and the two imported
        result = self.bridge.import_undo(batch)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["retracted"], 2)
        self.assertEqual(self.titles(), ["Editor", "Tea"])
        deleted = self.bridge.deleted("all")
        self.assertEqual(len(deleted["rows"]), 2, "deleted, not erased: they can be brought back")
        row = self.bridge.imports()["rows"][0]
        self.assertEqual(row["status"], "undone")
        self.assertFalse(row["can_undo"])
        again = self.bridge.import_undo(batch)
        self.assertFalse(again["ok"])

    def test_undo_import_keeps_a_memory_changed_since(self):
        batch = self.imported()
        row = next(r for r in self.rows() if "river" in r["summary"])
        memory = self.store.read(self.general.curated, row["id"])
        self.store.revise(self.general.curated, memory.memory_id, expected_revision_id=memory.revision_id,
                          title=memory.title, content="The user lives near the sea now.", source=USER)
        result = self.bridge.import_undo(batch)
        self.assertEqual((result["retracted"], result["kept"]), (1, 1))
        self.assertIn("The user lives near the sea now.", [r["summary"] for r in self.rows()])

    def test_the_screens_may_read_the_history_and_undo_an_import(self):
        self.assertIn("imports", rules.READ_METHODS)
        self.assertIn("import_undo", rules.WRITE_METHODS)


class RefusedRestoreTests(_Files):
    def test_a_restore_refused_for_a_leftover_wal_explains_it_like_the_start_screen(self):
        backup = self.folder / "backup.sqlite3"
        self.service.create_backup(backup)
        self.dialogs.open_path = backup
        refused = LeftoverSidecarsError(self.paths.user_database, NOT_WRITTEN_HERE)
        with mock.patch.object(self.service, "restore_backup", side_effect=refused):
            result = self.bridge.restore_backup()
        self.assertFalse(result["ok"])
        problem = result["refused"]
        self.assertEqual(problem["kind"], "refused")
        self.assertEqual(problem["name"], "memories.sqlite3")
        self.assertEqual(problem["files"], [f"{self.paths.user_database}-wal", f"{self.paths.user_database}-shm"])
        self.assertEqual(self.bridge._ctx.state, "refused", "the app shows the refused screen from now on")


class PersonalExportTests(_Files):
    def setUp(self) -> None:
        super().setUp()
        self.control.set_personal_enabled(True)
        self.personal = self.control.personal_space()
        self.store.add(self.personal.curated, title="Birthday", content="The user's birthday dinner is quiet.",
                       source=USER)
        self.dialogs.save_path = self.folder / "export.md"

    def test_personal_is_exported_only_when_chosen(self):
        self.assertTrue(self.bridge.export_memories([self.general.space_id])["ok"])
        self.assertNotIn("birthday dinner", self.dialogs.save_path.read_text(encoding="utf-8"))
        self.dialogs.save_path = self.folder / "export with Personal.md"  # an export never writes over a file
        self.assertTrue(self.bridge.export_memories([self.general.space_id, PERSONAL_SPACE.space_id])["ok"])
        self.assertIn("birthday dinner", self.dialogs.save_path.read_text(encoding="utf-8"))


def body(source: str, start: str) -> str:
    """The text of one JS method or callback from ``start`` to the next method at the same indent."""
    at = source.index(start)
    end = re.search(r"\n  (?:async )?[A-Za-z_]+\(.*\) \{\n", source[at + len(start):])
    return source[at:at + len(start) + (end.start() if end else len(source))]


class ConfirmationTests(unittest.TestCase):
    def read(self, name: str) -> str:
        return (JS / name).read_text(encoding="utf-8")

    def assert_asks_before(self, text: str, call: str) -> None:
        self.assertIn(call, text)
        self.assertIn("BIO.modal(", text[:text.index(call)], f"a confirmation before {call}")

    def test_pause_all_asks_first(self):
        self.assert_asks_before(body(self.read("connections.js"), "async pauseAll()"), 'BIO.call("pause_all")')

    def test_turning_personal_on_or_off_asks_first(self):
        self.assert_asks_before(body(self.read("settings.js"), "  personalSection(d) {"), 'BIO.call("set_personal_enabled"')

    def test_applying_undo_what_this_tool_wrote_asks_first(self):
        text = self.read("drawer.js")
        apply = text[text.index('BIO.t("bulk.apply")'):]
        self.assert_asks_before(apply, 'BIO.call("bulk_apply"')

    def test_clear_all_asks_first(self):
        text = body(self.read("start.js"), "async migration(")
        before = text[:text.index('BIO.call("migrate"')]
        self.assertIn('BIO.t("migration.clear.title")', before, "its own confirmation, apart from the migration dialog")

    def test_export_lets_the_person_choose_the_spaces(self):
        text = body(self.read("settings.js"), "async exportMemories()")
        self.assert_asks_before(text, 'BIO.call("export_memories"')
        self.assertIn("personal", text)

    def test_a_dialog_opened_from_a_dialog_keeps_the_first(self):
        modal = body(self.read("dom.js").replace("BIO.modal = function (spec) {", "  modal(spec) {\n"), "  modal(spec)")
        self.assertNotIn("BIO.clear(root)", modal, "opening a dialog must not clear the one under it")
