# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Design R2 stage C4 (owner 2026-11-21, 2-A): capture candidates are kept in control.sqlite3, judged, approved once.

- the table is added at the same user_version; the published v0.4.4-rc4 opens the file, and this version opens it
  again with every candidate there (rollback, then upgrade again);
- the quick check's "already there" is a duplicate with no text and ``judged_by_quick``; the same sentence is never a
  second candidate (also after it was rejected); 10 a day come up, the rest wait; 14 days and they expire, emptied;
- approving writes one memory whose source names the candidate and says who judged; twice, side by side in two
  processes, or again after a crash between the memory and the mark: still one memory;
- an update of a memory changed since the card was shown, or a text with a secret, changes nothing;
- a decided candidate's text is gone from the control file and its log (byte search), and a backup's control copy
  has no candidate text (§11.4); nothing touches the memories file before an approval.
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from bio_ce.capture.judge import NEW, USER, Judgement
from bio_ce.capture.match import EXISTS, UPDATE
from bio_ce.capture.service import APPROVED_SOURCE_TYPE, DAILY_LIMIT, CaptureError, CaptureService
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import SourceProvenance
from bio_ce.storage.backup import create_backup, pair_path
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

ROOT = Path(__file__).resolve().parents[2]
TAG = "v0.4.4-rc4"
USER_SOURCE = SourceProvenance("user-entered", "test")
T0 = datetime(2026, 12, 2, 9, 0, tzinfo=timezone.utc)
MARK = "zebra-marker-capture-7731"


class _Fixture(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="bio-ce-capture-")
        self.database = Path(self.temp.name) / "data" / "memories.sqlite3"
        self.store = SQLiteMemoryStore(self.database)
        self.control = ControlStore(control_database_for(self.database))
        self.space = self.control.spaces()[0]
        self.tea = self.store.add(self.space.curated, title="Tea", content="The user drinks barley tea every morning.",
                                  source=USER_SOURCE)
        self.service = CaptureService(self.store, self.control, self.control.spaces())

    def tearDown(self) -> None:
        self.store.close()
        self.control.close()
        self.temp.cleanup()

    def submit(self, content: str, *, title: str = "", when: datetime = T0, **options):
        return self.service.submit(self.space, title=title, content=content, rule_id="R4", host="claude-code",
                                   quote=options.pop("quote", content), now=when, **options)

    def memories(self) -> list:
        return list(self.store.list_current(self.space.curated, limit=500))

    def rows(self) -> str:
        digest = hashlib.sha256()
        with closing(sqlite3.connect(f"file:{self.database.as_posix()}?mode=ro", uri=True)) as db:
            for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE "
                                      "'sqlite_%' ORDER BY name").fetchall():
                for row in sorted(repr(row) for row in db.execute(f'SELECT * FROM "{name}"')):
                    digest.update(f"{name}:{row}".encode())
        return digest.hexdigest()

