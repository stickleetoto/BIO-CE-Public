# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Who wrote each revision (owner instruction 2026-11-21, work A): the author is whoever made that revision's text.
The path it took, where it came from, and who moved or approved it are recorded apart (synthetic data only).

- an AI connection's text keeps that connection as its author through the inbox and the review queue; the person
  who moved or approved it is ``handled_by`` (the defect fixed here: moving an AI item from the inbox made its source
  "user-entered");
- a person's own text in the app is "user (app)"; a file import is "import" (the file's origin stays in the source);
  a conversation-capture candidate is "capture"; an undo that puts an earlier revision's text back is "revert" and
  names the revision it put back, whose own author stays as it was;
- revisions written before this change have no author: they read as unknown, their stored source is never
  rewritten, and an old "user-entered" source is never turned into "user (app)"; an item without an author that is
  moved or approved passes on "unknown" (only the handler is added).
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest

from bio_ce.auto_memory import AutoMemoryWriter, ReviewService
from bio_ce.authorship import UNKNOWN, ai_author, author_of, handled_by_of
from bio_ce.capture.judge import NEW, USER, Judgement
from bio_ce.capture.service import CaptureService
from bio_ce.control_store import MODE_AUTO_MEMORY, SAVE_COLLECT, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.desktop import DesktopMemoryService
from bio_ce.importer import entry_source
from bio_ce.inbox import inbox_scope, kept_scope
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

GENERAL = MemoryScope("bio-ce-personal", "default")
INBOX = inbox_scope(GENERAL)
CLIENT = {"name": "codex-mcp-client", "version": "0.170.0"}


def stored_rows(database: Path, memory_id: str) -> list[tuple]:
    """The revisions of one memory exactly as the file holds them."""
    with closing(sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True)) as db:
        return db.execute("SELECT revision_id, source_type, source_ref, source_metadata_json, title, content "
                          "FROM revisions WHERE memory_id = ? ORDER BY revision_number", (memory_id,)).fetchall()


class _Fixture(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-authors-")
        self.addCleanup(temp.cleanup)  # runs last: every file below is closed first
        self.database = Path(temp.name) / "data" / "memories.sqlite3"
        SQLiteMemoryStore(self.database).close()
        self.control = ControlStore(control_database_for(self.database))
        self.addCleanup(self.control.close)
        self.grant, _token = self.control.create_grant("codex")
        self.control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)
        self.service = DesktopMemoryService(self.database)
        self.addCleanup(self.service.close)

    def writer(self, *, collect: bool = False, model: str | None = None) -> AutoMemoryWriter:
        if collect:
            self.control.set_connection_settings(self.grant.connection_id, save_mode=SAVE_COLLECT)
        return AutoMemoryWriter(self.database, self.control, scope=GENERAL, connection_id=self.grant.connection_id,
                                client=CLIENT)

    def store(self) -> SQLiteMemoryStore:
        store = SQLiteMemoryStore(self.database)
        self.addCleanup(store.close)
        return store

    def codex_author(self) -> dict:
        return {"kind": "ai", "host": "codex", "connection_id": self.grant.connection_id}


class OtherPathTests(_Fixture):
    def test_the_users_own_text_in_the_app_is_user_app(self):
        added = self.service.add(title="Editor", content="The user edits in helix.", source_ref="test")
        changed = self.service.revise(added, title="Editor", content="The user edits in helix and vim.",
                                      source_ref="test")
        self.assertEqual(author_of(added), {"kind": "user_app"})
        self.assertEqual(author_of(changed), {"kind": "user_app"})
        self.assertIsNone(handled_by_of(changed))

    def test_an_imported_entry_is_written_by_the_import_and_names_its_file_in_the_source(self):
        from bio_ce.importer import PreviewItem

        item = PreviewItem(key=1, content="The user drinks barley tea.", original="The user drinks barley tea.",
                           date_text=None, claimed_date=None, claimed_precision=None, section=None,
                           destination="general")
        source = entry_source(item, source="chatgpt", batch_id="imp_1", imported_at="2026-11-21T00:00:00Z")
        self.assertEqual(author_of(SourceProvenance(source.source_type, source.source_ref, source.metadata)),
                         {"kind": "import"})
        self.assertEqual(source.metadata["import_source"], "chatgpt")


class SuggestionResultTests(unittest.TestCase):
    """Owner A2 (2026-11-22): never "unknown" for an approved suggestion. The text that survives keeps its author and
    the other items go into the origin list; only a text BIO CE put together from several is "several authors"."""

    CODEX = {"kind": "ai", "host": "codex", "connection_id": "conn_a"}
    CLAUDE = {"kind": "ai", "host": "claude", "connection_id": "conn_b"}

    def part(self, number: int, content: str, author: dict | None):
        from types import SimpleNamespace
        metadata = {"host": author["host"]} if author else {}
        if author:
            metadata["author"] = author
        return SimpleNamespace(memory_id=f"mem_part{number:08d}", revision_id="rev_" + f"{number:x}" * 64,
                               title="Deploys", content=content,
                               source=SourceProvenance("ai-auto-memory", f"x:{number}", metadata))

    def test_a_several_authors_value_from_dev8_still_reads(self):
        value = {"kind": "multiple", "authors": [self.CODEX, self.CLAUDE]}
        self.assertEqual(author_of({"author": value}), value)


class EarlierRevisionTests(_Fixture):
    def test_earlier_revisions_read_as_unknown_and_are_never_rewritten(self):
        store = self.store()
        old_user = store.add(GENERAL, title="Indent", content="Four spaces.",
                             source=SourceProvenance("user-entered", "bio-ce-desktop"))
        old_ai = store.add(GENERAL, title="Units", content="Metric units.",
                           source=SourceProvenance("ai-auto-memory", "codex:old", {"host": "codex"}))
        before = {memory: stored_rows(self.database, memory) for memory in (old_user.memory_id, old_ai.memory_id)}
        self.assertEqual(author_of(old_user), {"kind": UNKNOWN}, "an old user-entered source is not 'user (app)'")
        self.assertEqual(author_of(old_ai), {"kind": UNKNOWN}, "an old host is not used to guess an author")
        changed = self.service.revise(old_user, title="Indent", content="Four spaces, never tabs.", source_ref="t")
        self.assertEqual(author_of(changed), {"kind": "user_app"})
        self.assertEqual(stored_rows(self.database, old_user.memory_id)[0], before[old_user.memory_id][0])
        self.assertEqual(stored_rows(self.database, old_ai.memory_id), before[old_ai.memory_id])

    def test_a_malformed_or_foreign_author_value_reads_as_unknown(self):
        for value in ("codex", {"kind": "ai"}, {"kind": "ai", "host": 7}, {"kind": "owner"}, ["ai"],
                      {"kind": "multiple", "authors": "codex"}, {"kind": "revert"},
                      {"kind": "multiple", "authors": [{"kind": "multiple", "authors": []}]}):
            with self.subTest(value=value):
                source = SourceProvenance("ai-auto-memory", "codex:x", {"author": value})
                self.assertEqual(author_of(source), {"kind": UNKNOWN})


if __name__ == "__main__":
    unittest.main()
