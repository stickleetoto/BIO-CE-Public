# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Owner decisions 2026-11-30 (night), for dev6.

The hourly write cap (30 memory changes per connection) stays and is not a setting, but:
1. creating spaces and moving memories don't count toward it (only memory changes do);
2. a connection at the cap shows it on its Connections card like the brakes, and the person can release it at once
   (counting starts again from then);
3. the refusal tells the AI tool to try again later, never to ask the user to confirm.

Undo what one connection moved (in the "undo what it wrote" dialog, a period at a time): each move that connection
made in the period goes back, newest first; one moved again or deleted since is skipped and listed; spaces that
connection made in the period and that are empty afterwards are archived. There is no undoing that undo (owner).
Synthetic data only.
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

from bio_ce.auto_memory import MAX_WRITES_PER_HOUR, AutoMemoryWriter
from bio_ce.connections import HostStatus
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.desktop import AppDataPaths, DesktopMemoryService
from bio_ce.mcp_server import create_mcp_server
from bio_ce.webview.bridge import Bridge, Context
from tests.integration.test_webview_bridge import FakeDialogs

USER = SourceProvenance("user-entered", "test")
GENERAL = MemoryScope("bio-ce-personal", "default")


def payload(result) -> dict:
    if getattr(result, "structured_content", None):
        return dict(result.structured_content)
    return json.loads(result.content[0].text)


class _Connections:
    """Stands in for the connection manager: Codex connected in Auto memory."""

    def __init__(self, connection_id: str) -> None:
        self.connection_id = connection_id

    def detect(self):
        return (HostStatus("codex", True, True, mode="auto_memory", connection_id=self.connection_id,
                           hooks_installed=True, skill="current"),)

    def status(self, host):
        return self.detect()[0]

    def connection_settings(self, host):
        return {"all_projects": True}

    def personal_access(self, host):
        return (False, False)


