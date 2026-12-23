# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The webview screens' bridge (bio_ce.webview.bridge) on synthetic data: what the screens read, and that every
write goes through the service with the same guarantees as before.

- Rule 4 (BIO_CE_V05_MODEL.md §8): Forget completely erases nothing unless Windows' own confirmation said yes.
- The person's move (owner 2026-11-30) is the AI move's mechanism: one space_moves row, shown and undoable; the same
  text in the target is not moved; a memory marked wrong is not moved.
- Going back to a version adds a new version; nothing is overwritten.
- No write path for memory text (no add, no edit).
"""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from bio_ce.authorship import ai_author, user_author, with_author
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import SourceProvenance
from bio_ce.desktop import AppDataPaths, DesktopMemoryService
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.webview.bridge import Bridge, Context


class FakeDialogs:
    def __init__(self, answer: bool = False) -> None:
        self.answer = answer
        self.asked: list[tuple[str, str]] = []

    def confirm_native(self, title: str, message: str) -> bool:
        self.asked.append((title, message))
        return self.answer

    def ask_folder(self):
        return None

    def ask_open_file(self, kinds=None):
        return None

    def ask_save_file(self, name):
        return None


def ai(host: str) -> SourceProvenance:
    return with_author(SourceProvenance("ai-auto-memory", f"{host}:t", {"host": host}), ai_author(host, f"conn_{host}"))


USER = with_author(SourceProvenance("user-entered", "t"), user_author())


class _Fixture(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-webview-bridge-")
        self.addCleanup(temp.cleanup)
        self.paths = AppDataPaths.under(Path(temp.name) / "BIO-CE")
        self.service = DesktopMemoryService(self.paths.user_database)
        self.addCleanup(self.service.close)
        self.control = ControlStore(control_database_for(self.paths.user_database))
        self.addCleanup(self.control.close)
        self.control.set_ui_language("en")
        self.dialogs = FakeDialogs()
        self.bridge = Bridge(Context(paths=self.paths, dialogs=self.dialogs, service=self.service,
                                     control=self.control))
        self.store = self.service._store
        self.general = next(s for s in self.control.spaces() if s.is_general)
        self.alpha = self.control.create_space("Alpha")
        self.tea = self.store.add(self.general.curated, title="Tea", content="The user drinks green tea.",
                                  source=ai("claude"))
        self.editor = self.store.add(self.general.curated, title="Editor", content="The user edits in vim.",
                                     source=USER)
        self.editor2 = self.store.revise(self.general.curated, self.editor.memory_id,
                                         expected_revision_id=self.editor.revision_id, title="Editor",
                                         content="The user edits in helix.", source=ai("codex"))

    def rows(self, space="all", **kwargs):
        result = self.bridge.memories(space, kwargs.get("query", ""), kwargs.get("sort", "changed"),
                                      kwargs.get("flagged", False))
        self.assertTrue(result["ok"], result)
        return result["rows"]

    def revisions(self, memory_id: str) -> list[tuple]:
        with closing(sqlite3.connect(self.paths.user_database)) as raw:
            return raw.execute("SELECT revision_id, content FROM revisions WHERE memory_id = ? ORDER BY "
                               "revision_number", (memory_id,)).fetchall()


class ReadTests(_Fixture):
    def test_spaces_always_then_projects_then_personal_with_counts(self):
        self.control.set_personal_enabled(True)
        result = self.bridge.spaces()
        self.assertEqual([s["kind"] for s in result["spaces"]], ["always", "project", "personal"])
        self.assertEqual(result["spaces"][0]["count"], 2)
        self.assertEqual(result["total"], 2)

    def test_rows_carry_space_date_and_the_writing_connection(self):
        rows = {row["title"]: row for row in self.rows()}
        self.assertEqual(rows["Tea"]["author"], "Claude Code")
        self.assertEqual(rows["Editor"]["author"], "Codex")
        self.assertEqual(rows["Tea"]["space"], "General")
        self.assertEqual([row["title"] for row in self.rows(query="helix")], ["Editor"])

    def test_a_memory_shows_its_versions_newest_first_and_who_wrote_them(self):
        detail = self.bridge.memory(self.general.space_id, self.editor.memory_id)
        self.assertEqual([v["number"] for v in detail["versions"]], [2, 1])
        self.assertTrue(detail["versions"][0]["current"])
        self.assertEqual(detail["first"]["name"], "You (app)")
        self.assertEqual(detail["now"]["name"], "Codex")
        self.assertEqual(detail["bulk"], {"connection_id": "conn_codex", "name": "Codex"})

    def test_a_failure_is_an_answer_not_an_exception(self):
        from bio_ce.ui import i18n
        i18n.set_language("en")
        self.control.set_ui_language("ko")
        result = self.bridge.archive_space(self.general.space_id)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "일반과 개인은 보관할 수 없습니다.", "in the screens' language")
        self.assertEqual(i18n.language(), "en", "the process-wide language is left as it was")

    def test_activity_never_shows_an_internal_name(self):
        # Owner's screen, 0.5.0-dev4 (2026-11-30): rows an earlier version's capture wrote showed "bio-ce-capture".
        for host in ("bio-ce-capture", "bio-ce-desktop", "bio-ce-import", "bio-ce-something-new"):
            self.control.record(host=host, connection_id=None, action="other", outcome="other")
        names = [row["host"] for row in self.bridge.activity()["rows"]]
        self.assertFalse([name for name in names if name.startswith("bio-ce-")], names)
        self.assertIn("Conversation capture (earlier version)", names)
        self.control.set_ui_language("ko")
        self.assertIn("대화 수집(이전 버전)", [row["host"] for row in self.bridge.activity()["rows"]])

    def test_markup_in_a_memory_comes_back_as_the_same_text(self):
        text = "<b>bold</b><img src=x onerror=alert(1)>"
        made = self.store.add(self.general.curated, title=text, content=text, source=USER)
        detail = self.bridge.memory(self.general.space_id, made.memory_id)
        self.assertEqual(detail["memory"]["title"], text)
        self.assertEqual(detail["memory"]["content"], text)


class WriteTests(_Fixture):
    def test_going_back_to_a_version_adds_a_new_one(self):
        before = self.revisions(self.editor.memory_id)
        result = self.bridge.revert_to(self.general.space_id, self.editor.memory_id, self.editor2.revision_id,
                                       self.editor.revision_id)
        self.assertTrue(result["ok"], result)
        after = self.revisions(self.editor.memory_id)
        self.assertEqual(after[:2], before, "earlier versions are untouched")
        self.assertEqual(after[-1][1], "The user edits in vim.")

    def test_going_back_on_a_stale_version_changes_nothing(self):
        before = self.revisions(self.editor.memory_id)
        result = self.bridge.revert_to(self.general.space_id, self.editor.memory_id, self.editor.revision_id,
                                       self.editor.revision_id)
        self.assertFalse(result["ok"])
        self.assertEqual(self.revisions(self.editor.memory_id), before)

    def test_mark_wrong_and_clear(self):
        self.assertTrue(self.bridge.flag_wrong(self.general.space_id, self.tea.memory_id)["ok"])
        self.assertEqual([row["title"] for row in self.rows(flagged=True)], ["Tea"])
        self.assertTrue(self.bridge.memory(self.general.space_id, self.tea.memory_id)["flag"]["on"])
        card = self.bridge.memory(self.general.space_id, self.tea.memory_id)
        self.assertTrue(self.bridge.clear_flag(self.general.space_id, self.tea.memory_id,
                                               self.tea.revision_id, card["flag"]["id"])["ok"])
        self.assertEqual(self.rows(flagged=True), [])

    def test_spaces_made_renamed_described_and_archived(self):
        made = self.bridge.create_space("Beta", "Beta things", True)
        self.assertTrue(made["ok"], made)
        beta = made["space"]["id"]
        self.assertFalse(self.bridge.create_space("beta", "", False)["ok"], "the same name is refused")
        self.assertTrue(self.bridge.rename_space(beta, "Gamma")["ok"])
        self.assertTrue(self.bridge.set_space_details(beta, "Gamma things", ["g", "gam"], False)["ok"])
        self.assertEqual(sorted(self.control.space_aliases()[beta]), ["g", "gam"])
        listed = {s["id"]: s for s in self.bridge.spaces()["spaces"]}
        self.assertEqual((listed[beta]["name"], listed[beta]["kind"]), ("Gamma", "project"))
        self.assertTrue(self.bridge.archive_space(beta)["ok"])
        self.assertNotIn(beta, {s["id"] for s in self.bridge.spaces()["spaces"]})
        self.assertFalse(self.bridge.archive_space(self.general.space_id)["ok"], "General stays")


class MoveTests(_Fixture):
    def test_the_persons_move_is_recorded_shown_and_undoable(self):
        result = self.bridge.move(self.general.space_id, self.tea.memory_id, self.alpha.space_id)
        self.assertEqual(result["result"]["moved"], 1, result)
        moves = self.control.space_moves_of(self.tea.memory_id)
        self.assertEqual(len(moves), 1)
        self.assertIsNone(moves[0]["connection_id"], "the person moved it")
        shown = self.bridge.memory(self.alpha.space_id, self.tea.memory_id)["moves"]
        self.assertEqual((shown[0]["source"], shown[0]["target"], shown[0]["by"]), ("General", "Alpha", "You (app)"))
        self.assertEqual(self.bridge.undo_move(moves[0]["move_id"])["result"]["status"], "undone")
        self.assertIn("Tea", [row["title"] for row in self.rows(self.general.space_id)])

    def test_the_same_text_in_the_target_is_not_moved(self):
        self.store.add(self.alpha.curated, title="Tea", content="The user drinks green tea.", source=USER)
        result = self.bridge.move(self.general.space_id, self.tea.memory_id, self.alpha.space_id)
        self.assertEqual((result["result"]["moved"], result["result"]["already"]), (0, 1))
        self.assertIn("Tea", [row["title"] for row in self.rows(self.general.space_id)])

    def test_a_memory_marked_wrong_is_not_moved(self):
        self.bridge.flag_wrong(self.general.space_id, self.tea.memory_id)
        result = self.bridge.move(self.general.space_id, self.tea.memory_id, self.alpha.space_id)
        self.assertEqual(result["result"]["refused"], ["marked_wrong"])

    def test_the_person_may_move_out_of_personal(self):
        self.control.set_personal_enabled(True)
        made = self.store.add(PERSONAL_SPACE.curated, title="Clinic", content="The clinic is on Elm Street.",
                              source=USER)
        result = self.bridge.move("personal", made.memory_id, self.general.space_id)
        self.assertEqual(result["result"]["moved"], 1, result)


class ForgetTests(_Fixture):
    """Rule 4: the permanent delete runs only after the confirmation Windows shows."""

    def test_without_the_windows_confirmation_nothing_is_erased(self):
        self.dialogs.answer = False
        before = self.revisions(self.tea.memory_id)
        result = self.bridge.forget(self.general.space_id, self.tea.memory_id)
        self.assertFalse(result["ok"])
        self.assertTrue(result["refused"])
        self.assertEqual(len(self.dialogs.asked), 1)
        self.assertIn("Tea", self.dialogs.asked[0][1])
        self.assertEqual(self.revisions(self.tea.memory_id), before)

    def test_with_it_the_memory_and_its_versions_are_erased(self):
        self.dialogs.answer = True
        result = self.bridge.forget(self.general.space_id, self.editor.memory_id)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.revisions(self.editor.memory_id), [])

    def test_a_deleted_memory_is_listed_brought_back_or_forgotten(self):
        self.store.retract(self.general.curated, self.tea.memory_id, expected_revision_id=self.tea.revision_id,
                           source=ai("claude"))
        deleted = self.bridge.deleted("all")["rows"]
        self.assertEqual([row["title"] for row in deleted], ["Tea"])
        self.assertTrue(self.bridge.restore(self.general.space_id, self.tea.memory_id)["ok"])
        self.assertIn("Tea", [row["title"] for row in self.rows()])
        self.store.retract(self.general.curated, self.tea.memory_id,
                           expected_revision_id=self.store.read(self.general.curated, self.tea.memory_id).revision_id,
                           source=ai("claude"))
        self.dialogs.answer = True
        self.assertTrue(self.bridge.forget(self.general.space_id, self.tea.memory_id)["ok"])
        self.assertEqual(self.revisions(self.tea.memory_id), [])


class StartTests(unittest.TestCase):
    def test_before_the_notice_nothing_is_open_and_accepting_opens_it(self):
        with tempfile.TemporaryDirectory(prefix="bio-ce-webview-start-") as folder:
            paths = AppDataPaths.under(Path(folder) / "BIO-CE")
            opened = []
            context = Context(paths=paths, dialogs=FakeDialogs(), state="privacy")
            context.open_data = lambda: (opened.append(True), setattr(context, "state", "ready"))
            bridge = Bridge(context)
            self.assertEqual(bridge.overview()["state"], "privacy")
            self.assertFalse(bridge.spaces()["ok"], "nothing to read before the notice")
            self.assertFalse(paths.user_database.exists())
            self.assertEqual(bridge.acknowledge_privacy()["state"], "ready")
            self.assertEqual(opened, [True])


if __name__ == "__main__":
    unittest.main()
