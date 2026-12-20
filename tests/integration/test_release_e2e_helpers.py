# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The release E2E's "Other AI tool" helpers (owner 2026-12-08, U3), without installing anything.

tests/host_harness/release_e2e.py runs only in CI's release qualification against the real installer. Its helpers are
checked here in a scratch folder, with the server started from this checkout (the snippet names this Python with
"-m bio_ce" instead of the installed MCP program): a connection made with them works through its snippet; the
uninstaller's disconnect-all (host_setup.uninstall_disconnect, what BIO-CE-MCP.exe disconnect-all runs) blocks it and
the helpers see the block; a reissue on the same connection works and the old token is refused at the start. The
uninstall log reader finds the names in the lines packaging/BIO-CE.iss writes."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

from bio_ce import host_setup
from bio_ce.desktop import AppDataPaths, DesktopMemoryService

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host_harness"))
import release_e2e as harness  # noqa: E402


class InstalledGuideTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-guides-")
        self.addCleanup(temp.cleanup)
        self.source = Path(temp.name) / "docs"
        self.app = Path(temp.name) / "app"
        self.source.mkdir()
        self.app.mkdir()
        self.entries = []
        for name in ("desktop-installation.md", "desktop-security.md"):
            data = (name + " 안내\r\n").encode()
            for folder in self.source, self.app:
                (folder / name).write_bytes(data)
            self.entries.append({"path": name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})

    def test_installed_guides_report_all_three_digests(self):
        ok, evidence = harness.verify_installed_guides(self.source, self.app, self.entries)
        self.assertTrue(ok)
        self.assertEqual(set(evidence), {entry["path"] for entry in self.entries})
        for entry in self.entries:
            row = evidence[entry["path"]]
            for key in ("source_sha256", "manifest_sha256", "installed_sha256"):
                self.assertEqual(row[key], entry["sha256"])
            self.assertEqual(row["bytes"], entry["bytes"])

    def test_matching_stale_payload_and_manifest_do_not_override_the_checkout(self):
        (self.source / "desktop-installation.md").write_bytes(b"new guide")
        self.assertFalse(harness.verify_installed_guides(self.source, self.app, self.entries)[0])

    def test_wrong_or_missing_installed_security_guide(self):
        installed = self.app / "desktop-security.md"
        installed.write_bytes(installed.read_bytes().replace(b"\r\n", b"\n"))
        self.assertFalse(harness.verify_installed_guides(self.source, self.app, self.entries)[0])
        installed.unlink()
        self.assertFalse(harness.verify_installed_guides(self.source, self.app, self.entries)[0])

    def test_missing_duplicate_or_incorrect_manifest_entry(self):
        first, second = self.entries
        for entries in ([first], [first, second, first], [first, dict(second, bytes=0)],
                        [dict(first, sha256="0" * 64), second]):
            self.assertFalse(harness.verify_installed_guides(self.source, self.app, entries)[0])


class PureHelperTests(unittest.TestCase):
    def test_the_snippet_gives_the_program_its_arguments_and_the_token(self):
        snippet = json.dumps({"mcpServers": {"bio-ce": {
            "command": "C:\\Programs\\BIO CE 테스트 #1\\MCP\\BIO-CE-MCP.exe",
            "args": ["mcp-stdio", "--db", "D:\\data\\memories.sqlite3", "--connection", "c1"],
            "env": {"BIO_CE_CONNECTION_TOKEN": "bcl_x"}}}}, ensure_ascii=False)
        self.assertEqual(harness.snippet_server(snippet),
                         ("C:\\Programs\\BIO CE 테스트 #1\\MCP\\BIO-CE-MCP.exe",
                          ["mcp-stdio", "--db", "D:\\data\\memories.sqlite3", "--connection", "c1"],
                          {"BIO_CE_CONNECTION_TOKEN": "bcl_x"}))

    def test_the_uninstall_log_names(self):
        with tempfile.TemporaryDirectory(prefix="bio-ce-e2e-log-") as scratch:
            log = Path(scratch) / "uninstall.log"
            self.assertIsNone(harness.uninstall_log_names(log, wait=0), "no log")
            lines = ["2026-12-08 22:00:00.100   Log opened. (Time zone: UTC+09:00)",
                     '2026-12-08 22:00:01.200   BIO CE blocked the tokens of "Other AI tool" connections; their '
                     "settings keep a bio-ce entry.",
                     f"2026-12-08 22:00:01.201   {harness.BLOCKED_LOG}- {harness.OTHER_TOOL_UNINSTALL}",
                     f"2026-12-08 22:00:01.202   {harness.BLOCKED_LOG}- 한글 도구 #2"]
            log.write_bytes(("\r\n".join(lines) + "\r\n").encode("utf-8"))
            self.assertEqual(harness.uninstall_log_names(log, wait=0), [harness.OTHER_TOOL_UNINSTALL, "한글 도구 #2"])
            log.write_bytes(("\r\n".join(lines[:2]) + "\r\n").encode("utf-8"))
            self.assertEqual(harness.uninstall_log_names(log, wait=0), [], "a log that names none")
            log.write_bytes(f"x   {harness.BLOCKED_LOG}- {harness.OTHER_TOOL_UNINSTALL}\r\n".encode("utf-8")
                            + "- \xe9".encode("cp1252"))
            self.assertEqual(harness.uninstall_log_names(log, wait=0), [harness.OTHER_TOOL_UNINSTALL],
                             "a log that is not UTF-8 is still read")

    def test_as_installed_app_is_undone(self):
        had, executable = hasattr(sys, "frozen"), sys.executable
        with harness.as_installed_app(Path("C:/Programs/BIO-CE/BIO-CE.exe")):
            self.assertTrue(sys.frozen)
            self.assertEqual(sys.executable, str(Path("C:/Programs/BIO-CE/BIO-CE.exe")))
        self.assertEqual((hasattr(sys, "frozen"), sys.executable), (had, executable))
        with harness.as_installed_app(None):
            self.assertEqual((hasattr(sys, "frozen"), sys.executable), (had, executable))

    def test_the_predicates(self):
        good = {"active": True, "matches": True, "token_matches": True, "blocked": False, "token_sha256": "a"}
        self.assertTrue(harness.working(good, "a"))
        self.assertFalse(harness.working(good, "b"), "another stored token")
        self.assertFalse(harness.blocked(good))
        gone = dict(good, matches=False, token_matches=False, blocked=True)
        self.assertTrue(harness.blocked(gone))
        self.assertFalse(harness.working(gone))
        self.assertFalse(harness.blocked(dict(gone, active=False)), "disconnected is not blocked")
        self.assertFalse(harness.blocked(dict(gone, blocked=False)), "reissued is not blocked")


