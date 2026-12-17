# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""D-172 (owner 2026-12-16, 1.1.1): two cut checkpoints in a row must not make BIO CE refuse its own healthy file.

Found 2026-12-15/16 (v1.0.0 and v1.1.0 too): a process is killed right after its checkpoint changed the file but
before it recorded the file's new state; the next process writes its "pending" record with the OLD recorded state as
"before" and is killed right after that; the next start then took the file for another file ("file-changed"),
although SQLite finds it whole, and the app's way out (move the -wal out) lost the last writes.

Fix (B): when a writable connection opens over frames and the recorded state is a "pending" one that the check
accepts now (the file changed after it, or is still the state before), the record is set to the file as it is,
under the checkpoint lock. Nothing else in the check changes.

Every process here is killed with os._exit at a point of the product's own record writing (the hooks are patched in
the child, the product code is not changed). Synthetic data in a scratch folder only.

1. The cut-twice sequence, for control.sqlite3 and memories.sqlite3: the next start opens, nothing is lost.
2. The same with real MCP servers: the third server's search finds every saved memory.
3.-6. The real risks are still refused after a cut checkpoint: another file copied over it, the same file changed in
   place, another file's -wal; an earlier version's -wal (no records) still opens.
8. Two processes x the record points (and the fix's own record): no swap, never refused; a swap, always refused.
"""

from __future__ import annotations

import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from bio_ce.storage import sidecars

PYTHON = getattr(sys, "_base_executable", sys.executable)
PYTHONPATH = os.pathsep.join(entry for entry in sys.path if entry)
_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)

A_POINTS = ("before-pending", "after-pending", "after-checkpoint", "during-after-record", "end")
B_POINTS = A_POINTS + ("during-adopt",)

CHILD = r'''
import json, os, sqlite3, sys
from pathlib import Path
from bio_ce.storage import sidecars

db, kind, role, point = Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
base_name = db.name + ".base.json"
flags = {"checkpoint": False, "adopting": False}

original_record = sidecars.Session._record_base
def record_base(self, *, pending=False, before=None, quick=False):
    if pending and point == "before-pending":
        os._exit(11)
    done = original_record(self, pending=pending, before=before, quick=quick)
    if pending and point == "after-pending":
        os._exit(12)
    return done
sidecars.Session._record_base = record_base

if point == "after-checkpoint":
    sidecars._AFTER_CHECKPOINT = lambda: os._exit(13)

original_checkpoint = sidecars.Session.checkpoint
def checkpoint(self, *args, **kwargs):
    flags["checkpoint"] = True
    try:
        return original_checkpoint(self, *args, **kwargs)
    finally:
        flags["checkpoint"] = False
sidecars.Session.checkpoint = checkpoint

adopt = getattr(sidecars.Session, "_adopt_cut_checkpoint", None)
if adopt is not None:
    def adopting(self, *args, **kwargs):
        flags["adopting"] = True
        try:
            return adopt(self, *args, **kwargs)
        finally:
            flags["adopting"] = False
    sidecars.Session._adopt_cut_checkpoint = adopting

original_write = sidecars._write_json
def write_json(path, data, *, durable=True):
    path = Path(path)
    cut = (point == "during-after-record" and flags["checkpoint"]) or (point == "during-adopt" and flags["adopting"])
    if path.name == base_name and not data.get("pending") and cut:
        # A kill in the middle of the record: its temporary file is written, the record is not replaced.
        path.with_name(f".{path.name}.cut.tmp").write_text(json.dumps(data), encoding="utf-8")
        os._exit(14 if point == "during-after-record" else 16)
    return original_write(path, data, durable=durable)
sidecars._write_json = write_json

if kind == "control":
    from bio_ce.control_store import ControlStore
    store = ControlStore(db)
    def write(tag):
        store.record(host="codex", connection_id=None, action="probe", outcome="noted", detail={"tag": tag})
else:
    from bio_ce.core.models import MemoryScope, SourceProvenance
    from bio_ce.storage.sqlite_store import SQLiteMemoryStore
    store = SQLiteMemoryStore(db)
    scope = MemoryScope("bio-ce-personal", "default")
    def write(tag):
        store.add(scope, title=f"note {tag}", content=f"The user said fact {tag}.",
                  source=SourceProvenance("user-entered", "t"))
for index in range(3):
    write(f"{role}{index}")
    print("WROTE", flush=True)
if len(sys.argv) > 5 and sys.argv[5] == "wait":
    # Its writable session stays open (as a long-lived server's) until the test lets it go on.
    print("READY", flush=True)
    sys.stdin.readline()
# Another connection (as another server's reader) keeps a snapshot from before the last write: the checkpoint folds
# in only what that snapshot allows, so the file changes and frames stay in the -wal.
reader = sqlite3.connect(str(db), timeout=0.1)
reader.execute("BEGIN")
reader.execute("SELECT count(*) FROM sqlite_master").fetchone()
write(f"{role}last")
print("WROTE", flush=True)
store._session.checkpoint(store._connection, "PASSIVE", wait=False)
os._exit(0)  # "end": killed after its checkpoint and record; the reader kept the last frames
'''


class _Scratch(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-d172-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.script = self.root / "child.py"
        self.script.write_text(CHILD, encoding="utf-8")

    def fresh(self, kind: str, name: str = "data") -> Path:
        """A new data folder each time (a folder left refused by one case must never be reused by another)."""
        from bio_ce.control_store import ControlStore, control_database_for
        from bio_ce.storage.sqlite_store import SQLiteMemoryStore

        self._made = getattr(self, "_made", 0) + 1
        data = self.root / f"{name}-{self._made:03d}"
        database = data / "memories.sqlite3"
        SQLiteMemoryStore(database).close()
        control = control_database_for(database)
        ControlStore(control).close()
        return database if kind == "memories" else control

    def child(self, path: Path, kind: str, role: str, point: str) -> int:
        """Run one writer; returns how many writes it committed before it was killed."""
        done = subprocess.run([PYTHON, str(self.script), str(path), kind, role, point], capture_output=True,
                              text=True, timeout=120, env=dict(os.environ, PYTHONPATH=PYTHONPATH),
                              creationflags=_FLAGS)
        self.assertNotIn("Traceback", done.stderr, done.stderr[-2000:])
        return done.stdout.count("WROTE")

    def open_child(self, path: Path, kind: str, role: str, point: str) -> subprocess.Popen:
        """A writer that opens its session, writes, and waits (session open) until ``go_on``."""
        process = subprocess.Popen([PYTHON, str(self.script), str(path), kind, role, point, "wait"],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   env=dict(os.environ, PYTHONPATH=PYTHONPATH), creationflags=_FLAGS)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        lines = []
        while True:
            line = process.stdout.readline()
            if not line or line.strip() == "READY":
                break
            lines.append(line)
        self.assertEqual(line.strip(), "READY", process.stderr.read()[-2000:] if not line else "")
        process._wrote = sum(1 for item in lines if item.strip() == "WROTE")  # type: ignore[attr-defined]
        return process

    def go_on(self, process: subprocess.Popen) -> int:
        out, err = process.communicate("go\n", timeout=120)
        self.assertNotIn("Traceback", err, err[-2000:])
        return process._wrote + out.count("WROTE")  # type: ignore[attr-defined]

    def cut_while_open(self, kind: str, a: str = "after-checkpoint", b: str = "after-pending") -> tuple[Path, int]:
        """B opens its writable session and writes first; A is cut (``a``) while B's session is open; then B is cut
        (``b``) in its own checkpoint."""
        path = self.fresh(kind)
        early = self.open_child(path, kind, "B", b)
        wrote = self.child(path, kind, "A", a)
        wrote += self.go_on(early)
        return path, wrote

    @staticmethod
    def verdict(path: Path) -> str:
        try:
            sidecars.check(path, writable=False)
            return "accepted"
        except sidecars.LeftoverSidecarsError as exc:
            return exc.reason

    @staticmethod
    def committed(path: Path, kind: str) -> int:
        """What SQLite itself finds (with the -wal), read from a copy so nothing beside the file changes."""
        with tempfile.TemporaryDirectory() as scratch:
            for item in path.parent.iterdir():
                if item.is_file() and item.name.startswith(path.name):
                    shutil.copy2(item, Path(scratch) / item.name)
            with closing(sqlite3.connect(str(Path(scratch) / path.name))) as connection:
                if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    return -1
                if kind == "memories":
                    return int(connection.execute("SELECT count(*) FROM memories WHERE memory_id IN "
                                                  "(SELECT memory_id FROM revisions WHERE title LIKE 'note %')")
                               .fetchone()[0])
                return int(connection.execute("SELECT count(*) FROM audit_log WHERE action = 'probe'").fetchone()[0])

    def cut_twice(self, kind: str) -> tuple[Path, int]:
        path = self.fresh(kind)
        wrote = self.child(path, kind, "A", "after-checkpoint")
        self.assertTrue(sidecars.has_frames(path), "the first cut must leave frames (else the test checks nothing)")
        wrote += self.child(path, kind, "B", "after-pending")
        self.assertTrue(sidecars.has_frames(path))
        return path, wrote


# 1. The cut-twice sequence -------------------------------------------------------------------------------------------

class CutTwiceTests(_Scratch):
    def test_two_cut_checkpoints_on_the_control_file_leave_it_openable_and_whole(self) -> None:
        path, wrote = self.cut_twice("control")
        self.assertEqual(self.verdict(path), "accepted")
        self.assertEqual(self.committed(path, "control"), wrote)

    def test_two_cut_checkpoints_on_the_memories_file_leave_it_openable_and_whole(self) -> None:
        path, wrote = self.cut_twice("memories")
        self.assertEqual(self.verdict(path), "accepted")
        self.assertEqual(self.committed(path, "memories"), wrote)

    def test_a_session_open_before_the_first_cut_then_cut_itself_leaves_the_file_openable(self) -> None:
        """Owner review of c3099ec: the fix at open (B) does not help a session that was already open when the
        first checkpoint was cut; its own checkpoint (A) must not copy the stale record either."""
        for kind in ("control", "memories"):
            with self.subTest(kind=kind):
                path, wrote = self.cut_while_open(kind)
                self.assertTrue(sidecars.has_frames(path))
                self.assertEqual(self.verdict(path), "accepted")
                self.assertEqual(self.committed(path, kind), wrote)


# 2. Real MCP servers ------------------------------------------------------------------------------------------------

SERVER = r'''
import os, sys, threading
from bio_ce.storage import sidecars
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
# The control file's own periodic checkpoint (after_commit: PASSIVE, not waiting for readers) after 2 commits instead
# of 40, so a few saves reach it; only that file's checkpoints are cut. (A save's own close checkpoint on the
# memories file is TRUNCATE without waiting: with a reader present it folds nothing, so it can't be the first cut.)
# v1.2 (2026-12-17): where the cut falls is set up directly, not by counting commits. Only the thread that saved a
# memory is cut, at its first control checkpoint after that save: from the save on, one commit is enough, so the
# save's own control commit checkpoints (as 1.1.1's server did at its count of 2). The server's other commits before
# it (v1.2: the client note on the first call, the daily upkeep's thread) checkpoint and record as usual, never cut.
SAVE = os.environ.get("D172_SAVED_MARK")
saved = {"thread": None}
original_add = SQLiteMemoryStore.add
def add(self, *args, **kwargs):
    done = original_add(self, *args, **kwargs)
    saved["thread"] = threading.get_ident()
    sidecars.CHECKPOINT_COMMITS = 1
    return done
SQLiteMemoryStore.add = add
sidecars.CHECKPOINT_COMMITS = 2
point = os.environ["D172_POINT"]
current = threading.local()
original_checkpoint = sidecars.Session.checkpoint
def checkpoint(self, *args, **kwargs):
    current.name, current.database, current.before = self.name, self.database, os.stat(self.database).st_mtime_ns
    try:
        return original_checkpoint(self, *args, **kwargs)
    finally:
        current.name = ""
sidecars.Session.checkpoint = checkpoint
def armed(name):
    return name == "control.sqlite3" and saved["thread"] == threading.get_ident()
def cut_after_checkpoint():
    if armed(getattr(current, "name", "")):
        if SAVE:  # whether this cut checkpoint itself changed the file (the earlier ones were not cut)
            changed = os.stat(current.database).st_mtime_ns != current.before
            with open(SAVE, "w", encoding="utf-8") as stream:
                stream.write("changed" if changed else "unchanged")
        os._exit(13)
if point == "after-checkpoint":
    sidecars._AFTER_CHECKPOINT = cut_after_checkpoint
elif point == "after-pending":
    original = sidecars.Session._record_base
    def record_base(self, *, pending=False, before=None, quick=False):
        done = original(self, pending=pending, before=before, quick=quick)
        if pending and armed(self.name):
            os._exit(12)
        return done
    sidecars.Session._record_base = record_base
from bio_ce.cli import main
sys.exit(main())
'''


class RealServersTests(_Scratch):
    long_lived = False

    def test_a_third_server_finds_every_memory_after_two_servers_were_cut_in_their_checkpoints(self) -> None:
        self.long_lived = False
        self.servers()

    def test_a_long_lived_server_cut_after_another_one_was_cut_leaves_the_data_openable(self) -> None:
        self.long_lived = True
        self.servers()

    def servers(self) -> None:
        from mcp import Client, StdioServerParameters, stdio_client

        from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for

        database = self.fresh("memories")
        control = control_database_for(database)
        with ControlStore(control) as store:
            grant, token = store.create_grant("codex")
            store.set_mode(grant.connection_id, MODE_AUTO_MEMORY)
        self.child(control, "control", "W", "end")  # frames of an earlier session on the control file, process gone
        self.assertTrue(sidecars.has_frames(control))
        server_script = self.root / "server.py"
        server_script.write_text(SERVER, encoding="utf-8")

        mark = self.root / "first-cut.txt"  # the first cut server writes whether its cut checkpoint changed the file

        def params(point: str) -> StdioServerParameters:
            env = dict(os.environ, PYTHONPATH=PYTHONPATH, BIO_CE_CONNECTION_TOKEN=token, D172_POINT=point)
            if point == "after-checkpoint":
                env["D172_SAVED_MARK"] = str(mark)
            return StdioServerParameters(command=PYTHON, args=[str(server_script), "mcp-stdio", "--db", str(database),
                                                               "--connection", grant.connection_id], env=env)

        def create(name: str) -> dict:
            return {"title": f"Saved {name}", "content": f"The user said the {name} fact.", "category": "preference",
                    "confidence": "high", "evidence": "user_stated", "space": "General"}

        readers: list[sqlite3.Connection] = []

        async def cut(point: str, name: str, *, reader: bool = False) -> None:
            try:
                async with Client(stdio_client(params(point))) as client:
                    await client.call_tool("bio_memory_create", create(f"{name} 0"))  # saved (in the D-164 lock)
                    if reader:
                        # Another server's reader, from here on: the next checkpoint folds in only up to what it reads,
                        # so the file changes and the later frames stay. Read-only, as a server's reader is (a writable
                        # connection closing as the last one would fold the -wal in itself).
                        held = sqlite3.connect(f"{control.as_uri()}?mode=ro", uri=True, timeout=0.1)
                        held.execute("BEGIN")
                        held.execute("SELECT count(*) FROM audit_log").fetchone()
                        readers.append(held)
                    for index in (1, 2):
                        # Refused saves (a guess) record their refusal with a plain commit, which reaches the control
                        # file's periodic checkpoint (a saved one commits in the D-164 lock and does not).
                        await client.call_tool("bio_memory_create", {**create(f"{name} {index}"), "evidence": "inferred"})
            except Exception:  # noqa: BLE001 - the server is killed in its checkpoint, after a save
                pass

        before = os.stat(control).st_mtime_ns
        checks: dict[str, bool] = {}

        async def long_lived() -> None:
            # A server that was already running (its control session open) when another one was cut; it is cut
            # itself in its own checkpoint afterwards.
            try:
                async with Client(stdio_client(params("after-pending"))) as server:
                    # Its control session opens with its first call (a search; it is not cut before its first
                    # save), and stays open while the other server is cut.
                    await server.call_tool("bio_memory_search", {"query": "fact"})
                    await cut("after-checkpoint", "first", reader=True)
                    for held in readers:
                        held.close()
                    checks["frames"] = sidecars.has_frames(control)
                    checks["changed"] = os.stat(control).st_mtime_ns != before
                    checks["cut changed it"] = mark.exists() and mark.read_text(encoding="utf-8") == "changed"
                    await server.call_tool("bio_memory_create", create("second 0"))
                    for index in (1, 2):
                        await server.call_tool("bio_memory_create",
                                               {**create(f"second {index}"), "evidence": "inferred"})
            except Exception:  # noqa: BLE001 - cut in its checkpoint
                pass

        if self.long_lived:
            asyncio.run(asyncio.wait_for(long_lived(), timeout=180))
            self.assertTrue(checks.get("frames") and checks.get("changed") and checks.get("cut changed it"),
                            f"the first cut must change the file and leave frames: {checks}")
        else:
            asyncio.run(asyncio.wait_for(cut("after-checkpoint", "first", reader=True), timeout=120))
            for held in readers:
                held.close()
            self.assertTrue(sidecars.has_frames(control))
            self.assertNotEqual(os.stat(control).st_mtime_ns, before, "the first cut checkpoint must change the file")
            self.assertEqual(mark.read_text(encoding="utf-8") if mark.exists() else "not cut", "changed",
                             "the first server must be cut after its save, in a checkpoint that changed the file")
            asyncio.run(asyncio.wait_for(cut("after-pending", "second"), timeout=120))
        self.assertTrue(sidecars.has_frames(control))

        async def search() -> dict:
            async with Client(stdio_client(params("none"))) as client:
                found = await client.call_tool("bio_memory_search", {"query": "fact", "limit": 20})
                return {"error": found.is_error, "text": json.dumps(found.structured_content or str(found.content))}

        found = asyncio.run(asyncio.wait_for(search(), timeout=120))
        self.assertFalse(found["error"], found["text"][:500])
        self.assertIn("Saved first 0", found["text"])
        self.assertIn("Saved second 0", found["text"])


# 3.-6. The real risks are still refused ------------------------------------------------------------------------------

class RealRisksTests(_Scratch):
    def after_one_cut(self, kind: str) -> Path:
        path = self.fresh(kind)
        self.child(path, kind, "A", "after-checkpoint")
        self.assertTrue(sidecars.has_frames(path))
        return path

    def test_another_file_copied_over_it_after_a_cut_checkpoint_is_refused(self) -> None:
        for kind in ("control", "memories"):
            with self.subTest(kind=kind):
                path = self.after_one_cut(kind)
                other = self.fresh(kind, f"other-{kind}")
                shutil.copy2(other, path.with_name(path.name + ".incoming"))
                os.replace(path.with_name(path.name + ".incoming"), path)  # a restore or a sync tool
                self.assertEqual(self.verdict(path), sidecars.FILE_CHANGED)

    def test_the_same_file_changed_in_place_after_a_cut_checkpoint_is_refused(self) -> None:
        for kind in ("control", "memories"):
            with self.subTest(kind=kind):
                path = self.after_one_cut(kind)
                status = os.stat(path)
                with open(path, "r+b") as stream:  # same file, same header and token; a later page differs
                    stream.seek(status.st_size - 64)
                    stream.write(os.urandom(64))
                os.utime(path, ns=(status.st_atime_ns, 978307200 * 10**9))  # its time set far back
                self.assertEqual(self.verdict(path), sidecars.FILE_CHANGED)

    def test_another_files_wal_after_a_cut_checkpoint_is_refused(self) -> None:
        for kind in ("control", "memories"):
            with self.subTest(kind=kind):
                path = self.after_one_cut(kind)
                other = self.fresh(kind, f"wal-{kind}")
                self.child(other, kind, "X", "after-pending")  # another file's -wal with frames
                self.assertTrue(sidecars.has_frames(other))
                shutil.copy2(other.with_name(other.name + "-wal"), path.with_name(path.name + "-wal"))
                self.assertNotEqual(self.verdict(path), "accepted")

    def test_an_earlier_versions_wal_with_no_records_still_opens(self) -> None:
        for kind in ("control", "memories"):
            with self.subTest(kind=kind):
                path = self.after_one_cut(kind)
                shutil.rmtree(sidecars.sessions_folder(path))  # a version before the records wrote no folder
                self.assertEqual(self.verdict(path), "accepted")


# 8. Every pair of record points -----------------------------------------------------------------------------------

class EveryRecordPointTests(_Scratch):
    def test_no_swap_is_never_refused_and_a_swap_is_always_refused(self) -> None:
        for kind in ("control", "memories"):
            for a in A_POINTS:
                for b in B_POINTS:
                    with self.subTest(kind=kind, a=a, b=b):
                        path = self.fresh(kind, f"{kind}-{a}-{b}")
                        wrote = self.child(path, kind, "A", a)
                        wrote += self.child(path, kind, "B", b)
                        self.assertTrue(sidecars.has_frames(path), "frames must stay (else nothing is judged)")
                        self.assertEqual(self.verdict(path), "accepted")
                        self.assertEqual(self.committed(path, kind), wrote)
                        # The same state, then a different file copied over it: always refused.
                        swapped = self.root / f"swap-{kind}-{a}-{b}"
                        shutil.copytree(path.parent, swapped, copy_function=shutil.copy2)
                        target = swapped / path.name
                        other = self.fresh(kind, f"other-{kind}-{a}-{b}")
                        target.unlink()
                        shutil.copy2(other, target)
                        self.assertEqual(self.verdict(target), sidecars.FILE_CHANGED)
                        # Changed in place (same file and token, a later page and its time differ): always refused.
                        status = os.stat(path)
                        with open(path, "r+b") as stream:
                            stream.seek(status.st_size - 64)
                            stream.write(os.urandom(64))
                        os.utime(path, ns=(status.st_atime_ns, 978307200 * 10**9))
                        self.assertEqual(self.verdict(path), sidecars.FILE_CHANGED)

    def test_with_the_second_session_open_before_the_first_cut_too(self) -> None:
        """The same matrix with B's session opened (and written to) before A runs and is cut; B is cut in its own
        checkpoint afterwards. ("during-adopt" does not apply: B opened before there was anything to adopt.)"""
        for kind in ("control", "memories"):
            for a in A_POINTS:
                for b in A_POINTS:
                    with self.subTest(kind=kind, a=a, b=b):
                        path, wrote = self.cut_while_open(kind, a, b)
                        self.assertTrue(sidecars.has_frames(path), "frames must stay (else nothing is judged)")
                        self.assertEqual(self.verdict(path), "accepted")
                        self.assertEqual(self.committed(path, kind), wrote)
                        status = os.stat(path)
                        with open(path, "r+b") as stream:  # changed in place, its time set far back: refused
                            stream.seek(status.st_size - 64)
                            stream.write(os.urandom(64))
                        os.utime(path, ns=(status.st_atime_ns, 978307200 * 10**9))
                        self.assertEqual(self.verdict(path), sidecars.FILE_CHANGED)


# 9. The fix at open only writes under the lock it really holds ------------------------------------------------------

@unittest.skipUnless(sys.platform == "win32", "the checkpoint lock is a Windows byte lock")
class LockNotHeldTests(_Scratch):
    """Owner review 3 of 1.1.1 (2026-12-17): ``_Lock`` gives up after about one second and goes on without the lock
    (the checkpoint side, as since 1.0.0). A checkpoint in progress can hold it that long, so the pending record the
    fix at open sees then may be one still being written: the fix at open writes nothing unless it holds the lock."""

    def held_lock(self, path: Path):
        """Hold ``<name>.lock``'s byte from another handle (as a checkpoint in another process holds it)."""
        import msvcrt

        stream = open(sidecars.sessions_folder(path) / f"{path.name}.lock", "a+b")
        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)

        def release() -> None:
            if not stream.closed:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                stream.close()
        self.addCleanup(release)
        return release

    def test_the_fix_at_open_writes_nothing_without_the_lock_and_the_checkpoint_records_the_real_state(self) -> None:
        from bio_ce.control_store import ControlStore

        path = self.fresh("control")
        self.child(path, "control", "A", "after-checkpoint")  # a cut checkpoint: a pending record the check accepts
        self.assertTrue(sidecars.has_frames(path))
        base = sidecars.sessions_folder(path) / f"{path.name}.base.json"
        recorded = json.loads(base.read_text(encoding="utf-8"))
        self.assertTrue(recorded["pending"])
        self.assertIsNotNone(sidecars._accepted_cut_checkpoint(path, recorded), "the case the fix at open takes in")
        before_bytes = base.read_bytes()
        release = self.held_lock(path)
        store = ControlStore(path)  # a writable connection over the frames, the lock held elsewhere for longer
        self.addCleanup(store.close)
        self.assertEqual(base.read_bytes(), before_bytes, "the fix at open wrote the record without the lock")
        release()
        # Once the lock is free, the checkpoint (fix A) records the file as it is as its "before".
        seen: dict = {}
        sidecars._AFTER_CHECKPOINT = lambda: seen.update(json.loads(base.read_text(encoding="utf-8")))
        self.addCleanup(setattr, sidecars, "_AFTER_CHECKPOINT", None)
        now = sidecars._state(path)
        self.assertNotEqual(now, recorded["state"], "the file changed in the cut checkpoint (else nothing is shown)")
        store._session.checkpoint(store._connection, "PASSIVE")
        self.assertTrue(seen["pending"])
        self.assertEqual(seen["before"], now)

    def test_a_pending_record_with_values_of_the_wrong_type_never_raises_from_the_checkpoint(self) -> None:
        from bio_ce.control_store import ControlStore

        path = self.fresh("control")
        store = ControlStore(path)
        self.addCleanup(store.close)
        base = sidecars.sessions_folder(path) / f"{path.name}.base.json"
        same = {"identity": sidecars.identity(path).__dict__}
        for name, record in (("since not a number", {"pending": True, "since": "soon", "before": None, "state": same}),
                             ("since null", {"pending": True, "since": None, "before": None, "state": same}),
                             ("state a string", {"pending": True, "since": 0, "before": None, "state": "x"}),
                             ("state a list", {"pending": True, "since": 0, "before": None, "state": [1]})):
            with self.subTest(name):
                store.record(host="codex", connection_id=None, action="probe", outcome="noted", detail={})
                self.assertTrue(sidecars.has_frames(path))
                base.write_text(json.dumps(record), encoding="utf-8")
                self.assertIsNone(sidecars._accepted_cut_checkpoint(path, record))
                store._session.checkpoint(store._connection, "PASSIVE")  # 1.1.0 did not raise here either


if __name__ == "__main__":
    unittest.main()