class CaptureCandidateTests(_Fixture):
    # Keeping -----------------------------------------------------------------------------------------------

    def test_the_table_is_added_at_the_same_user_version(self):
        with closing(sqlite3.connect(self.control.path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)
            columns = [row[1] for row in db.execute("PRAGMA table_info(capture_candidates)")]
        self.assertEqual(columns[:3], ["candidate_id", "created_at", "host"])
        self.assertIn("result_revision_id", columns)

    def test_already_there_is_a_duplicate_without_text_judged_by_quick(self):
        candidate = self.submit("The user drinks barley tea", quote=f"barley tea {MARK}")
        self.assertEqual(candidate.status, "duplicate")
        self.assertEqual((candidate.title, candidate.content, candidate.quote), ("", "", ""))
        self.assertIn("judged_by_quick", candidate.flags)
        self.assertEqual(candidate.related_memory_id, self.tea.memory_id)

    def test_a_card_candidate_waits_with_its_related_memory(self):
        candidate = self.submit("Every morning the user has a cup of barley tea before work.")
        self.assertEqual(candidate.status, "pending")
        self.assertEqual(candidate.related_memory_id, self.tea.memory_id)
        self.assertTrue(candidate.content)
        self.assertEqual(candidate.expires_at[:10], (T0 + timedelta(days=14)).date().isoformat())

    def test_the_same_sentence_is_never_a_second_candidate_even_after_a_rejection(self):
        first = self.submit("The user deploys on Fridays only.")
        self.assertIsNone(self.submit("The user deploys on Fridays only."))
        self.assertIsNone(self.submit("the user  DEPLOYS on fridays only."))  # the same once normalized
        self.assertTrue(self.service.reject(first.candidate_id))
        self.assertIsNone(self.submit("The user deploys on Fridays only."))
        self.assertEqual(self.control.capture_candidate(first.candidate_id).seen_count, 4)

    def test_ten_a_day_come_up_and_the_rest_wait_until_a_later_day(self):
        made = [self.submit(f"The user keeps project note number {index} in the wiki.") for index in range(13)]
        self.assertEqual([c.status for c in made], ["pending"] * DAILY_LIMIT + ["held"] * 3)
        self.assertEqual(self.service.promote(T0 + timedelta(hours=2)), 0, "today is full")
        self.assertEqual(self.service.promote(T0 + timedelta(days=1)), 3)
        self.assertEqual(len(self.control.capture_candidates(status="pending")), 13)

    def test_after_fourteen_days_a_candidate_expires_and_its_text_is_gone(self):
        candidate = self.submit(f"The user prefers metric units {MARK}.")
        self.assertEqual(self.service.expire(T0 + timedelta(days=13)), 0)
        self.assertEqual(self.service.expire(T0 + timedelta(days=14, minutes=1)), 1)
        expired = self.control.capture_candidate(candidate.candidate_id)
        self.assertEqual((expired.status, expired.content, expired.quote), ("expired", "", ""))
        self.assertIsNone(self.submit(f"The user prefers metric units {MARK}."), "never again")

    # Approving -----------------------------------------------------------------------------------------------

    def judge_new(self, candidate, **text) -> Judgement:
        return Judgement(NEW, USER, title=text.get("title", "Deploys"), content=text.get("content", candidate.content))

    def test_nothing_touches_the_memories_file_before_an_approval(self):
        before = self.rows()
        for index in range(5):
            self.submit(f"The user reviews pull request batch {index} on Mondays.")
        self.service.expire(T0 + timedelta(days=30))
        self.assertEqual(self.rows(), before)

    def test_approving_writes_one_memory_that_names_the_candidate_and_who_judged(self):
        candidate = self.submit("The user deploys on Fridays only.", quote="금요일에만 배포해")
        revision = self.service.approve(candidate.candidate_id, self.judge_new(candidate))
        self.assertEqual(revision.source.source_type, APPROVED_SOURCE_TYPE)
        self.assertEqual(revision.source.source_ref, f"capture:{candidate.candidate_id}")
        self.assertEqual(revision.source.metadata["judged_by"], "user")
        self.assertEqual(revision.source.metadata["judgement"], "new")
        self.assertEqual(revision.source.metadata["quote"], "금요일에만 배포해")
        decided = self.control.capture_candidate(candidate.candidate_id)
        self.assertEqual((decided.status, decided.content, decided.quote), ("approved", "", ""))
        self.assertEqual(decided.result_memory_id, revision.memory_id)
        self.assertIn("judged_by_user", decided.flags)

    def test_approving_twice_writes_one_memory(self):
        candidate = self.submit("The user deploys on Fridays only.")
        self.service.approve(candidate.candidate_id, self.judge_new(candidate))
        with self.assertRaises(CaptureError):
            self.service.approve(candidate.candidate_id, self.judge_new(candidate))
        self.assertFalse(self.service.reject(candidate.candidate_id), "a decided candidate is not open")
        self.assertEqual(len([m for m in self.memories() if m.title == "Deploys"]), 1)

    def test_a_crash_between_the_memory_and_the_mark_never_writes_it_twice(self):
        candidate = self.submit("The user deploys on Fridays only.")
        with patch.object(self.control, "decide_capture_candidate", side_effect=OSError("power cut")):
            with self.assertRaises(OSError):
                self.service.approve(candidate.candidate_id, self.judge_new(candidate))
        self.assertEqual(self.control.capture_candidate(candidate.candidate_id).status, "pending")
        self.assertEqual(len([m for m in self.memories() if m.title == "Deploys"]), 1, "the memory was written")
        self.service.approve(candidate.candidate_id, self.judge_new(candidate))
        self.assertEqual(len([m for m in self.memories() if m.title == "Deploys"]), 1, "not a second time")
        self.assertEqual(self.control.capture_candidate(candidate.candidate_id).status, "approved")

    def test_an_update_of_a_memory_changed_since_the_card_changes_nothing(self):
        candidate = self.submit("Every morning the user has a cup of barley tea before work.")
        judgement = Judgement(UPDATE, USER, self.tea.memory_id, self.tea.revision_id, title="Tea",
                              content="The user drinks barley tea every morning before work.")
        self.store.revise(self.space.curated, self.tea.memory_id, expected_revision_id=self.tea.revision_id,
                          title="Tea", content="The user drinks green tea every morning.", source=USER_SOURCE)
        with self.assertRaises(CaptureError):
            self.service.approve(candidate.candidate_id, judgement)
        self.assertEqual(self.store.read(self.space.curated, self.tea.memory_id).content,
                         "The user drinks green tea every morning.")
        self.assertEqual(self.control.capture_candidate(candidate.candidate_id).status, "pending")

    def test_an_update_keeps_the_earlier_version_in_history(self):
        candidate = self.submit("Every morning the user has a cup of barley tea before work.")
        revision = self.service.approve(candidate.candidate_id, Judgement(
            UPDATE, USER, self.tea.memory_id, self.tea.revision_id, title="Tea",
            content="The user drinks barley tea every morning before work."))
        self.assertEqual(revision.memory_id, self.tea.memory_id)
        self.assertEqual(len(self.store.history(self.space.curated, self.tea.memory_id)), 2)

    def test_already_there_by_the_user_writes_no_memory(self):
        candidate = self.submit("Every morning the user has a cup of barley tea before work.")
        before = self.rows()
        self.assertIsNone(self.service.approve(candidate.candidate_id, Judgement(
            EXISTS, USER, self.tea.memory_id, self.tea.revision_id)))
        self.assertEqual(self.rows(), before)
        decided = self.control.capture_candidate(candidate.candidate_id)
        self.assertEqual((decided.status, decided.content), ("duplicate", ""))
        self.assertIn("judged_by_user", decided.flags)

    def test_a_secret_in_the_edited_text_is_refused_and_nothing_is_written(self):
        candidate = self.submit("The user deploys on Fridays only.")
        before = self.rows()
        with self.assertRaises(CaptureError):
            self.service.approve(candidate.candidate_id, self.judge_new(
                candidate, content="The deploy key is ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"))
        self.assertEqual(self.rows(), before)
        self.assertEqual(self.control.capture_candidate(candidate.candidate_id).status, "pending")

    def test_a_decided_candidate_leaves_no_text_in_the_control_file_or_its_log(self):
        approved = self.submit(f"The user deploys on Fridays {MARK} only.", quote=f"quote {MARK}a")
        rejected = self.submit(f"The user writes in helix {MARK}b.")
        self.service.approve(approved.candidate_id, self.judge_new(approved, content="The user deploys on Fridays."))
        self.service.reject(rejected.candidate_id)
        self.control.checkpoint()
        for path in (self.control.path, self.control.path.with_name(self.control.path.name + "-wal")):
            if path.exists():
                self.assertNotIn(MARK.encode(), path.read_bytes(), path.name)

    def test_a_backup_control_copy_has_no_candidate_text(self):
        self.submit(f"The user keeps receipts in the blue folder {MARK}.")
        destination = Path(self.temp.name) / "backups" / "b.sqlite3"
        destination.parent.mkdir()
        create_backup(self.database, destination, control=self.control.path)
        copy = pair_path(destination)
        self.assertNotIn(MARK.encode(), copy.read_bytes())
        with closing(sqlite3.connect(copy)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM capture_candidates").fetchone()[0], 0)


WORKER = r"""
import sys
from pathlib import Path
from bio_ce.capture.judge import NEW, USER, Judgement
from bio_ce.capture.service import CaptureError, CaptureService
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
database, candidate = Path(sys.argv[1]), int(sys.argv[2])
store, control = SQLiteMemoryStore(database), ControlStore(control_database_for(database))
service = CaptureService(store, control, control.spaces())
try:
    service.approve(candidate, Judgement(NEW, USER, title="Deploys", content="The user deploys on Fridays only."))
    print("approved")
except CaptureError:
    print("refused")
"""


class CaptureApprovalSideBySideTests(_Fixture):
    def test_two_processes_approving_at_once_write_one_memory(self):
        for round_ in range(3):
            candidate = self.submit(f"The user deploys on Fridays only, round {round_}.")
            script = Path(self.temp.name) / "approve.py"
            script.write_text(WORKER, encoding="utf-8")
            workers = [subprocess.Popen([sys.executable, str(script), str(self.database), str(candidate.candidate_id)],
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(4)]
            results = []
            for worker in workers:
                out, err = worker.communicate(timeout=120)
                self.assertEqual(worker.returncode, 0, err)
                results.append(out.strip())
            self.assertEqual(sorted(results), ["approved", "refused", "refused", "refused"])
            made = [m for m in self.memories() if m.source.source_ref == f"capture:{candidate.candidate_id}"]
            self.assertEqual(len(made), 1)


class CaptureRollbackTests(_Fixture):
    def test_v044_opens_a_file_with_candidates_and_this_version_finds_them_again(self):
        known = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--verify", "--quiet", f"{TAG}^{{commit}}"],
                               capture_output=True, text=True, timeout=30)
        if known.returncode:
            self.skipTest(f"{TAG} is not in this clone")
        archive = Path(self.temp.name) / "old.tar"
        subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar", "-o", str(archive), TAG, "src"],
                       check=True, timeout=60)
        with tarfile.open(archive) as bundle:
            bundle.extractall(Path(self.temp.name) / "old", filter="data")
        pending = self.submit("Every morning the user has a cup of barley tea before work.")
        self.control.close()
        self.store.close()
        child = ("import sys\nfrom pathlib import Path\nsys.path.insert(0, sys.argv[1])\n"
                 "import bio_ce\nfrom bio_ce.control_store import ControlStore, control_database_for\n"
                 "from bio_ce.storage.sqlite_store import SQLiteMemoryStore\n"
                 "db = Path(sys.argv[2])\nstore = SQLiteMemoryStore(db)\ncontrol = ControlStore(control_database_for(db))\n"
                 "print(bio_ce.__version__, len(control.spaces()), store.count_current(control.spaces()[0].curated))\n"
                 "control.close(); store.close()\n")
        done = subprocess.run([sys.executable, "-c", child, str(Path(self.temp.name) / "old" / "src"),
                               str(self.database)], capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.split(), ["0.4.4rc4", "1", "1"])
        self.store = SQLiteMemoryStore(self.database)
        self.control = ControlStore(control_database_for(self.database))
        again = self.control.capture_candidate(pending.candidate_id)
        self.assertEqual((again.status, again.content), ("pending", pending.content))


if __name__ == "__main__":
    unittest.main()
