"""D-127 fix (owner 2026-11-22): a -wal that BIO CE did not write for this database file is never laid over it.

Before the fix (and in v0.4.4-rc4), another database's -wal beside an idle memories.sqlite3 was applied by any open:
the app's start (and its close folded it into the file: the memories were gone), the MCP server, a session hook (and
the next writable open). Now every open of a live database goes through ``bio_ce.storage.sidecars``:

- a -wal with frames, not held open by a running BIO CE process, is opened only when a BIO CE session of this very file
  left it (a crash, or the last connection was a reader) and the file is the one that session had open;
- otherwise nothing is opened and nothing is changed: the app says why, the MCP server gives a tool error, a hook
  exits 0 with no context;
- a -shm without -wal frames, and a database file replaced while no -wal is left, open as before;
- a version before this one (no ``runtime/db-sessions`` yet, the first start after an upgrade) opens as before;
- a normal close folds the -wal into the file and empties it.

Synthetic data only.
"""

from __future__ import annotations

import asyncio
from contextlib import closing
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.desktop import AppDataPaths, DesktopMemoryService
from bio_ce.host_hooks import SESSION_START, HookRequest, run_hook
from bio_ce.storage import sidecars
from bio_ce.storage.backup import BackupConflictError
from bio_ce.storage.sidecars import LeftoverSidecarsError
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

SRC = Path(__file__).resolve().parents[2] / "src"
SCOPE = MemoryScope("bio-ce-personal", "default")
SOURCE = SourceProvenance("user-entered", "t")

KILLED_WRITER = r"""
import os, sys
sys.path.insert(0, sys.argv[1])
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
store = SQLiteMemoryStore(sys.argv[2])
for number in range(int(sys.argv[3])):
    store.add(MemoryScope('bio-ce-personal', 'default'), title=f'After crash {number}',
              content=f'A memory written just before the process was killed {number}.',
              source=SourceProvenance('user-entered', 't'))
os._exit(9)  # killed: no close, the -wal and the session record stay
"""


def titles(database: Path) -> list[str]:
    store = SQLiteMemoryStore(database)
    try:
        return sorted(r.title for r in store.list_current(SCOPE, limit=500))
    finally:
        store.close()


def files(database: Path) -> dict[str, str | None]:
    """The database file and its sidecars, by content hash (None: absent)."""
    found = {}
    for suffix in ("", "-wal", "-shm"):
        path = Path(f"{database}{suffix}")
        found[suffix or "db"] = hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None
    return found


