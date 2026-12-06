# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""D-164 follow-up (owner 2026-12-06): one AI save holds the write lock only briefly, also with many memories.

The D-164 fix (1.1.0.dev3) put the whole same-text search (a full-text search in every space the connection can read)
inside the write lock. In the 4-hour endurance run on dev3 that search took about 0.9 s per save at 24,000 memories;
the app's own writes waited past busy_timeout ("database is locked", 18 times) and the run did 24% fewer operations
than 1.0. The owner's rule: inside the write lock only the same-text check (the current same-text rule); the search
for similar memories runs before it, outside the lock, as before D-164. No table, column or index change.

This builds a synthetic data folder with 24,000 memories (the endurance run's size) and, when
BIO_CE_LOCK_HOLD_100K=1, one with 100,000, in four spaces with the endurance run's shared vocabulary (so the
search matches many memories; saved over the past 60 days, as a real data folder grows), then times how long
AutoMemoryWriter.create holds the control write lock (the memories write transaction runs inside it). BIO_CE_LOCK_HOLD_OUT=<file> writes the numbers as JSON.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import random
import statistics
import tempfile
import time
import unittest
import unittest.mock

from bio_ce.auto_memory import AutoMemoryWriter
from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

GENERAL = MemoryScope("bio-ce-personal", "default")
SPACES = ("Garden", "Kitchen", "Travel")
WORDS = ("green", "blue", "quiet", "early", "short", "warm", "metric", "dark", "plain", "local", "weekly", "small")
THINGS = ("tea", "tabs", "notes", "maps", "trains", "screens", "lists", "bread", "music", "plants", "fonts", "walks")
SAVES = 15
LIMIT_MS = 100  # a save's own insert and audit entry take a few milliseconds; 0.9 s was the dev3 endurance finding
WORST_CASE_LIMIT_MS = 250  # every memory changed in the last seconds: each title is read once inside the lock


def build(folder: Path, memories: int, age_days: float = 60) -> tuple[Path, str]:
    """A synthetic data folder: ``memories`` memories spread over General and three spaces, and one Auto memory
    connection that can read and write all of them. Returns the database and the connection id."""
    database = folder / "BIO-CE" / "data" / "memories.sqlite3"
    rng = random.Random(memories)
    store = SQLiteMemoryStore(database)
    with ControlStore(control_database_for(database)) as control:
        scopes = [GENERAL] + [control.create_space(name).curated for name in SPACES]
        grant, _token = control.create_grant("codex")
        control.set_mode(grant.connection_id, MODE_AUTO_MEMORY)
    source = SourceProvenance("user-entered", "lock-hold-seed")
    try:
        for start in range(0, memories, 2000):
            store.add_many([
                (rng.choice(scopes), f"codex note {number}",
                 f"The user said they prefer {rng.choice(WORDS)} {rng.choice(THINGS)} for seed-{number}.", source)
                for number in range(start, min(start + 2000, memories))])
        if age_days:  # saved over the past days, as a real data folder grows (synthetic times, same format)
            moment = datetime.now(timezone.utc)
            connection = store._connection
            rows = connection.execute("SELECT memory_id, current_revision_id FROM memories").fetchall()
            times = [(moment - timedelta(days=age_days * rng.random(), minutes=1)).isoformat(timespec="microseconds")
                     for _ in rows]
            connection.execute("BEGIN IMMEDIATE")  # one transaction (the store's connection commits each statement)
            connection.executemany("UPDATE memories SET created_at = ?, updated_at = ? WHERE memory_id = ?",
                                   [(when, when, memory_id) for when, (memory_id, _rev) in zip(times, rows)])
            connection.executemany("UPDATE revisions SET recorded_at = ? WHERE revision_id = ?",
                                   [(when, revision_id) for when, (_mem, revision_id) in zip(times, rows)])
            connection.execute("COMMIT")
    finally:
        store.close()
    return database, grant.connection_id


def lock_holds(database: Path, connection_id: str, saves: int = SAVES) -> list[float]:
    """Seconds the control write lock was held by each of ``saves`` new AI saves (texts like the endurance run's)."""
    rng = random.Random(7)
    holds: list[float] = []
    with ControlStore(control_database_for(database)) as control:
        original = control.held_write
        depth = [0]

        @contextmanager
        def timed():
            with original():
                depth[0] += 1
                start = time.perf_counter()
                try:
                    yield
                finally:
                    depth[0] -= 1
                    if depth[0] == 0:
                        holds.append(time.perf_counter() - start)

        control.held_write = timed
        writer = AutoMemoryWriter(database, control, scope=GENERAL, connection_id=connection_id,
                                  max_writes_per_hour=10 ** 9)
        for number in range(saves):
            before = len(holds)
            result = writer.create(
                title=f"codex note new-{number}",
                content=f"The user said they prefer {rng.choice(WORDS)} {rng.choice(THINGS)} for lockhold-{number}.",
                category="preference", confidence="high", evidence="user_stated", reason="said")
            assert result["status"] == "created", result
            assert len(holds) == before + 1, "the save did not take the write lock exactly once at the top level"
    return holds


