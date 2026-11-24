# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Forced-kill recovery (night run 2026-11-19, item 6). Synthetic data only, in temporary folders.

A child Python process runs one operation (import, merge, backup, backup pruning, forget completely) on its own
copy of a data folder and is hard-killed (``Popen.kill`` = TerminateProcess on Windows) at a random moment or at
a hook point (a store or control method patched inside the child to stop right after or before a call). The
parent then checks, without the child:

1. ``PRAGMA integrity_check`` is ``ok`` on memories.sqlite3 and control.sqlite3,
2. nothing was lost and the operation's own unit is all or nothing (see each scenario),
3. the app's startup path works: open the service, run the inbox pass (it finishes waiting clean-ups), search.

Kills per operation: a few by default; ``BIO_CE_NIGHT_KILLS=<n>`` gives each random-delay scenario ``n`` kills
(the long run). ``BIO_CE_NIGHT_KILLS_REPORT=<file>`` appends one JSON line per scenario with the counts.

Hard checks (integrity, loss, startup) fail the test. Known cross-file windows (the memory file and the control
file are two databases, each committed on its own) are counted, not failed, in the random runs; each one has a
deterministic repro below marked ``expectedFailure`` (``# NIGHT 2026-11-19 ... REPRO``).
"""

from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import queue
import random
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import MemoryNotFoundError, MemoryScope, SourceProvenance
from bio_ce.curation import CurationService, kept_scope
from bio_ce.desktop import DesktopMemoryService
from bio_ce.importer import ImportPlanner, parse_text
from bio_ce.inbox import inbox_scope
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.storage.backup import PAIR_MATCHED, automatic_backups, check_pair, validate_database
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

from tests import sandbox


REPO = Path(__file__).resolve().parents[2]
GENERAL = MemoryScope("bio-ce-personal", "default")
GENERAL_INBOX = inbox_scope(GENERAL)
USER = SourceProvenance("user-entered", "night-kill-test")
HOST = SourceProvenance("ai-host-auto-memory", "codex:night", {"host": "codex", "stage": "inbox"})
IMPORT_ENTRIES = 1000
LONG = int(os.environ.get("BIO_CE_NIGHT_KILLS", "0") or 0)
RANDOM_KILLS = LONG if LONG > 0 else 1
WORDS = ("amber", "basil", "cedar", "delta", "ember", "fjord", "garnet", "harbor", "indigo", "juniper", "kestrel",
         "lagoon", "maple", "nectar", "onyx", "pepper", "quartz", "raven", "saffron", "tundra", "umber", "violet",
         "willow", "xenon", "yarrow", "zephyr")

# The child: guards the real user locations like tests/sandbox.py, refuses a data folder outside this test's
# sandbox, applies an optional hook, prints START right before the operation, and blocks at the hook.
CHILD = r'''
import builtins, io, json, os, shutil, sqlite3, sys, time
from pathlib import Path
from tests import sandbox
sandbox.REAL.update(sandbox.real_locations())
sandbox._protected = tuple(sandbox._norm(root) for root in sandbox.protected_roots())
sandbox._originals.update(open=builtins.open, io_open=io.open, connect=sqlite3.connect, replace=os.replace,
                          rename=os.rename, remove=os.remove, unlink=os.unlink, rmdir=os.rmdir, mkdir=os.mkdir,
                          rmtree=shutil.rmtree)
builtins.open = sandbox._guard("open"); io.open = sandbox._guard("io_open"); sqlite3.connect = sandbox._guard("connect")
os.replace = sandbox._guard("replace", 0, also=1); os.rename = sandbox._guard("rename", 0, also=1)
os.remove = sandbox._guard("remove"); os.unlink = sandbox._guard("unlink"); os.rmdir = sandbox._guard("rmdir")
os.mkdir = sandbox._guard("mkdir"); shutil.rmtree = sandbox._guard("rmtree")
args = json.loads(sys.argv[1])
db = Path(args["db"]).resolve()
box = os.path.normcase(os.path.abspath(os.environ["BIO_CE_NIGHT_SANDBOX"]))
if sandbox.is_protected(db) or not os.path.normcase(str(db)).startswith(box + os.sep):
    sys.stdout.write("REFUSED\n"); sys.stdout.flush(); os._exit(4)

def say(text):
    sys.stdout.write(text + "\n"); sys.stdout.flush()

def hook(spec):
    target, name, when, nth = spec
    module_name, _, owner_name = target.partition(":")
    module = __import__(module_name, fromlist=["x"])
    owner = getattr(module, owner_name) if owner_name else module
    original = getattr(owner, name)
    count = [0]
    def wrapper(*a, **k):
        count[0] += 1
        if when == "before" and count[0] == nth:
            say("AT " + name); time.sleep(600)
        result = original(*a, **k)
        if when == "after" and count[0] == nth:
            say("AT " + name); time.sleep(600)
        return result
    setattr(owner, name, wrapper)

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.desktop import DesktopMemoryService
from bio_ce.spaces import PERSONAL_SPACE
if args.get("hook"):
    hook(args["hook"])
service = DesktopMemoryService(db)
control = ControlStore(control_database_for(db))
spaces = (*control.spaces(), PERSONAL_SPACE)
op = args["op"]
if op == "import":
    from bio_ce.importer import ImportPlanner, parse_text
    text = Path(args["text_file"]).read_text(encoding="utf-8")
    preview = ImportPlanner(service._store, spaces).preview(parse_text(text), source="chatgpt",
                                                            destination="personal")
    say("START"); service.import_service(control, spaces).commit(preview)
elif op == "merge":
    curation = service.curation(control, spaces)
    ids = [s.proposal_id for s in curation.suggestions() if s.action == "merge"]
    say("START"); curation.approve_many(ids)
elif op == "backup":
    say("START")
    for _ in range(3):
        service.automatic_backup("before-move", control=control)
elif op == "prune":
    say("START"); service._prune_automatic_backups(db.parent / "backups", control, protect=())
elif op == "forget":
    targets = args["targets"]
    say("START")
    for memory_id in targets:
        service.forget(service.read(memory_id), control=control)
say("DONE")
service.close(); control.close()
'''


def _integrity(path: Path) -> str:
    with closing(sqlite3.connect(path)) as connection:
        return ";".join(str(row[0]) for row in connection.execute("PRAGMA integrity_check").fetchall())


def _all(store: SQLiteMemoryStore, scope: MemoryScope) -> list:
    found = []
    while True:
        page = store.list_current(scope, limit=500, offset=len(found))
        found.extend(page)
        if len(page) < 500:
            return found


def _report(name: str, data: dict) -> None:
    print(f"\n[night-kill] {name}: {json.dumps(data, sort_keys=True)}")
    target = os.environ.get("BIO_CE_NIGHT_KILLS_REPORT")
    if target:
        with open(target, "a", encoding="utf-8") as stream:
            stream.write(json.dumps({"scenario": name, **data}, sort_keys=True) + "\n")


class _KillHarness(unittest.TestCase):
    """Builds a template data folder once per class; each kill runs on a fresh copy."""

    template: Path
    temp: tempfile.TemporaryDirectory

    @classmethod
    def setUpClass(cls) -> None:
        cls.temp = tempfile.TemporaryDirectory(prefix="bio-ce-kill-")
        cls.template = Path(cls.temp.name) / "template"
        database = cls.template / "data" / "memories.sqlite3"
        store = SQLiteMemoryStore(database)
        control = ControlStore(control_database_for(database))
        try:
            control.set_personal_enabled(True)
            cls.build(store, control, database)
            store.checkpoint()
            control.checkpoint()
        finally:
            store.close()
            control.close()
        for leftover in database.parent.glob("*-wal"):
            assert leftover.stat().st_size == 0, leftover
        cls.script = Path(cls.temp.name) / "kill_child.py"
        cls.script.write_text(CHILD, encoding="utf-8")
        cls.runs = 0

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temp.cleanup()

    @classmethod
    def build(cls, store: SQLiteMemoryStore, control: ControlStore, database: Path) -> None:
        raise NotImplementedError

    def fresh(self) -> Path:
        type(self).runs += 1
        folder = Path(self.temp.name) / f"run-{self.runs}"
        shutil.copytree(self.template, folder)
        return folder / "data" / "memories.sqlite3"

    def run_child(self, db: Path, op: str, *, hook=None, delay: float | None = None, wait_for: str | None = None,
                  extra: dict | None = None, timeout: float = 120.0) -> str:
        """Start the child, kill it at the hook (``wait_for`` = "AT name") or ``delay`` s after START.

        Returns what happened: "killed-at-hook", "killed-after-delay", or "finished" (it ended before the kill).
        """
        env = dict(os.environ)  # the sandboxed TEMP, LOCALAPPDATA, USERPROFILE, HOME, CODEX_HOME, CLAUDE_CONFIG_DIR
        env["PYTHONPATH"] = os.pathsep.join((str(REPO / "src"), str(REPO)))
        env["BIO_CE_NIGHT_SANDBOX"] = str(sandbox.ROOT or Path(self.temp.name))
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        payload = json.dumps({"db": str(db), "op": op, "hook": hook, **(extra or {})})
        process = subprocess.Popen([sys.executable, "-u", str(self.script), payload],
                                   cwd=str(db.parent.parent), env=env, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True, encoding="utf-8")
        lines: queue.Queue = queue.Queue()

        def pump(stream, tag):
            for line in stream:
                lines.put((tag, line.rstrip("\n")))
            lines.put((tag, None))

        readers = [threading.Thread(target=pump, args=(process.stdout, "out"), daemon=True),
                   threading.Thread(target=pump, args=(process.stderr, "err"), daemon=True)]
        for reader in readers:
            reader.start()
        errors: list[str] = []
        outcome = None
        deadline = time.monotonic() + timeout
        try:
            target = wait_for or "START"
            while outcome is None:
                try:
                    tag, line = lines.get(timeout=max(0.1, deadline - time.monotonic()))
                except queue.Empty:
                    self.fail(f"the child did not reach {target} in {timeout} s: {errors[-5:]}")
                if tag == "err":
                    if line is not None:
                        errors.append(line)
                    continue
                if line is None:
                    process.wait(timeout=30)
                    self.assertEqual(process.returncode, 0, f"child failed: {errors[-10:]}")
                    outcome = "finished"
                elif line == "REFUSED":
                    self.fail("the child refused a data folder outside the sandbox")
                elif line == "DONE":
                    outcome = "finished"
                elif line == target:
                    if delay is not None:
                        time.sleep(delay)
                    if process.poll() is None:
                        process.kill()  # TerminateProcess: no finally blocks, no atexit, no SQLite close
                        outcome = "killed-at-hook" if wait_for else "killed-after-delay"
                    else:
                        outcome = "finished"
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=30)
            for reader in readers:
                reader.join(timeout=5)
        return outcome

    # The checks shared by every scenario --------------------------------------------------------------------

    def integrity(self, db: Path) -> dict:
        found = {"memories": _integrity(db), "control": _integrity(control_database_for(db))}
        self.assertEqual(found, {"memories": "ok", "control": "ok"})
        return found

    def startup(self, db: Path, probe: str) -> tuple[DesktopMemoryService, ControlStore]:
        """The app's own startup path: the service, the control file, the inbox pass, then a search."""
        service = DesktopMemoryService(db)
        control = ControlStore(control_database_for(db))
        try:
            service.run_inbox_expiry(control)
            service.search(probe, limit=5)
            service.count()
        except Exception:
            service.close()
            control.close()
            raise
        self.addCleanup(service.close)
        self.addCleanup(control.close)
        return service, control


# Import --------------------------------------------------------------------------------------------------------

def _made_up_words(seed: int, count: int) -> list[str]:
    rng = random.Random(seed)
    return ["".join(rng.choice("bcdfghjklmnpqrstvwz") + rng.choice("aeiou") for _ in range(3)) for _ in range(count)]


def _import_text(count: int = IMPORT_ENTRIES) -> str:
    # Each entry has words of its own: entries that only differ by a number look like repeats to the preview
    # (a re-import after 300 of 1,000 "fact N" entries marks all 1,000 as already there).
    words = _made_up_words(61, count * 6)
    return "\n".join(f"[2025-{(n % 12) + 1:02d}-{(n % 28) + 1:02d}] - " + " ".join(words[n * 6:n * 6 + 6]) + "."
                     for n in range(count))


class ImportKillTests(_KillHarness):
    """Unit: a chunk of 100 entries. Each chunk is one transaction in memories.sqlite3, then its ids are recorded
    in the batch row in control.sqlite3 (a second transaction in another file). A batch stays "partial" until the
    end; the product's recovery is a retry with the same batch id (saved entries are skipped) or an undo (removes
    what the batch row names). So all or nothing means: the inbox items carrying the batch id are exactly the ones
    the batch row names, and a retry ends with each entry once."""

    @classmethod
    def build(cls, store, control, database) -> None:
        store.add_many([(PERSONAL_SPACE.curated, f"Existing {n}", f"An existing personal memory {n} about "
                         f"{WORDS[n % 26]} that must survive.", USER) for n in range(50)])

    def text_file(self) -> dict:
        """The import file (too long for a command line), beside the run folders."""
        path = Path(self.temp.name) / "night-import.txt"
        if not path.exists():
            path.write_text(_import_text(), encoding="utf-8")
        return {"text_file": str(path)}

    def check(self, db: Path) -> dict:
        self.integrity(db)
        service, control = self.startup(db, "night import")
        store = service._store
        # Rule change, v0.5 V4c (BIO_CE_V05_MODEL.md §3): imported entries are memories of the space at once (they
        # were inbox items), so they sit beside the 50 that were there; the all-or-nothing check is the same.
        def imported_now():
            return [r for r in _all(store, PERSONAL_SPACE.curated) if r.source.metadata.get("batch_id")]

        existing = [r for r in _all(store, PERSONAL_SPACE.curated) if not r.source.metadata.get("batch_id")]
        self.assertEqual(len(existing), 50)  # nothing that was there is lost
        self.assertEqual(_all(store, PERSONAL_SPACE.inbox), [])
        inbox = imported_now()
        batches = control.import_batches()
        self.assertLessEqual(len(batches), 1)
        if not batches:
            self.assertEqual(inbox, [])  # killed before the batch row: nothing written
            return {"saved": 0, "recorded": 0, "orphans": 0, "status": None, "duplicates_after_retry": 0}
        (batch,) = batches
        recorded = {memory_id for _key, memory_id in batch["memory_ids"]}
        carrying = {r.memory_id for r in inbox if r.source.metadata.get("batch_id") == batch["batch_id"]}
        self.assertEqual(len(inbox), len(carrying))
        self.assertTrue(recorded <= carrying, "the batch names an entry that is not there")
        self.assertEqual(len(recorded) % 100, 0)  # whole chunks only (1,000 entries = 10 chunks)
        orphans = len(carrying - recorded)  # items an undo of this batch would not remove
        # After a restart the app's preview (needed for a retry with the batch id) is gone: the user imports the
        # file again. A new preview skips what is already in the inbox; afterwards every entry is there once.
        spaces = (*control.spaces(), PERSONAL_SPACE)
        preview = ImportPlanner(store, spaces).preview(parse_text(_import_text()), source="chatgpt",
                                                       destination="personal")
        if preview.selected():
            service.import_service(control, spaces).commit(preview)
        contents = [r.content for r in imported_now()]
        duplicates = len(contents) - len(set(contents))
        self.assertEqual((len(set(contents)), duplicates), (IMPORT_ENTRIES, 0))
        self.integrity(db)
        return {"saved": len(carrying), "recorded": len(recorded), "orphans": orphans, "status": batch["status"],
                "duplicates_after_retry": duplicates}

    def scenario(self, name: str, runs: list[dict]) -> None:
        tally = {"kills": 0, "finished": 0, "orphans_seen": 0, "duplicates_after_retry": 0, "points": set()}
        for spec in runs:
            db = self.fresh()
            outcome = self.run_child(db, "import", extra=self.text_file(), **spec)
            result = self.check(db)
            tally["kills" if outcome.startswith("killed") else "finished"] += 1
            tally["points"].add(spec.get("wait_for") or f"random<{spec.get('delay', 0):.1f}s")
            tally["orphans_seen"] += bool(result["orphans"])
            tally["duplicates_after_retry"] += bool(result.get("duplicates_after_retry"))
        tally["points"] = sorted(tally["points"])
        _report(name, tally)
        return tally

    def test_kill_at_random_moments_during_an_import(self):
        rng = random.Random(6)
        self.scenario("import_random", [{"delay": rng.uniform(0.0, 1.5)} for _ in range(RANDOM_KILLS)])

    def test_kill_right_after_the_batch_row_is_updated_is_all_or_nothing(self):
        hook = ("bio_ce.control_store:ControlStore", "update_import_batch", "after", 3)
        tally = self.scenario("import_after_batch_update", [{"hook": hook, "wait_for": "AT update_import_batch"}])
        self.assertEqual((tally["orphans_seen"], tally["duplicates_after_retry"]), (0, 0))

    # NIGHT 2026-11-19 DATA LOSS REPRO: not a loss, a half-written import. A kill after a chunk is committed in
    # memories.sqlite3 and before its ids reach the batch row in control.sqlite3 leaves 100 inbox items that carry
    # the batch id but that the batch row does not name: "Undo import" removes the rest and leaves these 100.
    # DAY 2026-11-19 item B: fixed (ImportService._reconciled finds them by the batch id in their source);
    # expectedFailure removed.
    def test_kill_between_a_chunk_and_its_batch_row_leaves_unnamed_items(self):
        db = self.fresh()
        hook = ("bio_ce.storage.sqlite_store:SQLiteMemoryStore", "add_many", "after", 2)
        self.assertEqual(self.run_child(db, "import", hook=hook, wait_for="AT add_many",
                                        extra=self.text_file()), "killed-at-hook")
        self.integrity(db)
        service, control = self.startup(db, "night import")
        (batch,) = control.import_batches()
        service.import_service(control, (*control.spaces(), PERSONAL_SPACE)).undo(batch["batch_id"])
        left = [r for r in _all(service._store, PERSONAL_SPACE.inbox)
                if r.source.metadata.get("batch_id") == batch["batch_id"]]
        _report("import_between_chunk_and_batch_row", {"left_after_undo": len(left),
                                                        "recorded": len(batch["memory_ids"])})
        self.assertEqual(len(left), 0)  # fails: 100 (the second chunk) stay after the undo


# Merge ---------------------------------------------------------------------------------------------------------

MERGE_GROUPS = 40


class MergeKillTests(_KillHarness):
    """Unit: one suggestion. approve() revises the newest item (memories transaction 1), moves the others to the
    inbox's kept area (transaction 2), then marks the suggestion approved (control file). Undo needs the mark.
    All or nothing: a suggestion is either approved with its result and kept items, or not approved with every
    item in the inbox as it was. Never lost: every item's text is still in BIO CE (current or in History)."""

    @classmethod
    def build(cls, store, control, database) -> None:
        rng = random.Random(40)

        def word() -> str:  # a made-up word, so no two groups share vocabulary
            return "".join(rng.choice("bcdfghjklmnpqrstvwz") + rng.choice("aeiou") for _ in range(3))

        for group in range(MERGE_GROUPS):
            vocabulary = [word() for _ in range(10)]
            base = " ".join(vocabulary[:8])
            for extra in ("", " " + vocabulary[8], " " + vocabulary[9]):
                revision = store.add(GENERAL_INBOX, title=vocabulary[0].title(), content=base + extra + ".",
                                     source=HOST)
                control.inbox_seen(revision.memory_id)
        spaces = (*control.spaces(), PERSONAL_SPACE)
        CurationService(store, control, spaces).find()
        merges = [s for s in CurationService(store, control, spaces).suggestions() if s.action == "merge"]
        assert len(merges) >= MERGE_GROUPS // 2, len(merges)
        store_items = {s.proposal_id: list(s.items) for s in merges}
        (database.parent / "night-merge.json").write_text(json.dumps(store_items), encoding="utf-8")

    def check(self, db: Path) -> dict:
        self.integrity(db)
        plan = {int(k): v for k, v in json.loads((db.parent / "night-merge.json").read_text("utf-8")).items()}
        # The suggestion status as the kill left it, before startup marks anything stale.
        before = ControlStore(control_database_for(db))
        try:
            status = {pid: before.curation_proposal(pid)["status"] for pid in plan}
        finally:
            before.close()
        service, control = self.startup(db, "night team")
        store = service._store
        aside = kept_scope(GENERAL_INBOX)
        half = []
        for pid, items in plan.items():
            where = {}
            for memory_id, revision_id in items:
                for scope in (GENERAL_INBOX, aside):
                    try:
                        where[memory_id] = (scope, store.read(scope, memory_id))
                        break
                    except MemoryNotFoundError:
                        continue
                self.assertIn(memory_id, where, f"suggestion {pid}: an item is gone")  # never lost
                scope, _current = where[memory_id]
                self.assertIn(revision_id, {r.revision_id for r in store.history(scope, memory_id)})
            untouched = all(where[m][0] == GENERAL_INBOX and where[m][1].revision_id == r for m, r in items)
            marked = [m for m, _r in items if where[m][1].source.metadata.get("suggestion") == pid]
            approved = (status[pid] == "approved" and len(marked) == 1 and where[marked[0]][0] == GENERAL_INBOX
                        and all(where[m][0] == aside for m, _r in items if m != marked[0]))
            if not (untouched or approved):
                half.append({"proposal": pid, "status": status[pid], "marked": len(marked),
                             "aside": sum(where[m][0] == aside for m, _r in items)})
        self.integrity(db)
        return {"approved": sum(s == "approved" for s in status.values()), "half": half}

    def scenario(self, name: str, runs: list[dict]) -> dict:
        tally = {"kills": 0, "finished": 0, "half_written": 0, "points": set()}
        for spec in runs:
            db = self.fresh()
            outcome = self.run_child(db, "merge", **spec)
            result = self.check(db)
            tally["kills" if outcome.startswith("killed") else "finished"] += 1
            tally["points"].add(spec.get("wait_for") or f"random<{spec.get('delay', 0):.1f}s")
            tally["half_written"] += len(result["half"])
        tally["points"] = sorted(tally["points"])
        _report(name, tally)
        return tally

    def test_kill_at_random_moments_during_merges(self):
        rng = random.Random(7)
        self.scenario("merge_random", [{"delay": rng.uniform(0.0, 1.5)} for _ in range(RANDOM_KILLS)])

    def test_kill_after_a_suggestion_is_marked_approved_is_all_or_nothing(self):
        hook = ("bio_ce.control_store:ControlStore", "set_curation_proposal_status", "after", 2)
        tally = self.scenario("merge_after_status", [{"hook": hook, "wait_for": "AT set_curation_proposal_status"}])
        self.assertEqual(tally["half_written"], 0)

    # NIGHT 2026-11-19 DATA LOSS REPRO: not a loss, a half-written merge. A kill after the newest item is revised
    # to the merged text and before the others move aside (or before the suggestion is marked approved) leaves the
    # suggestion unapproved: startup marks it stale, so it can't be undone, while the merge is half applied (the
    # merged text and the originals side by side in the inbox, or the originals aside with no undo).
    # DAY 2026-11-19 item B: fixed (approve's revise and move are one memories transaction, store.together(); a
    # result left without its status is marked approved by mark_stale); expectedFailure removed.
    def test_kill_inside_an_approval_leaves_a_half_merge(self):
        found = []
        for name in ("revise", "move"):
            db = self.fresh()
            hook = ("bio_ce.storage.sqlite_store:SQLiteMemoryStore", name, "after", 1)
            self.assertEqual(self.run_child(db, "merge", hook=hook, wait_for=f"AT {name}"), "killed-at-hook")
            found.extend(self.check(db)["half"])
        _report("merge_inside_approval", {"half": found})
        self.assertEqual(found, [])


# Backup and pruning --------------------------------------------------------------------------------------------

def _filler(store: SQLiteMemoryStore, count: int) -> None:
    store.add_many([(GENERAL, f"Bulk {n}", f"Bulk night memory {n} " + " ".join(WORDS[(n + k) % 26]
                     for k in range(120)), USER) for n in range(count)])


def _classify(folder: Path) -> dict:
    found = {"matched": 0, "pair_missing_or_mismatch": 0, "unreadable": 0}
    for path in automatic_backups(folder):
        try:
            validate_database(path, standalone=True)
        except Exception:  # noqa: BLE001
            found["unreadable"] += 1
            continue
        found["matched" if check_pair(path)[0] == PAIR_MATCHED else "pair_missing_or_mismatch"] += 1
    found["temporary_leftovers"] = len(list(folder.glob(".bio-ce-backup-*"))) if folder.is_dir() else 0
    return found


class BackupKillTests(_KillHarness):
    """Unit: one backup pair (X.sqlite3 + X.control.sqlite3). Both are written to temporary files and renamed into
    place, memory file first; create_backup says that if either can't be made, neither is kept. All or nothing:
    every automatic backup in the folder is a complete, openable, matched pair; the live data is unchanged."""

    @classmethod
    def build(cls, store, control, database) -> None:
        _filler(store, 3000)

    def check(self, db: Path) -> dict:
        self.integrity(db)
        service, _control = self.startup(db, "bulk night")
        self.assertEqual(service.count(), 3000)
        found = _classify(db.parent / "backups")
        for path in automatic_backups(db.parent / "backups"):
            if check_pair(path)[0] == PAIR_MATCHED:
                self.assertEqual(_integrity(path), "ok")
        self.assertEqual(found["unreadable"], 0, found)  # a renamed-in backup is always a whole file
        return found

    def scenario(self, name: str, runs: list[dict]) -> dict:
        tally = {"kills": 0, "finished": 0, "lone_memory_file": 0, "temporary_leftovers": 0, "points": set()}
        for spec in runs:
            db = self.fresh()
            outcome = self.run_child(db, "backup", **spec)
            found = self.check(db)
            tally["kills" if outcome.startswith("killed") else "finished"] += 1
            tally["points"].add(spec.get("wait_for") or f"random<{spec.get('delay', 0):.1f}s")
            tally["lone_memory_file"] += found["pair_missing_or_mismatch"]
            tally["temporary_leftovers"] += found["temporary_leftovers"]
        tally["points"] = sorted(tally["points"])
        _report(name, tally)
        return tally

    def test_kill_at_random_moments_during_backups(self):
        rng = random.Random(8)
        self.scenario("backup_random", [{"delay": rng.uniform(0.0, 2.0)} for _ in range(RANDOM_KILLS)])

    def test_kill_after_a_pair_is_placed_is_all_or_nothing(self):
        hook = ("bio_ce.storage.backup", "_place", "after", 2)
        tally = self.scenario("backup_after_pair", [{"hook": hook, "wait_for": "AT _place"}])
        self.assertEqual(tally["lone_memory_file"], 0)

    # NIGHT 2026-11-19 DATA LOSS REPRO: not a loss, half a backup. A kill after the memory file is renamed into
    # place and before its control file is leaves X.sqlite3 without X.control.sqlite3 in the backups folder, named
    # like a complete automatic backup (create_backup's cleanup of "half a backup" runs only on an exception).
    # DAY 2026-11-19 item B: fixed (the control file is placed first, the memory file last; a lone control file is
    # not listed as a backup and clean_backup_leftovers removes it); expectedFailure removed.
    def test_kill_between_the_two_files_of_a_pair_leaves_half_a_backup(self):
        db = self.fresh()
        hook = ("bio_ce.storage.backup", "_place", "after", 1)
        self.assertEqual(self.run_child(db, "backup", hook=hook, wait_for="AT _place"), "killed-at-hook")
        found = self.check(db)
        _report("backup_between_pair_files", found)
        self.assertEqual(found["pair_missing_or_mismatch"], 0, found)


AUTO_PAIRS = 8


class PruneKillTests(_KillHarness):
    """Unit: one old automatic pair, removed control file first, then the memory file; each file is overwritten
    with zeros, flushed, then deleted. Must hold: a backup the user named, and the newest automatic pairs, are
    never touched; no live memory changes. Counted: an old automatic file left half-overwritten (a later prune
    removes it; restore refuses it because it fails validation)."""

    @classmethod
    def build(cls, store, control, database) -> None:
        _filler(store, 2000)
        control.set_auto_backup_keep(1)
        folder = database.parent / "backups"
        from bio_ce.storage.backup import create_backup
        for n in range(AUTO_PAIRS):
            create_backup(database, folder / f"auto-before-move-20260101-0000{n:02d}-000000.sqlite3",
                          control=control_database_for(database))
        for name in ("my-saved-backup.sqlite3", "auto-before-move-mine.sqlite3", "auto-mine-copy.sqlite3"):
            create_backup(database, folder / name, control=control_database_for(database))

    USER_NAMED = ("my-saved-backup.sqlite3", "auto-before-move-mine.sqlite3", "auto-mine-copy.sqlite3")

    def check(self, db: Path) -> dict:
        self.integrity(db)
        service, _control = self.startup(db, "bulk night")
        self.assertEqual(service.count(), 2000)
        folder = db.parent / "backups"
        for name in self.USER_NAMED:  # the user's own backups: untouched, whole, matched
            validate_database(folder / name, standalone=True)
            self.assertEqual(check_pair(folder / name)[0], PAIR_MATCHED, name)
        newest = folder / f"auto-before-move-20260101-0000{AUTO_PAIRS - 1:02d}-000000.sqlite3"
        validate_database(newest, standalone=True)
        self.assertEqual(check_pair(newest)[0], PAIR_MATCHED)
        return _classify(folder)

    def scenario(self, name: str, runs: list[dict]) -> dict:
        tally = {"kills": 0, "finished": 0, "half_overwritten": 0, "pair_gone_memory_left": 0, "points": set()}
        for spec in runs:
            db = self.fresh()
            outcome = self.run_child(db, "prune", **spec)
            found = self.check(db)
            tally["kills" if outcome.startswith("killed") else "finished"] += 1
            tally["points"].add(spec.get("wait_for") or f"random<{spec.get('delay', 0):.2f}s")
            tally["half_overwritten"] += found["unreadable"]
            tally["pair_gone_memory_left"] += found["pair_missing_or_mismatch"]
        tally["points"] = sorted(tally["points"])
        _report(name, tally)
        return tally

    def test_kill_at_random_moments_during_pruning(self):
        rng = random.Random(9)
        self.scenario("prune_random", [{"delay": rng.uniform(0.0, 0.3)} for _ in range(RANDOM_KILLS)])

    def test_kill_before_and_after_a_file_is_deleted(self):
        runs = [{"hook": ("bio_ce.storage.backup", "_unlink", when, nth), "wait_for": "AT _unlink"}
                for when, nth in (("before", 1), ("after", 1), ("before", 2), ("after", 2), ("after", 5))]
        runs.append({"hook": ("os", "fsync", "after", 2), "wait_for": "AT fsync"})
        self.scenario("prune_hooks", runs)


# Forget completely ---------------------------------------------------------------------------------------------

FORGET_TARGETS = 30


class ForgetKillTests(_KillHarness):
    """Unit: one memory. forget_memory erases the kept inbox items, clears the control file's text about it,
    records a clean-up item, then erases the memory with every revision and search row in one transaction;
    startup (the inbox pass) finishes a recorded clean-up. All or nothing after startup: each target is either
    still a whole memory (current revision and full history) or gone from every table; other memories unchanged."""

    @classmethod
    def build(cls, store, control, database) -> None:
        _filler(store, 1500)
        targets = []
        for n in range(FORGET_TARGETS):
            first = store.add(GENERAL, title=f"Forget {n}", content=f"Forget night target {n} {WORDS[n % 26]}.",
                              source=USER)
            second = store.revise(GENERAL, first.memory_id, expected_revision_id=first.revision_id,
                                  title=f"Forget {n}", content=f"Forget night target {n} {WORDS[n % 26]} again.",
                                  source=USER)
            targets.append((second.memory_id, second.revision_id))
        (database.parent / "night-forget.json").write_text(json.dumps(targets), encoding="utf-8")

    def check(self, db: Path) -> dict:
        self.integrity(db)
        targets = json.loads((db.parent / "night-forget.json").read_text("utf-8"))
        service, control = self.startup(db, "bulk night")
        store = service._store
        gone = whole = 0
        with closing(sqlite3.connect(db)) as raw:
            for memory_id, revision_id in targets:
                rows = [raw.execute(f"SELECT COUNT(*) FROM {table} WHERE memory_id = ?", (memory_id,)).fetchone()[0]
                        for table in ("memories", "revisions", "memory_fts")]
                if rows == [0, 0, 0]:
                    gone += 1
                    continue
                current = store.read(GENERAL, memory_id)  # raises if half erased
                self.assertEqual(current.revision_id, revision_id)
                self.assertEqual(len(store.history(GENERAL, memory_id)), 2)
                whole += 1
            rows = raw.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        self.assertEqual(rows, 1500 + whole)  # no other memory is touched
        self.assertEqual(store.count_current(GENERAL), 1500 + whole)
        waiting = control.curation_items(statuses=("cleanup_pending",))
        self.integrity(db)
        return {"gone": gone, "whole": whole, "cleanups_waiting": len(waiting)}

    def scenario(self, name: str, runs: list[dict]) -> dict:
        tally = {"kills": 0, "finished": 0, "forgotten": 0, "cleanups_waiting": 0, "points": set()}
        targets = json.loads((self.template / "data" / "night-forget.json").read_text("utf-8"))
        for spec in runs:
            db = self.fresh()
            outcome = self.run_child(db, "forget", extra={"targets": [m for m, _r in targets]}, **spec)
            found = self.check(db)
            tally["kills" if outcome.startswith("killed") else "finished"] += 1
            tally["points"].add(spec.get("wait_for") or f"random<{spec.get('delay', 0):.1f}s")
            tally["forgotten"] += found["gone"]
            tally["cleanups_waiting"] += found["cleanups_waiting"]
        tally["points"] = sorted(tally["points"])
        _report(name, tally)
        return tally

    def test_kill_at_random_moments_while_forgetting(self):
        rng = random.Random(10)
        self.scenario("forget_random", [{"delay": rng.uniform(0.0, 2.0)} for _ in range(RANDOM_KILLS)])

    def test_kill_at_each_step_of_a_forget(self):
        runs = [{"hook": ("bio_ce.control_store:ControlStore", name, "after", 3), "wait_for": f"AT {name}"}
                for name in ("forget_reviews", "forget_memories", "open_discard")]
        runs.append({"hook": ("bio_ce.storage.sqlite_store:SQLiteMemoryStore", "erase", "after", 3),
                     "wait_for": "AT erase"})
        runs.append({"hook": ("bio_ce.storage.sqlite_store:SQLiteMemoryStore", "erase", "before", 3),
                     "wait_for": "AT erase"})
        self.scenario("forget_hooks", runs)


if __name__ == "__main__":
    unittest.main()
