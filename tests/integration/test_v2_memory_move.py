# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v0.5 V2d (owner 2026-11-24; BIO_CE_V05_MODEL.md §6.1, M3, M13, M17, M21, A1): an AI tool moves memories between
spaces. Text and revisions stay; each move is a row in space_moves (no new revision) and can be undone. Moving out of
Personal is the person's only; into Personal needs Personal write access. A memory whose same text is already in the
target space is not moved. At most 30 moves per connection per hour. A memory marked wrong is not moved (its mark
names its space). Synthetic data only.
"""

from __future__ import annotations

import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from mcp import Client

from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.desktop import DesktopMemoryService
from bio_ce.mcp_server import create_mcp_server
from bio_ce.space_moves import undo_move
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

GENERAL = MemoryScope("bio-ce-personal", "default")
USER = SourceProvenance("user-entered", "test")


def payload(result) -> dict:
    if getattr(result, "structured_content", None):
        return dict(result.structured_content)
    return json.loads(result.content[0].text)


class MoveTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-v2-move-")
        self.addCleanup(temp.cleanup)
        self.database = Path(temp.name) / "data" / "memories.sqlite3"
        self.control = ControlStore(control_database_for(self.database))
        self.addCleanup(self.control.close)
        self.alpha = self.control.create_space("Alpha")
        self.control.set_personal_enabled(True)
        store = SQLiteMemoryStore(self.database)
        try:
            self.notes = [store.add(GENERAL, title=f"Alpha note {n}", content=f"Alpha builds step {n} of {n + 7}.",
                                    source=USER) for n in range(3)]
            self.twin = store.add(GENERAL, title="Release day", content="Alpha releases on Friday.", source=USER)
            self.there = store.add(self.alpha.curated, title="Release day", content="Alpha releases on Friday!",
                                   source=USER)
            self.case = store.add(GENERAL, title="Flag", content="Use -R for recursive.", source=USER)
            store.add(self.alpha.curated, title="Flag", content="Use -r for recursive.", source=USER)
            self.private = store.add(PERSONAL_SPACE.curated, title="Clinic", content="The user's clinic is nearby.",
                                     source=USER)
        finally:
            store.close()
        self.grant, self.token = self.control.create_grant("codex")
        self.control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)
        self.control.set_personal_access(self.grant.connection_id, can_read=True, can_write=True)

    def move(self, ids, to_space: str, space: str | None = None):
        server, close = create_mcp_server(self.database, connection_id=self.grant.connection_id, token=self.token)
        self.addCleanup(close)
        arguments = {"memory_ids": list(ids), "to_space": to_space, **({"space": space} if space else {})}

        async def run():
            async with Client(server, raise_exceptions=False) as client:
                return await client.call_tool("bio_memory_move", arguments)
        return asyncio.run(run())

    def where(self, memory_id: str) -> tuple[str, str]:
        with closing(sqlite3.connect(self.database)) as raw:
            return tuple(raw.execute("SELECT project, namespace FROM memories WHERE memory_id = ?",
                                     (memory_id,)).fetchone())

    def revisions(self, memory_id: str) -> int:
        with closing(sqlite3.connect(self.database)) as raw:
            return raw.execute("SELECT COUNT(*) FROM revisions WHERE memory_id = ?", (memory_id,)).fetchone()[0]

    def test_a_move_keeps_text_and_history_is_recorded_and_can_be_undone(self):
        note = self.notes[0]
        result = payload(self.move([note.memory_id], "Alpha"))
        (moved,) = result["moved"]
        self.assertEqual(self.where(note.memory_id), (self.alpha.project, "default"))
        self.assertEqual(self.revisions(note.memory_id), 1, "no new revision")
        with closing(sqlite3.connect(self.control.path)) as raw:
            row = raw.execute("SELECT memory_id, from_project, to_project, connection_id FROM space_moves "
                              "WHERE move_id = ?", (moved["move_id"],)).fetchone()
        self.assertEqual(row, (note.memory_id, "bio-ce-personal", self.alpha.project, self.grant.connection_id))
        service = DesktopMemoryService(self.database)
        self.addCleanup(service.close)
        undone = undo_move(service._store, self.control, moved["move_id"])
        self.assertEqual(undone["status"], "undone")
        self.assertEqual(self.where(note.memory_id), ("bio-ce-personal", "default"))
        self.assertEqual(undo_move(service._store, self.control, moved["move_id"])["status"], "already_undone")

    def test_the_history_lists_the_move(self):
        note = self.notes[1]
        self.move([note.memory_id], "Alpha")
        server, close = create_mcp_server(self.database, connection_id=self.grant.connection_id, token=self.token)
        self.addCleanup(close)

        async def run():
            async with Client(server, raise_exceptions=True) as client:
                return payload(await client.call_tool("bio_memory_history", {"memory_id": note.memory_id,
                                                                             "space": "Alpha"}))
        history = asyncio.run(run())
        self.assertEqual(len(history["revisions"]), 1)
        (move,) = history["moves"]
        self.assertEqual((move["from"], move["to"]), ("General", "Alpha"))

    def test_out_of_personal_is_the_persons_only(self):
        result = self.move([self.private.memory_id], "General", space="Personal")
        self.assertTrue(result.is_error or payload(result).get("code") == "personal_out")
        self.assertEqual(self.where(self.private.memory_id), ("bio-ce-personal", "personal"))

    def test_into_personal_needs_personal_write(self):
        self.assertEqual(len(payload(self.move([self.notes[1].memory_id], "Personal"))["moved"]), 1)
        self.control.set_personal_access(self.grant.connection_id, can_read=True, can_write=False)
        result = self.move([self.notes[2].memory_id], "Personal")
        self.assertTrue(result.is_error)
        self.assertEqual(self.where(self.notes[2].memory_id), ("bio-ce-personal", "default"))

    def test_the_same_text_in_the_target_is_not_moved_but_a_case_difference_is(self):
        result = payload(self.move([self.twin.memory_id, self.case.memory_id], "Alpha"))
        self.assertEqual(result["already_in_target"], [{"memory_id": self.twin.memory_id,
                                                        "existing_id": self.there.memory_id}])
        self.assertEqual(self.where(self.twin.memory_id), ("bio-ce-personal", "default"), "both stay")
        self.assertEqual([item["memory_id"] for item in result["moved"]], [self.case.memory_id],
                         "-R and -r are different text")

    def test_a_marked_memory_is_not_moved(self):
        service = DesktopMemoryService(self.database)
        self.addCleanup(service.close)
        service.flag_wrong(self.control, self.notes[0].memory_id)
        result = payload(self.move([self.notes[0].memory_id], "Alpha"))
        self.assertEqual(result["moved"], [])
        self.assertEqual(result["refused"][0]["code"], "marked_wrong")

    def test_no_count_limit_on_moves(self):
        # Rule change (owner 2026-11-30): the move brake (30 per connection per hour, M3) is gone. A call still takes
        # at most 30 ids; calls can follow one another without limit.
        store = SQLiteMemoryStore(self.database)
        try:
            many = [store.add(GENERAL, title=f"Item {n}", content=f"Synthetic item number {n} of the batch.",
                              source=USER).memory_id for n in range(75)]
        finally:
            store.close()
        for start in range(0, 75, 30):
            result = payload(self.move(many[start:start + 30], "Alpha"))
            self.assertEqual(len(result["moved"]), len(many[start:start + 30]), result)
        self.assertEqual({self.where(memory_id) for memory_id in many}, {(self.alpha.project, "default")})
        self.assertEqual(len(self.control.space_moves_of(many[74])), 1, "every move is still recorded")


if __name__ == "__main__":
    unittest.main()
