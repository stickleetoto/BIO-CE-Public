# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The release check for the bundled SQLite (owner 2026-11-29): both executables carry the one locked sqlite3.dll, at
3.51.3 or later (the WAL-reset fix), never a withdrawn version, with the compile options BIO CE needs. And the build's
fetch step refuses any zip or DLL that differs from the lock. Real DLLs are loaded from a fake payload folder."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

PACKAGING = Path(__file__).resolve().parents[2] / "packaging"
sys.path.insert(0, str(PACKAGING))
import fetch_sqlite_dll  # noqa: E402
import verify_release  # noqa: E402

# The DLL this Python's sqlite3 module uses (CPython 3.12.10 ships 3.49.1).
PYTHON_DLL = Path(sys.base_prefix) / "DLLs" / "sqlite3.dll"
LOCK = json.loads((PACKAGING / "sqlite-dll.lock.json").read_text(encoding="utf-8"))


@unittest.skipUnless(PYTHON_DLL.is_file(), "needs the Windows CPython layout (DLLs\\sqlite3.dll)")
class SqliteCheckTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-sqlite-check-")
        self.addCleanup(temp.cleanup)
        self.payload = Path(temp.name) / "payload"
        self.gui = self.payload / "_internal" / "sqlite3.dll"
        self.mcp = self.payload / "MCP" / "_internal" / "sqlite3.dll"
        for target in (self.gui, self.mcp):
            target.parent.mkdir(parents=True)
            shutil.copyfile(PYTHON_DLL, target)
        self.digest = hashlib.sha256(PYTHON_DLL.read_bytes()).hexdigest()

    def lock(self, **changes) -> dict:
        """The real lock's rules, pinned to this test's DLL so only the rule under test can fail."""
        return {**LOCK, "dll_sha256": self.digest, "minimum_version": "3.0.0", **changes}

    def test_the_same_locked_dll_in_both_executables_passes(self):
        ok, detail = verify_release.sqlite_check(self.payload, self.lock())
        self.assertTrue(ok, detail)
        self.assertEqual(detail["version"], sqlite3.sqlite_version)
        self.assertEqual(set(detail["files"]), {"MCP/_internal/sqlite3.dll", "_internal/sqlite3.dll"})

    def test_an_older_version_than_the_minimum_fails(self):
        ok, detail = verify_release.sqlite_check(self.payload, self.lock(minimum_version="99.0.0"))
        self.assertFalse(ok)
        self.assertTrue(any("older than 99.0.0" in p for p in detail["problems"]), detail)

    @unittest.skipUnless(verify_release.version_tuple(sqlite3.sqlite_version) < (3, 51, 3),
                         "this Python already has a fixed SQLite")
    def test_cpython_3_12_own_dll_fails_the_real_lock(self):
        ok, detail = verify_release.sqlite_check(self.payload, LOCK)
        self.assertFalse(ok)
        self.assertTrue(any("older than 3.51.3" in p for p in detail["problems"]), detail)
        self.assertTrue(any("not the file pinned" in p for p in detail["problems"]), detail)

    def test_a_withdrawn_version_fails(self):
        ok, detail = verify_release.sqlite_check(self.payload, self.lock(withdrawn_versions=[sqlite3.sqlite_version]))
        self.assertFalse(ok)
        self.assertTrue(any("withdrawn" in p for p in detail["problems"]), detail)

    def test_a_missing_compile_option_fails(self):
        ok, detail = verify_release.sqlite_check(
            self.payload, self.lock(required_compile_options=["ENABLE_FTS5", "NOT_A_REAL_OPTION"]))
        self.assertFalse(ok)
        self.assertTrue(any("NOT_A_REAL_OPTION" in p for p in detail["problems"]), detail)

    def test_different_files_in_the_two_executables_fail(self):
        self.mcp.write_bytes(self.mcp.read_bytes() + b"\0")
        ok, detail = verify_release.sqlite_check(self.payload, self.lock())
        self.assertFalse(ok)
        self.assertIn("the two executables carry different sqlite3.dll files", detail["problems"])

    def test_an_executable_without_its_own_dll_fails(self):
        self.mcp.unlink()
        ok, detail = verify_release.sqlite_check(self.payload, self.lock())
        self.assertFalse(ok)
        self.assertIn("BIO-CE-MCP.exe: 0 sqlite3.dll files", detail["problems"])


class LockTests(unittest.TestCase):
    def test_the_lock_asks_for_the_fix_and_the_options_bio_ce_uses(self):
        self.assertGreaterEqual(verify_release.version_tuple(LOCK["version"]), (3, 51, 3))
        self.assertEqual(LOCK["minimum_version"], "3.51.3")
        self.assertIn("3.52.0", LOCK["withdrawn_versions"])
        for option in ("ENABLE_FTS5", "THREADSAFE=1"):
            self.assertIn(option, LOCK["required_compile_options"])
        self.assertTrue(LOCK["url"].startswith("https://sqlite.org/"))


class FetchTests(unittest.TestCase):
    @staticmethod
    def zip_with(dll: bytes) -> bytes:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("sqlite3.def", "EXPORTS\n")
            archive.writestr("sqlite3.dll", dll)
        return buffer.getvalue()

    def lock_for(self, data: bytes, dll: bytes) -> dict:
        return {"zip_bytes": len(data), "zip_sha3_256": hashlib.sha3_256(data).hexdigest(),
                "zip_sha256": hashlib.sha256(data).hexdigest(), "dll_bytes": len(dll),
                "dll_sha256": hashlib.sha256(dll).hexdigest()}

    def test_a_zip_matching_the_lock_gives_its_dll(self):
        data = self.zip_with(b"MZ fake dll")
        self.assertEqual(fetch_sqlite_dll.checked_dll(data, self.lock_for(data, b"MZ fake dll")), b"MZ fake dll")

    def test_any_other_zip_is_refused(self):
        data = self.zip_with(b"MZ fake dll")
        lock = self.lock_for(data, b"MZ fake dll")
        with self.assertRaises(SystemExit):
            fetch_sqlite_dll.checked_dll(self.zip_with(b"MZ other dll"), lock)

    def test_a_zip_with_the_right_hash_but_another_dll_is_refused(self):
        data = self.zip_with(b"MZ fake dll")
        lock = {**self.lock_for(data, b"MZ fake dll"), "dll_sha256": "0" * 64}
        with self.assertRaises(SystemExit):
            fetch_sqlite_dll.checked_dll(data, lock)

    def test_the_downloaded_dll_folder_gets_only_sqlite3_dll(self):
        data = self.zip_with(b"MZ fake dll")
        with tempfile.TemporaryDirectory(prefix="bio-ce-sqlite-fetch-") as folder:
            source = Path(folder) / "in.zip"
            source.write_bytes(data)
            original = fetch_sqlite_dll.load_lock
            fetch_sqlite_dll.load_lock = lambda: self.lock_for(data, b"MZ fake dll")
            try:
                self.assertEqual(fetch_sqlite_dll.main(["--output", str(Path(folder) / "out"), "--zip", str(source)]), 0)
            finally:
                fetch_sqlite_dll.load_lock = original
            self.assertEqual(sorted(p.name for p in (Path(folder) / "out").iterdir()), ["sqlite3.dll"])


if __name__ == "__main__":
    unittest.main()
