# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v0.5 stage V1 (owner 2026-11-24; BIO_CE_V05_MODEL.md §1.2, §4): an AI retracts directly, and two brakes.

- A retraction by an AI tool happens at once (no request waiting for the user). It is a new revision, so the memory
  can be brought back. A memory the user marked wrong is retracted only through bio_memory_resolve_flag.
- Retract brake (O2): per connection, 3 retractions within 10 minutes; the next one is refused and the brake stays
  on until a person releases it in the app.
- Edit brake (M2): per connection, 5 changes (updates or retractions) of memories whose current revision another
  author wrote, within 10 minutes; the next such change is refused and the brake stays on until a person releases
  it. Its own memories it can still change.
- Every refusal names a code and what to do next, and is recorded (counted per connection later).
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

from bio_ce.auto_memory import AutoMemoryWriter
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryNotFoundError, MemoryScope
from bio_ce.desktop import DesktopMemoryService
from bio_ce.mcp_server import create_mcp_server

GENERAL = MemoryScope("bio-ce-personal", "default")
# Distinct sentences, so today's duplicate check (similarity 0.82) does not join them.
TOPICS = ["drinks green tea in the morning", "keeps a paper notebook for meetings", "runs on Tuesday evenings",
          "reads science fiction on trains", "plays the cello on weekends", "grows basil on the balcony",
          "prefers aisle seats on flights", "writes code reviews before lunch", "collects old postcards"]
CHANGES = ["switched to black coffee", "moved meetings to a tablet", "now cycles instead", "listens to podcasts now",
           "took up the violin", "grows mint now", "now prefers window seats", "reviews code after lunch",
           "gave the postcards away"]


def payload(result) -> dict:
    if getattr(result, "structured_content", None):
        return dict(result.structured_content)
    return json.loads(result.content[0].text)


class _Fixture(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-v1-brakes-")
        self.addCleanup(temp.cleanup)
        self.database = Path(temp.name) / "data" / "memories.sqlite3"
        self.service = DesktopMemoryService(self.database)
        self.addCleanup(self.service.close)
        self.users = [self.service.add(title=f"Habit {n}", content=f"The user {TOPICS[n]}.", source_ref="t")
                      for n in range(8)]
        self.control = ControlStore(control_database_for(self.database))
        self.addCleanup(self.control.close)
        self.grant, self.token = self.control.create_grant("codex")
        self.control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)
        self.writer = AutoMemoryWriter(self.database, self.control, scope=GENERAL,
                                       connection_id=self.grant.connection_id)

    def own(self, n: int) -> dict:
        made = self.writer.create(title=f"Own {n}", content=f"Own note: the user {CHANGES[n]}.",
                                  category="preference", confidence="high", evidence="user_stated")
        self.assertEqual(made["status"], "created", made)
        return made

    def current(self, memory_id: str):
        return self.service.read(memory_id)

    def update(self, memory_id: str, text: str) -> dict:
        now = self.current(memory_id)
        return self.writer.update(memory_id=memory_id, expected_revision_id=now.revision_id, title=now.title,
                                  content=text, change_type="correction", confidence="high", evidence="user_stated")

    def retract(self, memory_id: str) -> dict:
        return self.writer.request_retract(memory_id=memory_id,
                                           expected_revision_id=self.current(memory_id).revision_id)

    def audit(self, outcome: str) -> list[dict]:
        with closing(sqlite3.connect(self.control.path)) as raw:
            raw.row_factory = sqlite3.Row
            return [dict(row) for row in raw.execute(
                "SELECT * FROM audit_log WHERE connection_id = ? AND outcome = ? ORDER BY entry_id",
                (self.grant.connection_id, outcome))]

    def age_audit(self, minutes: int) -> None:
        """Move every audit row of this connection back in time (a window that has passed)."""
        with closing(sqlite3.connect(self.control.path)) as raw:
            raw.execute("UPDATE audit_log SET recorded_at = strftime('%Y-%m-%dT%H:%M:%fZ', recorded_at, ?) "
                        "WHERE connection_id = ?", (f"-{minutes} minutes", self.grant.connection_id))
            raw.commit()


