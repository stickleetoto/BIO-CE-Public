# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v0.4.5 list index (owner approval 2026-11-19): added only, and a rollback to v0.4.4 and back keeps working.

``memories_scope_updated`` lets a space's list (newest change first) and its counts read only that space's rows.
The database stays at user_version 1. v0.4.4 checks only the version and its tables, so it opens a database
with the index and writes to it (SQLite keeps the index up to date); opening it with this version again finds
the index in place and everything consistent. The rollback test runs the published v0.4.4-rc4 code itself
(``git archive`` of the tag), not a copy of its rules.
"""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest
from contextlib import closing

from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

ROOT = Path(__file__).resolve().parents[2]
GENERAL = MemoryScope("bio-ce-personal", "default")
OTHER = MemoryScope("bio-ce-personal", "space-alpha")
SOURCE = SourceProvenance("user-entered", "test")
INDEX = "memories_scope_updated"
ROLLBACK_TAG = "v0.4.4-rc4"


def indexes(database: Path) -> set[str]:
    with closing(sqlite3.connect(database)) as raw:
        return {row[0] for row in raw.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}


def user_version(database: Path) -> int:
    with closing(sqlite3.connect(database)) as raw:
        return int(raw.execute("PRAGMA user_version").fetchone()[0])


def full_scan_order(database: Path, scope: MemoryScope) -> list[str]:
    """The list's order computed without any index (the reference)."""
    with closing(sqlite3.connect(database)) as raw:
        rows = raw.execute(
            """SELECT m.memory_id FROM memories AS m NOT INDEXED
               JOIN revisions AS r ON r.revision_id = m.current_revision_id
               WHERE m.project = ? AND m.namespace = ? AND r.kind IN ('assertion', 'revision')
               ORDER BY m.updated_at DESC, m.memory_id COLLATE BINARY ASC""",
            (scope.project, scope.namespace)).fetchall()
    return [str(row[0]) for row in rows]


class ListIndexTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-list-index-")
        self.database = Path(self.temp.name) / "data" / "memories.sqlite3"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def fill(self, store: SQLiteMemoryStore, count: int = 30) -> None:
        for number in range(count):
            store.add(GENERAL if number % 3 else OTHER, title=f"Memory {number}", content=f"Text {number}.",
                      source=SOURCE, recorded_at=f"2026-01-{1 + number % 28:02d}T10:00:00Z")

    def test_a_new_database_has_the_index_and_stays_at_version_1(self):
        store = SQLiteMemoryStore(self.database)
        store.close()
        self.assertIn(INDEX, indexes(self.database))
        self.assertEqual(user_version(self.database), 1)

    def test_a_v044_database_gets_the_index_when_opened_and_nothing_else_changes(self):
        store = SQLiteMemoryStore(self.database)
        self.fill(store)
        store.close()
        with closing(sqlite3.connect(self.database)) as raw:  # what v0.4.4 left: the same file without the index
            raw.execute(f"DROP INDEX {INDEX}")
            raw.commit()
            before = raw.execute("SELECT * FROM memories ORDER BY memory_id").fetchall()
            tables = raw.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'").fetchall()
        self.assertNotIn(INDEX, indexes(self.database))  # positive control
        SQLiteMemoryStore(self.database).close()
        self.assertIn(INDEX, indexes(self.database))
        with closing(sqlite3.connect(self.database)) as raw:
            self.assertEqual(raw.execute("SELECT * FROM memories ORDER BY memory_id").fetchall(), before)
            self.assertEqual(raw.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'").fetchall(),
                             tables, "tables unchanged: the index is the only addition")
            self.assertEqual(raw.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(user_version(self.database), 1)

    def test_the_list_and_the_count_read_only_their_space_through_the_index(self):
        store = SQLiteMemoryStore(self.database)
        self.fill(store)
        statements: list[str] = []
        store._connection.set_trace_callback(statements.append)
        listed = store.list_current(GENERAL, limit=500)
        store.count_current(GENERAL)
        store._connection.set_trace_callback(None)
        plans = []
        for sql in statements:
            if "FROM memories AS m" in sql and "m.namespace" in sql and "m.memory_id =" not in sql:  # not the checks
                plans.append(" ".join(str(row[-1]) for row in store._connection.execute(f"EXPLAIN QUERY PLAN {sql}")))
        store.close()
        self.assertEqual(len(plans), 2, statements)
        for plan in plans:
            self.assertIn(INDEX, plan)
        self.assertNotIn("USE TEMP B-TREE FOR ORDER BY", plans[0], "the index gives the order; nothing is sorted")
        self.assertEqual([r.memory_id for r in listed], full_scan_order(self.database, GENERAL))

    def test_a_rollback_to_v044_and_an_upgrade_again_keep_everything(self):
        old_src = self.export_tag_src()
        store = SQLiteMemoryStore(self.database)
        self.fill(store)
        kept = store.list_current(GENERAL, limit=500)
        store.close()
        self.assertIn(INDEX, indexes(self.database))
        # v0.4.4-rc4's own code opens the database (with the index), adds, revises, and retracts, and lists.
        script = (
            "import json, sys\n"
            f"sys.path.insert(0, {str(old_src)!r})\n"
            "import bio_ce\n"
            "from bio_ce.core.models import MemoryScope, SourceProvenance\n"
            "from bio_ce.storage.sqlite_store import SQLiteMemoryStore\n"
            "scope = MemoryScope('bio-ce-personal', 'default')\n"
            f"store = SQLiteMemoryStore({str(self.database)!r})\n"
            "source = SourceProvenance('user-entered', 'v044')\n"
            "added = store.add(scope, title='Added by v0.4.4', content='Written after the rollback.', source=source)\n"
            "first = store.list_current(scope, limit=500)\n"
            "changed = store.revise(scope, first[-1].memory_id, expected_revision_id=first[-1].revision_id,\n"
            "                       title='Changed by v0.4.4', content='Revised after the rollback.', source=source)\n"
            "gone = store.retract(scope, first[-2].memory_id, expected_revision_id=first[-2].revision_id,\n"
            "                     source=source)\n"
            "listed = [r.memory_id for r in store.list_current(scope, limit=500)]\n"
            "store.close()\n"
            "json.dump({'version': bio_ce.__version__, 'module': bio_ce.__file__, 'added': added.memory_id,\n"
            "           'changed': changed.memory_id, 'gone': gone.memory_id, 'listed': listed}, sys.stdout)\n")
        done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120,
                              cwd=self.temp.name)
        self.assertEqual(done.returncode, 0, done.stderr)
        old = json.loads(done.stdout)
        self.assertEqual(old["version"], "0.4.4rc4")
        self.assertTrue(Path(old["module"]).resolve().is_relative_to(old_src.resolve()), old["module"])
        self.assertEqual(old["listed"][0], old["changed"], "v0.4.4 lists its last change first")
        # This version again (an upgrade): the index is still there and agrees with a full read.
        self.assertIn(INDEX, indexes(self.database))
        store = SQLiteMemoryStore(self.database)
        listed = [r.memory_id for r in store.list_current(GENERAL, limit=500)]
        count = store.count_current(GENERAL)
        titles = {r.memory_id: r.title for r in store.list_current(GENERAL, limit=500)}
        store.close()
        self.assertEqual(listed, full_scan_order(self.database, GENERAL))
        self.assertEqual(listed, old["listed"], "the same list in both versions")
        self.assertEqual(count, len(kept))  # one added, one retracted
        self.assertEqual(titles[old["added"]], "Added by v0.4.4")
        self.assertEqual(titles[old["changed"]], "Changed by v0.4.4")
        self.assertNotIn(old["gone"], titles)
        with closing(sqlite3.connect(self.database)) as raw:
            self.assertEqual(raw.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(user_version(self.database), 1)

    def export_tag_src(self) -> Path:
        """The tag's ``src`` folder, from git (skipped where the tag is not fetched, as in a shallow CI clone)."""
        known = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--verify", "--quiet", f"{ROLLBACK_TAG}^{{commit}}"],
                               capture_output=True, text=True, timeout=30)
        if known.returncode:
            self.skipTest(f"{ROLLBACK_TAG} is not in this clone")
        archive = Path(self.temp.name) / "v044.tar"
        subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar", "-o", str(archive), ROLLBACK_TAG, "src"],
                       check=True, timeout=60)
        target = Path(self.temp.name) / "v044"
        with tarfile.open(archive) as bundle:
            bundle.extractall(target, filter="data")
        return target / "src"


if __name__ == "__main__":
    unittest.main()
