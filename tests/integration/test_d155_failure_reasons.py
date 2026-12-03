# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""D-155 (owner 2026-12-03): a failed Connect showed only "오류: " — the bridge read the reason from ``detail`` or
``error``, but host_setup.SetupResult keeps it in ``reason``. The page shows ``result.error`` (BIO.call's toast), so
each kind of failure must reach it, in the screens' language:

- the AI tool's CLI did not answer within 30 seconds (the limit and the roll-back stay as they are);
- the CLI is not installed;
- the CLI ran but did not register BIO CE.

The owner's sweep for the same mistake (item 2) found one more: after an import the bridge read the count from
``saved`` or ``count``, but ImportResult keeps it in ``stored`` (every import said "0 imported"), and a partial import
(``status`` "partial", ``error``) was shown as a success.
"""

from __future__ import annotations

from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.desktop import AppDataPaths, DesktopMemoryService
from bio_ce.importer import ImportResult, ImportService
from bio_ce.webview.bridge import Bridge, Context
from tests.integration.test_host_setup import FakeHosts
from tests.integration.test_webview_bridge import FakeDialogs


class TimingOutHosts(FakeHosts):
    """The real CLI runner, with a CLI that never answers (subprocess.run raises TimeoutExpired)."""

    def _find_cli(self, host):
        return Path(f"C:/fake/{host}.exe")

    def _run_cli(self, host, args):
        return super(FakeHosts, self)._run_cli(host, args)  # MCPConnectionManager._run_cli


class MissingHosts(FakeHosts):
    def _find_cli(self, host):
        return None


class _Fixture(unittest.TestCase):
    language = "ko"

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-d155-")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.paths = AppDataPaths.under(root / "BIO-CE")
        self.service = DesktopMemoryService(self.paths.user_database)
        self.addCleanup(self.service.close)
        self.control = ControlStore(control_database_for(self.paths.user_database))
        self.addCleanup(self.control.close)
        self.control.set_ui_language(self.language)
        for name in ("home", "codex", "claude"):
            (root / name).mkdir()
        (root / "codex" / "config.toml").write_text('model = "example"\n', encoding="utf-8")
        self.env = {"USERPROFILE": str(root / "home"), "HOME": str(root / "home"), "CODEX_HOME": str(root / "codex"),
                    "CLAUDE_CONFIG_DIR": str(root / "claude"), "APPDATA": str(root / "appdata"),
                    "PATH": "", "SYSTEMROOT": "C:\\Windows"}
        self.root = root

    def bridge(self, manager) -> Bridge:
        self.addCleanup(manager.close)
        return Bridge(Context(paths=self.paths, dialogs=FakeDialogs(), service=self.service, control=self.control,
                              connections=manager))

    def manager(self, kind):
        return kind(self.paths.user_database, self.root / "local", env=self.env, sdk_verifier=lambda *_args: None)


class ConnectFailureReasonTests(_Fixture):
    def connect_timing_out(self):
        manager = self.manager(TimingOutHosts)
        calls = []

        def never_answers(command, **kwargs):
            calls.append(kwargs.get("timeout"))
            raise subprocess.TimeoutExpired(command, kwargs.get("timeout"))

        with mock.patch("bio_ce.connections.subprocess.run", never_answers):
            result = self.bridge(manager).connect("codex")
        return manager, result, calls

    def test_a_cli_that_does_not_answer_in_30_seconds_says_so_and_to_press_again(self):
        manager, result, calls = self.connect_timing_out()
        self.assertFalse(result["ok"])
        self.assertTrue(calls and all(timeout == 30 for timeout in calls), f"the limit stays 30 s: {calls}")
        self.assertIn("Codex", result["error"])
        self.assertIn("30초", result["error"])
        self.assertIn("다시", result["error"])
        self.assertFalse(manager.status("codex").connected, "rolled back: nothing connected")

    def test_a_missing_cli_says_it_is_not_installed(self):
        result = self.bridge(self.manager(MissingHosts)).connect("codex")
        self.assertFalse(result["ok"])
        self.assertIn("설치되어 있지 않습니다", result["error"])

    def test_a_cli_that_did_not_register_bio_ce_says_so(self):
        manager = self.manager(FakeHosts)
        manager.fail_cli = "add"
        result = self.bridge(manager).connect("codex")
        self.assertFalse(result["ok"])
        self.assertIn("예상대로 저장하지 않았습니다", result["error"])
        self.assertFalse(manager.status("codex").connected)

    def test_the_page_shows_the_error_it_gets(self):
        """BIO.call shows result.error in the error toast for every ok: false result (no per-screen reading)."""
        from bio_ce.webview import rules
        dom = (rules.SCREEN_FOLDER / "js" / "dom.js").read_text(encoding="utf-8")
        self.assertIn('BIO.t("toast.error", { message: result.error || "" })', dom)


class EnglishTimeoutTests(_Fixture):
    language = "en"

    def test_the_timeout_reason_in_english(self):
        manager = self.manager(TimingOutHosts)
        with mock.patch("bio_ce.connections.subprocess.run",
                        side_effect=lambda command, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(command, 30))):
            result = self.bridge(manager).connect("codex")
        self.assertFalse(result["ok"])
        self.assertIn("Codex did not answer within 30 seconds", result["error"])
        self.assertIn("again", result["error"])


class ImportResultTests(_Fixture):
    def commit_returning(self, result: ImportResult) -> dict:
        bridge = self.bridge(self.manager(FakeHosts))
        source = self.root / "list.txt"
        source.write_text("- The user prefers dark mode.\n- The user waters plants on Sundays.\n", encoding="utf-8")
        bridge._ctx.dialogs.ask_open_file = lambda kinds=None: str(source)
        preview = bridge.import_preview("other", "general")
        self.assertTrue(preview["ok"], preview)
        with mock.patch.object(ImportService, "commit", return_value=result):
            return bridge.import_commit(preview["token"])

    def test_the_import_count_is_what_was_stored(self):
        done = self.commit_returning(ImportResult("b1", "complete", 2, 0, {"General": 2}))
        self.assertTrue(done["ok"], done)
        self.assertEqual(done["count"], 2, "every import said 0 before")

    def test_a_partial_import_is_not_shown_as_a_success(self):
        done = self.commit_returning(ImportResult("b2", "partial", 1, 0, {"General": 1}, error="disk I/O error"))
        self.assertFalse(done["ok"], done)
        self.assertIn("1", done["error"])
        self.assertIn("disk I/O error", done["error"])


if __name__ == "__main__":
    unittest.main()