class DirectRetractTests(_Fixture):
    def test_an_ai_retraction_happens_at_once_and_can_be_brought_back(self):
        made = self.own(1)
        result = self.retract(made["memory_id"])
        self.assertEqual(result["status"], "retracted", result)
        self.assertTrue(result["restorable"])
        with self.assertRaises(MemoryNotFoundError):
            self.current(made["memory_id"])
        back = self.service.restore_retracted(made["memory_id"])
        self.assertIn(CHANGES[1], back.content)
        self.assertEqual(len(self.audit("retracted")), 1)

    def test_a_marked_memory_is_retracted_only_through_resolving(self):
        target = self.users[0]
        self.service.flag_wrong(self.control, target.memory_id)
        result = self.retract(target.memory_id)
        self.assertEqual((result["status"], result["code"]), ("rejected", "marked_wrong"))
        self.assertIn("bio_memory_pending", result["next_step"])
        self.assertEqual(self.current(target.memory_id).revision_id, target.revision_id, "nothing changed")

    def test_resolve_flag_retract_is_direct_and_closes_the_mark(self):
        target = self.users[0]
        self.service.flag_wrong(self.control, target.memory_id)
        server, close = create_mcp_server(self.database, connection_id=self.grant.connection_id, token=self.token)
        self.addCleanup(close)

        async def steps():
            async with Client(server, raise_exceptions=True) as client:
                return payload(await client.call_tool("bio_memory_resolve_flag", {
                    "memory_id": target.memory_id, "outcome": "retract",
                    "expected_revision_id": target.revision_id}))
        result = asyncio.run(steps())
        self.assertEqual(result["status"], "retracted", result)
        with self.assertRaises(MemoryNotFoundError):
            self.current(target.memory_id)
        self.assertFalse(self.service.flag_of(self.control, target.memory_id))


class RetractBrakeTests(_Fixture):
    def test_three_in_ten_minutes_then_refused_until_a_person_releases_it(self):
        made = [self.own(n) for n in range(5)]
        for item in made[:3]:
            self.assertEqual(self.retract(item["memory_id"])["status"], "retracted")
        refused = self.retract(made[3]["memory_id"])
        self.assertEqual((refused["status"], refused["code"]), ("rejected", "brake"))
        self.assertIn("app", refused["next_step"])
        self.assertEqual(self.current(made[3]["memory_id"]).memory_id, made[3]["memory_id"], "not retracted")
        self.age_audit(30)  # the window passed, but the brake stays until a person releases it
        self.assertEqual(self.retract(made[3]["memory_id"])["code"], "brake")
        self.assertIn("retract", self.control.brakes(self.grant.connection_id))
        self.control.release_brakes(self.grant.connection_id, released_by="user_app")
        self.assertEqual(self.retract(made[3]["memory_id"])["status"], "retracted")
        self.assertEqual(self.control.brakes(self.grant.connection_id), {})

    def test_retractions_older_than_ten_minutes_do_not_count(self):
        made = [self.own(n) for n in range(4)]
        for item in made[:3]:
            self.retract(item["memory_id"])
        self.age_audit(11)
        self.assertEqual(self.retract(made[3]["memory_id"])["status"], "retracted")


class EditBrakeTests(_Fixture):
    def test_five_changes_of_other_authors_memories_then_refused(self):
        for n in range(5):
            result = self.update(self.users[n].memory_id, f"Changed: the user {CHANGES[n]}, no longer {TOPICS[n]}.")
            self.assertEqual(result["status"], "updated", result)
        refused = self.update(self.users[5].memory_id, f"Changed: the user {CHANGES[5]}.")
        self.assertEqual((refused["status"], refused["code"]), ("rejected", "brake"))
        self.assertEqual(self.current(self.users[5].memory_id).revision_id, self.users[5].revision_id)
        # Retracting another author's memory is refused too; its own memories it can still change.
        self.assertEqual(self.retract(self.users[6].memory_id)["code"], "brake")
        own = self.own(1)
        self.assertEqual(self.update(own["memory_id"], "Own note changed: the user sold the violin.")["status"],
                         "updated")
        self.assertEqual(set(self.control.brakes(self.grant.connection_id)), {"edit"})
        self.control.release_brakes(self.grant.connection_id, released_by="user_app")
        self.assertEqual(self.update(self.users[5].memory_id, f"Changed: the user {CHANGES[5]}.")["status"],
                         "updated")

    def test_its_own_memories_do_not_count(self):
        made = [self.own(n) for n in range(7)]
        for number, item in enumerate(made):
            changed = self.update(item["memory_id"], f"Own note changed again, entry {number} is different now.")
            self.assertEqual(changed["status"], "updated", changed)
        self.assertEqual(self.control.brakes(self.grant.connection_id), {})

    def test_the_refusals_are_recorded_with_their_code(self):
        for n in range(5):
            self.update(self.users[n].memory_id, f"Changed: the user {CHANGES[n]}, no longer {TOPICS[n]}.")
        self.update(self.users[5].memory_id, f"Changed: the user {CHANGES[5]}.")
        (row,) = self.audit("rejected")
        self.assertEqual(json.loads(row["detail_json"])["code"], "brake")


if __name__ == "__main__":
    unittest.main()