class OtherToolFlowTests(unittest.TestCase):
    """The helpers U3 uses, in the order the release E2E uses them, on a scratch installation."""

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-e2e-other-")
        self.addCleanup(temp.cleanup)
        self.local = Path(temp.name) / "local"
        self.paths = AppDataPaths.under(self.local / "BIO-CE")
        service = DesktopMemoryService(self.paths.user_database)
        service.add(title="배포 일정", content="배포는 매주 금요일 오후에 진행한다.", source_ref="user-input")
        service.close()
        # The installation the uninstaller looks at (its program is only a placeholder; the server runs from source).
        self.app_dir = self.local / "Programs" / "BIO-CE"
        (self.app_dir / "MCP").mkdir(parents=True)
        (self.app_dir / "MCP" / "BIO-CE-MCP.exe").write_bytes(b"synthetic mcp placeholder")
        self.where = {"database": self.paths.user_database, "data_root": self.paths.root}

    def test_create_use_uninstall_block_reissue(self):
        program = Path(sys.executable)
        tool = harness.other_tool("create", program, name=harness.OTHER_TOOL_UNINSTALL, **self.where)
        command, args, env = harness.snippet_server(tool["snippet"])
        self.assertEqual(Path(command), program)
        self.assertEqual(args[:3], ["-m", "bio_ce", "mcp-stdio"], "a source checkout's snippet")
        self.assertEqual(env, {"BIO_CE_CONNECTION_TOKEN": tool["token"]})
        state = harness.token_state(tool["connection_id"], tool["token"], database=self.paths.user_database)
        self.assertTrue(harness.working(state))
        search = asyncio.run(asyncio.wait_for(harness.snippet_search(tool["snippet"]), timeout=120))
        self.assertIn("배포 일정", search["titles"], search)
        self.assertEqual(harness.snippet_start(tool["snippet"])["exit"], 0, "the token is taken at the start")

        # What BIO-CE-MCP.exe disconnect-all runs when the uninstaller starts it.
        env = dict(os.environ, LOCALAPPDATA=str(self.local))
        report = self.local / "report.txt"
        self.assertEqual(host_setup.uninstall_disconnect(self.app_dir, env, report=report), 0)
        self.assertEqual(report.read_bytes(), f"- {harness.OTHER_TOOL_UNINSTALL}\r\n".encode("utf-8"))
        state = harness.token_state(tool["connection_id"], tool["token"], database=self.paths.user_database)
        self.assertTrue(harness.blocked(state), state)
        refused = harness.snippet_start(tool["snippet"])
        self.assertEqual(refused["exit"], 3, refused)

        again = harness.other_tool("reissue", program, connection_id=tool["connection_id"], **self.where)
        self.assertEqual(again["connection_id"], tool["connection_id"])
        self.assertNotEqual(again["token"], tool["token"])
        state = harness.token_state(again["connection_id"], again["token"], database=self.paths.user_database)
        self.assertTrue(harness.working(state), state)
        search = asyncio.run(asyncio.wait_for(harness.snippet_search(again["snippet"]), timeout=120))
        self.assertIn("배포 일정", search["titles"], search)
        old = harness.token_state(tool["connection_id"], tool["token"], database=self.paths.user_database)
        self.assertFalse(old["matches"] or old["blocked"])
        self.assertEqual(harness.snippet_start(tool["snippet"])["exit"], 3, "the old token is refused")

        harness.other_tool("disconnect", program, connection_id=again["connection_id"], **self.where)
        self.assertEqual(harness.snippet_start(again["snippet"])["exit"], 3, "a disconnected one too")


if __name__ == "__main__":
    unittest.main()