class LockHoldTests(unittest.TestCase):
    results: dict[str, dict] = {}

    @classmethod
    def tearDownClass(cls):
        out = os.environ.get("BIO_CE_LOCK_HOLD_OUT")
        if out and cls.results:
            Path(out).write_text(json.dumps(cls.results, indent=2), encoding="utf-8")

    def check(self, memories: int, *, age_days: float = 60, limit_ms: float = LIMIT_MS, name: str = "") -> None:
        with tempfile.TemporaryDirectory(prefix="bio-ce-lockhold-") as folder:
            started = time.perf_counter()
            database, connection_id = build(Path(folder), memories, age_days)
            built = time.perf_counter() - started
            holds = lock_holds(database, connection_id)
        median_ms = statistics.median(holds) * 1000
        result = {"memories": memories, "saved_over_days": age_days, "saves": len(holds),
                  "median_ms": round(median_ms, 1), "max_ms": round(max(holds) * 1000, 1),
                  "all_ms": [round(h * 1000, 1) for h in holds], "build_s": round(built, 1), "limit_ms": limit_ms}
        type(self).results[name or str(memories)] = result
        print(json.dumps(result))
        self.assertLess(median_ms, limit_ms, f"one save holds the write lock too long: {result}")

    def test_one_save_holds_the_write_lock_briefly_at_24000_memories(self):
        self.check(24_000)

    @unittest.skipUnless(os.environ.get("BIO_CE_LOCK_HOLD_100K") == "1",
                         "100,000 memories take a few minutes to build; set BIO_CE_LOCK_HOLD_100K=1")
    def test_one_save_holds_the_write_lock_briefly_at_100000_memories(self):
        self.check(100_000)

    def test_right_after_24000_memories_were_imported_the_hold_stays_short(self):
        # The worst case: every memory changed within the last seconds (an import of 24,000 just finished), so the
        # check inside the lock reads every title once. It lasts only while those changes are recent.
        self.check(24_000, age_days=0, limit_ms=WORST_CASE_LIMIT_MS, name="24000-just-imported")


class SameTextInsideTheLockTests(unittest.TestCase):
    """The search runs before the lock now, so the check inside it must find a same text that arrived in between."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix="bio-ce-d164-inside-")
        self.addCleanup(self.folder.cleanup)
        self.database, self.connection_id = build(Path(self.folder.name), 50)
        self.control = ControlStore(control_database_for(self.database))
        self.addCleanup(self.control.close)
        self.writer = AutoMemoryWriter(self.database, self.control, scope=GENERAL, connection_id=self.connection_id,
                                       max_writes_per_hour=10 ** 9)

    def create(self, title="Tea ritual", content="The user drinks green tea at four."):
        return self.writer.create(title=title, content=content, category="preference", confidence="high",
                                  evidence="user_stated", reason="said")

    def between_search_and_lock(self, action):
        """Run ``action`` once, after this writer's search and before it takes the write lock."""
        original = AutoMemoryWriter._similar_everywhere

        def search_then_act(writer, *args, **kwargs):
            found = original(writer, *args, **kwargs)
            action()
            return found

        patcher = unittest.mock.patch.object(AutoMemoryWriter, "_similar_everywhere", search_then_act)
        patcher.start()
        self.addCleanup(patcher.stop)

    def titles(self, scope):
        store = SQLiteMemoryStore(self.database, read_only=True)
        try:
            return [revision.title for revision in store.list_current(scope, limit=500)]
        finally:
            store.close()

    def test_a_same_text_saved_by_another_writer_in_between_is_found(self):
        other = {}

        def another_writer():
            store = SQLiteMemoryStore(self.database)
            try:
                other["id"] = store.add(GENERAL, title="Tea ritual", content="The user drinks green tea at four.",
                                        source=SourceProvenance("user-entered", "other-writer")).memory_id
            finally:
                store.close()

        self.between_search_and_lock(another_writer)
        result = self.create(content="The user drinks green tea at four.  ")  # the same text by the same-text rule
        self.assertEqual(result["status"], "already_exists", result)
        self.assertEqual(result["memory_id"], other["id"])
        self.assertEqual(self.titles(GENERAL).count("Tea ritual"), 1)

    def test_a_same_text_moved_into_a_readable_space_in_between_is_found(self):
        from bio_ce.spaces import PERSONAL_SPACE

        store = SQLiteMemoryStore(self.database)
        try:  # Personal is not compared when writing to General
            personal = store.add(PERSONAL_SPACE.curated, title="Tea ritual", content="The user drinks green tea at four.",
                                 source=SourceProvenance("user-entered", "personal")).memory_id
        finally:
            store.close()

        def move_it():
            moving = SQLiteMemoryStore(self.database)
            try:
                moving.move(PERSONAL_SPACE.curated, GENERAL, [personal])
            finally:
                moving.close()

        self.between_search_and_lock(move_it)
        result = self.create()
        self.assertEqual((result["status"], result["memory_id"]), ("already_exists", personal), result)

    def test_a_different_text_in_between_does_not_stop_the_save(self):
        def another_writer():
            store = SQLiteMemoryStore(self.database)
            try:
                store.add(GENERAL, title="Tea ritual", content="The user drinks black tea at five.",
                          source=SourceProvenance("user-entered", "other-writer"))
            finally:
                store.close()

        self.between_search_and_lock(another_writer)
        self.assertEqual(self.create()["status"], "created")
        self.assertEqual(self.titles(GENERAL).count("Tea ritual"), 2)


if __name__ == "__main__":
    unittest.main()