class _Fixture(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-dev6-")
        self.addCleanup(temp.cleanup)
        self.paths = AppDataPaths.under(Path(temp.name) / "BIO-CE")
        self.database = self.paths.user_database
        self.service = DesktopMemoryService(self.database)
        self.addCleanup(self.service.close)
        self.control = ControlStore(control_database_for(self.database))
        self.addCleanup(self.control.close)
        self.control.set_ui_language("en")
        self.grant, self.token = self.control.create_grant("codex")
        self.cid = self.grant.connection_id
        self.control.set_mode(self.cid, MODE_AUTO_MEMORY)
        self.bridge = Bridge(Context(paths=self.paths, dialogs=FakeDialogs(), service=self.service,
                                     control=self.control, connections=_Connections(self.cid)))

    def mcp(self, *calls: tuple[str, dict]) -> list[dict]:
        server, close = create_mcp_server(self.database, connection_id=self.cid, token=self.token)
        self.addCleanup(close)

        async def run():
            results = []
            async with Client(server, raise_exceptions=False) as client:
                for name, arguments in calls:
                    results.append(payload(await client.call_tool(name, arguments)))
            return results
        return asyncio.run(run())

    def card(self) -> dict:
        (card,) = self.bridge.connections()["cards"]
        return card


class WriteCapTests(_Fixture):
    def fill_the_cap(self) -> None:
        for number in range(MAX_WRITES_PER_HOUR):
            self.control.record(host="codex", connection_id=self.cid, action="create", outcome="created",
                                title=f"Synthetic {number}")

    def test_spaces_and_moves_do_not_count(self):
        made = self.store_memories(2)
        calls = [("bio_space_create", {"name": f"Topic {n}", "description": f"Synthetic topic {n}."})
                 for n in range(MAX_WRITES_PER_HOUR + 2)]
        calls.append(("bio_memory_move", {"memory_ids": made, "to_space": "Topic 0"}))
        results = self.mcp(*calls)
        self.assertEqual({r["status"] for r in results[:-1]}, {"created"}, results[-3:])
        self.assertEqual(len(results[-1]["moved"]), 2)
        self.assertEqual(self.control.writes_since(self.cid, __import__("datetime").timedelta(hours=1)), 0)
        (saved,) = self.mcp(("bio_memory_create", {
            "title": "Tea", "content": "The user drinks green tea every morning.", "category": "preference",
            "confidence": "high", "evidence": "user_stated", "space": "General"}))
        self.assertEqual(saved["status"], "created", saved)

    def store_memories(self, count: int) -> list[str]:
        store = self.service._store
        return [store.add(GENERAL, title=f"Note {n}", content=f"Synthetic note number {n} for moving.",
                          source=USER).memory_id for n in range(count)]

    def test_the_refusal_says_try_again_later_not_ask_the_user(self):
        self.fill_the_cap()
        writer = AutoMemoryWriter(self.database, self.control, scope=GENERAL, connection_id=self.cid)
        refused = writer.create(title="Tea", content="The user drinks green tea every morning.",
                                category="preference", confidence="high", evidence="user_stated")
        self.assertEqual((refused["status"], refused["code"]), ("refused", "rate_limited"), refused)
        step = refused["next_step"].lower()
        self.assertIn("later", step)
        for asking in ("ask the user", "user_confirmed", "confirm"):
            self.assertNotIn(asking, step)

    def test_the_cap_shows_on_the_card_and_the_person_releases_it(self):
        self.assertNotIn("rate", self.card()["brakes"])
        self.fill_the_cap()
        self.assertIn("rate", self.card()["brakes"])
        released = self.bridge.release_brake("codex")
        self.assertTrue(released["ok"], released)
        self.assertIn("rate", released["released"])
        self.assertNotIn("rate", self.card()["brakes"])
        outcomes = [(entry.action, entry.outcome) for entry in self.control.recent_activity()]
        self.assertIn(("write-cap", "released"), outcomes)
        writer = AutoMemoryWriter(self.database, self.control, scope=GENERAL, connection_id=self.cid)
        saved = writer.create(title="Tea", content="The user drinks green tea every morning.",
                              category="preference", confidence="high", evidence="user_stated")
        self.assertEqual(saved["status"], "created", "counting starts again from the release")


class MoveUndoTests(_Fixture):
    def setUp(self) -> None:
        super().setUp()
        store = self.service._store
        self.alpha = self.control.create_space("Alpha")
        self.notes = [store.add(GENERAL, title=f"Note {n}", content=f"Synthetic note number {n} to sort.",
                                source=USER).memory_id for n in range(3)]
        made, moved, moved_alpha = self.mcp(
            ("bio_space_create", {"name": "Sorted", "description": "Notes the tool sorted."}),
            ("bio_memory_move", {"memory_ids": self.notes[:2], "to_space": "Sorted"}),
            ("bio_memory_move", {"memory_ids": self.notes[2:], "to_space": "Alpha"}))
        self.assertEqual(made["status"], "created", made)
        self.sorted = next(space for space in self.control.spaces() if space.display_name == "Sorted")

    def where(self, memory_id: str) -> tuple[str, str]:
        with closing(sqlite3.connect(self.database)) as raw:
            return tuple(raw.execute("SELECT project, namespace FROM memories WHERE memory_id = ?",
                                     (memory_id,)).fetchone())

    def revisions(self) -> list[tuple]:
        with closing(sqlite3.connect(self.database)) as raw:
            return raw.execute("SELECT * FROM revisions ORDER BY revision_id").fetchall()

    def test_the_preview_lists_the_moves_and_the_spaces_that_would_be_empty(self):
        # The person moved one of them on afterwards: that move is not undone.
        self.bridge.move(self.sorted.space_id, self.notes[1], self.alpha.space_id)
        preview = self.bridge.bulk_preview(self.cid, "today")
        self.assertTrue(preview["ok"], preview)
        moves = {item["memory_id"]: item for item in preview["moves"]}
        self.assertEqual((moves[self.notes[0]]["action"], moves[self.notes[2]]["action"]), ("undo", "undo"))
        self.assertEqual(moves[self.notes[1]]["action"], "skipped")
        self.assertEqual(moves[self.notes[1]]["reason"], "moved_since")
        self.assertEqual([space["name"] for space in preview["archive"]], ["Sorted"])
        self.assertEqual(self.where(self.notes[0]), (self.sorted.project, "default"), "a preview changes nothing")

    def test_apply_moves_them_back_skips_the_rest_and_archives_the_empty_space(self):
        self.bridge.move(self.sorted.space_id, self.notes[1], self.alpha.space_id)
        before = self.revisions()
        preview = self.bridge.bulk_preview(self.cid, "today")
        done = self.bridge.bulk_apply(preview["token"])
        self.assertTrue(done["ok"], done)
        self.assertEqual((done["moves_undone"], done["moves_skipped"], done["archived"]), (2, 1, 1))
        self.assertEqual(self.where(self.notes[0]), (GENERAL.project, GENERAL.namespace))
        self.assertEqual(self.where(self.notes[2]), (GENERAL.project, GENERAL.namespace))
        self.assertEqual(self.where(self.notes[1]), (self.alpha.project, "default"), "the person's move stays")
        self.assertNotIn("Sorted", [space.display_name for space in self.control.spaces()])
        rows = self.control.space_moves_of(self.notes[0])
        self.assertTrue(any(row["undoes"] for row in rows), "the undo is recorded as a move naming the one it undoes")
        self.assertTrue(any("before-move-undo" in path.name for path in (self.database.parent / "backups").glob("*")),
                        "an automatic backup first")
        self.assertEqual(self.revisions(), before, "moves make no revision; text and history stay")

    def test_a_space_that_still_holds_memories_is_kept(self):
        self.service._store.add(self.sorted.curated, title="Other", content="Another note the person keeps here.",
                                source=USER)
        preview = self.bridge.bulk_preview(self.cid, "today")
        self.assertEqual(preview["archive"], [])
        done = self.bridge.bulk_apply(preview["token"])
        self.assertEqual(done["archived"], 0)
        self.assertIn("Sorted", [space.display_name for space in self.control.spaces()])

    def test_the_undo_of_moves_is_not_offered_again(self):
        preview = self.bridge.bulk_preview(self.cid, "today")
        self.bridge.bulk_apply(preview["token"])
        again = self.bridge.bulk_preview(self.cid, "today")
        self.assertFalse([item for item in again["moves"] if item["action"] == "undo"],
                         "moves already undone are not offered again")
        self.assertFalse([batch for batch in again["batches"] if batch.get("kind") == "moves"],
                         "no batch to undo the undo of moves (owner)")


if __name__ == "__main__":
    unittest.main()