class _Fixture(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-foreign-", ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.database = self.root / "data" / "memories.sqlite3"
        store = SQLiteMemoryStore(self.database)
        store.add(SCOPE, title="Live", content="The memory in use now.", source=SOURCE)
        store.close()

    def other_wal(self, frames: int = 30) -> Path:
        """Another database's -wal with frames, copied while its store was open."""
        other = self.root / "other" / "memories.sqlite3"
        store = SQLiteMemoryStore(other)
        for number in range(frames):
            store.add(SCOPE, title=f"Other {number}", content=f"Another file's memory {number}.", source=SOURCE)
        saved = self.root / "saved-other"
        saved.mkdir(exist_ok=True)
        for suffix in ("-wal", "-shm"):
            shutil.copy2(f"{other}{suffix}", saved / f"x{suffix}")
        store.close()
        return saved / "x-wal"

    def old_wal(self) -> Path:
        """This database's own -wal from earlier, kept by someone (a sync tool, a hand copy)."""
        store = SQLiteMemoryStore(self.database)
        store.add(SCOPE, title="Earlier", content="Written while the earlier -wal was copied.", source=SOURCE)
        saved = self.root / "saved-old"
        saved.mkdir(exist_ok=True)
        shutil.copy2(f"{self.database}-wal", saved / "x-wal")
        store.add(SCOPE, title="Later", content="Written after the copy.", source=SOURCE)
        store.close()
        return saved / "x-wal"

    def place(self, wal: Path | None = None, shm: Path | None = None) -> None:
        if wal is not None:
            shutil.copy2(wal, f"{self.database}-wal")
        if shm is not None:
            shutil.copy2(shm, f"{self.database}-shm")

    def killed_writer(self, count: int = 3) -> None:
        completed = subprocess.run([sys.executable, "-c", KILLED_WRITER, str(SRC), str(self.database), str(count)],
                                   capture_output=True, text=True, timeout=60)
        self.assertEqual(completed.returncode, 9, completed.stderr)
        self.assertGreater(Path(f"{self.database}-wal").stat().st_size, 0, "the killed writer left its -wal")

    def assert_refused_untouched(self, open_it) -> LeftoverSidecarsError:
        before = files(self.database)
        with self.assertRaises(LeftoverSidecarsError) as caught:
            open_it()
        self.assertEqual(files(self.database), before, "nothing was deleted or changed")
        return caught.exception

    def assert_live_after_moving_the_wal_aside(self) -> None:
        aside = self.root / "moved-aside"
        aside.mkdir(exist_ok=True)
        for suffix in ("-wal", "-shm"):
            path = Path(f"{self.database}{suffix}")
            if path.exists():
                shutil.move(path, aside / path.name)
        self.assertIn("Live", titles(self.database), "the person moves the files aside; the memories are whole")


class AppStartTests(_Fixture):
    def test_another_files_wal_is_refused_and_nothing_changes(self):
        self.place(self.other_wal())
        error = self.assert_refused_untouched(lambda: DesktopMemoryService(self.database))
        self.assertEqual(error.database, self.database)
        self.assertIn("-wal", str(error))
        self.assert_live_after_moving_the_wal_aside()

    def test_an_old_wal_of_this_file_is_refused(self):
        self.place(self.old_wal())
        self.assert_refused_untouched(lambda: DesktopMemoryService(self.database))
        self.assert_live_after_moving_the_wal_aside()
        self.assertIn("Later", titles(self.database))

    def test_its_own_wal_after_a_crash_opens(self):
        self.killed_writer()
        service = DesktopMemoryService(self.database)
        try:
            shown = sorted(r.title for r in service.list(limit=50))
        finally:
            service.close()
        self.assertEqual(shown, ["After crash 0", "After crash 1", "After crash 2", "Live"])

    def test_its_own_wal_after_a_crash_with_many_writes_opens(self):
        self.killed_writer(count=400)  # past the automatic checkpoint: the -wal restarted while it was written
        self.assertEqual(len(titles(self.database)), 401)

    def test_a_wal_left_because_a_reader_closed_last_opens(self):
        """Not a crash: the writer closes while a reader (an MCP server, a hook) still has the file open, so SQLite
        can't fold the -wal in; the reader, read-only, can't either. That -wal is BIO CE's own."""
        reader = sqlite3.connect(f"file:{self.database.as_posix()}?mode=ro", uri=True, isolation_level=None)
        writer = SQLiteMemoryStore(self.database)
        writer.add(SCOPE, title="While read", content="Written while a reader had the file open.", source=SOURCE)
        reader.execute("BEGIN")
        reader.execute("SELECT COUNT(*) FROM memories").fetchone()  # a snapshot the close can't fold past
        writer.close()
        reader.execute("COMMIT")
        reader.close()
        self.assertGreater(Path(f"{self.database}-wal").stat().st_size, 0)
        self.assertEqual(titles(self.database), ["Live", "While read"])

    def test_a_shm_alone_opens_and_the_memories_are_whole(self):
        self.other_wal()
        self.place(shm=self.root / "saved-other" / "x-shm")
        self.assertEqual(titles(self.database), ["Live"])

    def test_a_database_file_replaced_with_no_wal_left_opens_as_the_new_file(self):
        other = self.root / "elsewhere" / "memories.sqlite3"
        store = SQLiteMemoryStore(other)
        store.add(SCOPE, title="Brought in", content="A file the person copied in on purpose.", source=SOURCE)
        store.close()
        shutil.copyfile(other, self.database)  # copied over in place, as Explorer does
        self.assertEqual(titles(self.database), ["Brought in"])

    def test_a_database_file_copied_over_its_own_crash_wal_is_refused(self):
        self.killed_writer()
        other = self.root / "elsewhere" / "memories.sqlite3"
        store = SQLiteMemoryStore(other)
        store.add(SCOPE, title="Brought in", content="Another file copied over the live one.", source=SOURCE)
        store.close()
        shutil.copyfile(other, self.database)  # same NTFS file and creation time; another database inside
        error = self.assert_refused_untouched(lambda: DesktopMemoryService(self.database))
        self.assertEqual(error.reason, sidecars.FILE_CHANGED)

    def test_a_version_before_this_one_left_its_wal_after_a_crash_opens(self):
        """The first start after an upgrade from v0.4.4-rc4 (Setup closes a running MCP server by force)."""
        self.killed_writer()
        shutil.rmtree(sidecars.sessions_folder(self.database))
        self.assertIn("After crash 0", titles(self.database))

    def test_a_normal_close_leaves_no_wal(self):
        store = SQLiteMemoryStore(self.database)
        store.add(SCOPE, title="Closing", content="Written right before a normal close.", source=SOURCE)
        store.close()
        wal = Path(f"{self.database}-wal")
        self.assertTrue(not wal.exists() or wal.stat().st_size == 0)
        self.assertEqual(list(sidecars.sessions_folder(self.database).glob("memories.sqlite3.*.session.json")), [],
                         "no session record left after a normal close")


class ControlFileTests(_Fixture):
    def test_another_files_wal_beside_the_control_file_is_refused(self):
        control_path = control_database_for(self.database)
        with closing(ControlStore(control_path)) as control:
            control.create_grant("claude")
        other = self.root / "other-control" / "control.sqlite3"
        store = ControlStore(other)
        for index in range(5):
            store.create_grant("codex")
        shutil.copy2(f"{other}-wal", self.root / "control-wal")
        store.close()
        shutil.copy2(self.root / "control-wal", f"{control_path}-wal")
        before = files(control_path)
        for read_only in (False, True):
            with self.subTest(read_only=read_only), self.assertRaises(LeftoverSidecarsError):
                ControlStore(control_path, read_only=read_only)
        self.assertEqual(files(control_path), before)


class HookTests(_Fixture):
    def request(self) -> HookRequest:
        with closing(ControlStore(control_database_for(self.database))) as control:
            grant, token = control.create_grant("claude")
            control.set_mode(grant.connection_id, MODE_AUTO_MEMORY)
        return HookRequest(SESSION_START, "claude", self.database, grant.connection_id, token)

    def test_another_files_wal_gives_no_recall_exits_0_and_changes_nothing(self):
        request = self.request()
        self.place(self.other_wal())
        before = files(self.database)
        out = StringIO()
        self.assertEqual(run_hook(request, StringIO(json.dumps({"session_id": "s1", "cwd": str(self.root)})), out), 0)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(files(self.database), before)
        self.assert_live_after_moving_the_wal_aside()

    def test_its_own_wal_after_a_crash_is_recalled(self):
        request = self.request()
        self.killed_writer()
        out = StringIO()
        self.assertEqual(run_hook(request, StringIO(json.dumps({"session_id": "s1", "cwd": str(self.root)})), out), 0)
        self.assertIn("After crash", out.getvalue())


class McpServerTests(_Fixture):
    def search(self, connection: tuple[str, str] | None = None) -> tuple[bool, str]:
        from mcp import Client, StdioServerParameters, stdio_client
        from bio_ce.mcp_server import TOKEN_ENVIRONMENT_VARIABLE

        env = dict(os.environ, PYTHONPATH=str(SRC))
        if connection is None:
            args = ["--project", SCOPE.project, "--namespace", SCOPE.namespace]
        else:
            args = ["--connection", connection[0]]
            env[TOKEN_ENVIRONMENT_VARIABLE] = connection[1]
        parameters = StdioServerParameters(command=sys.executable, args=[
            "-m", "bio_ce", "mcp-stdio", "--db", str(self.database), *args], env=env)

        async def exercise() -> tuple[bool, str]:
            with tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as stderr:
                async with Client(stdio_client(parameters, errlog=stderr)) as client:
                    result = await client.call_tool("bio_memory_search", {"query": "memory", "limit": 50})
                    return bool(result.is_error), "\n".join(getattr(c, "text", "") for c in result.content)
        return asyncio.run(asyncio.wait_for(exercise(), timeout=60))

    def test_another_files_wal_is_a_tool_error_and_changes_nothing(self):
        self.place(self.other_wal())
        before = files(self.database)
        is_error, text = self.search()
        self.assertTrue(is_error, text)
        self.assertIn("-wal", text)
        self.assertNotIn("Other", text)
        self.assertEqual(files(self.database), before)

    def test_its_own_wal_after_a_crash_is_searched(self):
        self.killed_writer()
        is_error, text = self.search()
        self.assertFalse(is_error, text)
        self.assertIn("After crash", text)

    def test_another_files_wal_beside_the_control_file_is_a_tool_error(self):
        control_path = control_database_for(self.database)
        with closing(ControlStore(control_path)) as control:
            grant, token = control.create_grant("codex")
        other = self.root / "other-control" / "control.sqlite3"
        store = ControlStore(other)
        for _index in range(5):
            store.create_grant("claude")
        shutil.copy2(f"{other}-wal", self.root / "control-wal")
        store.close()
        shutil.copy2(self.root / "control-wal", f"{control_path}-wal")
        before = files(control_path)
        is_error, text = self.search((grant.connection_id, token))
        self.assertTrue(is_error, text)
        self.assertIn("control.sqlite3-wal", text)
        self.assertEqual(files(control_path), before)


class RefusedRestoreTests(_Fixture):
    def test_a_refused_restore_never_lays_another_files_wal_over_the_memories(self):
        """D-127 as first found: the restore refuses while a -wal is left, then opens the live file again. Rule
        change (owner 2026-11-22, D-127 fix): that open now refuses too and changes nothing, instead of reading
        the memories through the other file's -wal (this test was an expected failure before)."""
        paths = AppDataPaths.under(str(self.root / "app"))
        shutil.copytree(self.database.parent, paths.user_database.parent, dirs_exist_ok=True)
        service = DesktopMemoryService(paths.user_database)
        backup = self.root / "backup.sqlite3"
        service.create_backup(backup)
        wal = self.other_wal()
        original_close = service._store.close

        def close_then_a_wal_is_left():  # another program's -wal beside the file once BIO CE closed its own
            original_close()
            shutil.copy2(wal, f"{paths.user_database}-wal")
        service._store.close = close_then_a_wal_is_left
        with self.assertRaises(LeftoverSidecarsError) as caught:
            service.restore_backup(backup)
        self.assertIsInstance(caught.exception.__context__, BackupConflictError)
        moved = self.root / "moved"
        moved.mkdir()
        shutil.move(f"{paths.user_database}-wal", moved / "x-wal")
        self.assertEqual(titles(paths.user_database), ["Live"])

    def test_a_restore_with_its_own_crash_wal_left_is_refused_and_reopens(self):
        paths = AppDataPaths.under(str(self.root / "app"))
        shutil.copytree(self.database.parent, paths.user_database.parent, dirs_exist_ok=True)
        service = DesktopMemoryService(paths.user_database)
        self.addCleanup(service.close)
        backup = self.root / "backup.sqlite3"
        service.create_backup(backup)
        reader = SQLiteMemoryStore(paths.user_database, read_only=True)  # a reader keeps the -wal in use
        self.addCleanup(reader.close)
        service.add(title="Newer", content="Written after the backup.", source_ref="t")
        with self.assertRaises(BackupConflictError):
            service.restore_backup(backup)
        self.assertEqual(sorted(m.title for m in service.list(limit=10)), ["Live", "Newer"])


class BackupTests(_Fixture):
    def test_a_backup_folds_the_wal_in_first_and_gets_its_own_token(self):
        paths = AppDataPaths.under(str(self.root / "app"))
        service = DesktopMemoryService(paths.user_database)
        self.addCleanup(service.close)
        service.add(title="Backed up", content="In the backup.", source_ref="t")
        backup = service.create_backup(self.root / "b.sqlite3")
        wal = Path(f"{paths.user_database}-wal")
        self.assertTrue(not wal.exists() or wal.stat().st_size == 0, "checkpointed before the backup")
        self.assertNotEqual(sidecars.identity(backup).token, sidecars.identity(paths.user_database).token,
                            "a backup copied over the live file is told apart from it")
        self.assertNotEqual(sidecars.identity(paths.user_database).token, 0)


class ExplanationTextTests(unittest.TestCase):
    def test_the_app_says_which_file_where_and_what_to_do_in_both_languages(self):
        from bio_ce.ui.dialogs import leftover_sidecars_text
        from bio_ce.ui.i18n import language, set_language

        database = Path(tempfile.gettempdir()) / "data" / "memories.sqlite3"
        before = language()
        try:
            for code, move in (("ko", "다른 폴더로 옮긴 뒤"), ("en", "to another folder")):
                for reason in (sidecars.NOT_WRITTEN_HERE, sidecars.FILE_CHANGED):
                    with self.subTest(language=code, reason=reason):
                        set_language(code)
                        title, text = leftover_sidecars_text(LeftoverSidecarsError(database, reason))
                        self.assertTrue(title)
                        for part in ("memories.sqlite3-wal", "memories.sqlite3-shm", str(database.parent), move):
                            self.assertIn(part, text)
        finally:
            set_language(before)


class GuardUnitTests(unittest.TestCase):
    def test_a_wal_held_open_by_a_connection_is_in_use(self):
        with tempfile.TemporaryDirectory(prefix="bio-ce-inuse-") as scratch:
            database = Path(scratch) / "u.sqlite3"
            with closing(sqlite3.connect(database, isolation_level=None)) as raw:
                raw.execute("PRAGMA journal_mode=WAL")
                raw.execute("CREATE TABLE t (x)")
                self.assertTrue(sidecars.wal_in_use(database))
            self.assertFalse(Path(f"{database}-wal").exists() and sidecars.wal_in_use(database))

    def test_a_restarted_wal_follows_the_one_seen(self):
        seen = sidecars.WalHeader(4, 1000, 77)
        self.assertTrue(sidecars.follows(seen, seen))
        self.assertTrue(sidecars.follows(seen, sidecars.WalHeader(5, 1001, 12345)))
        self.assertTrue(sidecars.follows(seen, sidecars.WalHeader(9, 1005, 1)))
        self.assertFalse(sidecars.follows(seen, sidecars.WalHeader(3, 999, 77)), "an older -wal")
        self.assertFalse(sidecars.follows(seen, sidecars.WalHeader(5, 7, 77)), "another file's")
        self.assertTrue(sidecars.follows(sidecars.WalHeader(0, 0xFFFFFFFF, 1), sidecars.WalHeader(1, 0, 2)))


if __name__ == "__main__":
    unittest.main()
