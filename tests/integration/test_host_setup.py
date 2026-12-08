# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Design R2 §13 D22 (owner 2026-11-21): connecting an AI tool sets up everything, all or nothing, and
disconnecting takes it all away.

In a sandbox profile, with each tool's CLI simulated (it edits the same files the real one does):

- connect all: the server entry, the session hooks, BIO CE's tool approvals, the memory skill, Auto memory with
  Curated saving; the Claude desktop app gets what it supports and says what it doesn't;
- a memory saved through the connection is recalled by the session hook;
- disconnect: every host file is byte for byte what it was before connecting; when another program changed a file
  meanwhile, only our items leave it;
- a failure at each step leaves nothing half connected: the files are as before and no grant is active;
- a connection made before (Read only, no hooks, collect saving) keeps its settings until "switch to automatic",
  which then sets up the rest."""

from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from bio_ce import claude_desktop, host_hooks, host_setup, memory_skill
from bio_ce.auto_memory import AutoMemoryWriter
from bio_ce.connections import DESKTOP, MCPConnectionError, MCPConnectionManager
from bio_ce.control_store import MODE_AUTO_MEMORY, MODE_READ_ONLY, AccessDenied
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

SCOPE = MemoryScope("bio-ce-personal", "default")
CLAUDE_JSON = {"numStartups": 7, "mcpServers": {"other": {"type": "stdio", "command": "other.exe", "args": []}}}
CLAUDE_SETTINGS = {"theme": "dark", "permissions": {"allow": ["Bash(git status)"]}}
CODEX_CONFIG = 'model = "example"\r\n\r\n[mcp_servers.other]\r\ncommand = "other.exe"\r\nargs = []\r\n'
DESKTOP_CONFIG = {"globalShortcut": "Ctrl+Space", "mcpServers": {"other": {"command": "other.exe", "args": []}}}


_BIO_CE_TABLE = re.compile(r"^\[mcp_servers\.bio-ce(\]|\.)")


def _codex_remove(text: str) -> str:
    """What the real ``codex mcp remove bio-ce`` (0.166) leaves, observed 2026-12-05 in an isolated CODEX_HOME:
    every ``[mcp_servers.bio-ce…]`` table goes, with the comment and blank lines
    just before each of its headers (a value such as ``omit_tools_from = ["code_mode"]`` inside does not end it); the
    rest is kept as it was. (Until 2026-12-05 a regular expression here stopped at the first ``[`` inside the table.)"""
    out: list[str] = []
    pending: list[str] = []  # comment and blank lines whose table is not known yet
    skipping = False
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith("["):
            if _BIO_CE_TABLE.match(stripped):
                pending, skipping = [], True
                continue
            out.extend(pending)
            pending, skipping = [], False
            out.append(line)
        elif skipping:
            continue
        elif not stripped or stripped.startswith("#"):
            pending.append(line)
        else:
            out.extend(pending)
            pending = []
            out.append(line)
    if not skipping:
        out.extend(pending)
    result = "".join(out)
    body = result.rstrip("\r\n")
    return body + ("\r\n" if "\r\n" in result else "\n") if body else ""


class FakeHosts(MCPConnectionManager):
    """Claude Code's and Codex's ``mcp add / remove / get`` and ``--version``, editing the sandbox files."""

    fail_cli: str | None = None  # "add" or "remove": that command fails

    def _find_cli(self, host: str) -> Path | None:
        return Path(f"{host}.exe")

    def _run_cli(self, host, args):
        args = tuple(args)
        done = subprocess.CompletedProcess(args, 0, "", "")
        if args == ("--version",):
            return subprocess.CompletedProcess(args, 0, "codex-cli 0.166.0\n", "")
        path = self._config_path(host)
        if args[:2] == ("mcp", "get"):
            return done
        if args[:2] == ("mcp", "add"):
            if self.fail_cli == "add":
                return subprocess.CompletedProcess(args, 1, "", "refused")
            split = args.index("--")
            command, server_args = args[split + 1], list(args[split + 2:])
            key, value = args[args.index("--env" if host == "codex" else "-e") + 1].split("=", 1)
            if host == "codex":
                text = path.read_text(encoding="utf-8") if path.exists() else ""
                text = text.rstrip("\r\n") + (
                    f"\n\n[mcp_servers.bio-ce]\ncommand = {json.dumps(command)}\nargs = {json.dumps(server_args)}\n"
                    f'\n[mcp_servers.bio-ce.env]\n{key} = "{value}"\n')
                path.write_text(text, encoding="utf-8")
            else:
                data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
                data.setdefault("mcpServers", {})["bio-ce"] = {"type": "stdio", "command": command,
                                                              "args": server_args, "env": {key: value}}
                path.write_text(json.dumps(data, indent=2), encoding="utf-8")
            return done
        if args[:2] == ("mcp", "remove"):
            if self.fail_cli == "remove":
                return subprocess.CompletedProcess(args, 1, "", "refused")
            if host == "codex":
                path.write_text(_codex_remove(path.read_text(encoding="utf-8")), encoding="utf-8")
            else:
                data = json.loads(path.read_text(encoding="utf-8"))
                data["mcpServers"].pop("bio-ce", None)
                path.write_text(json.dumps(data, indent=2), encoding="utf-8")
            return done
        raise AssertionError(f"unexpected CLI call {args}")


def digest(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


class HostSetupTests(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory(prefix="bio-ce-setup-")
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        self.database = root / "data" / "memories.sqlite3"
        store = SQLiteMemoryStore(self.database)
        store.add(SCOPE, title="Seed", content="synthetic setup test seed",
                  source=SourceProvenance("fixture", "fixture:setup"))
        store.close()
        self.home = root / "home"
        for name in ("home", "codex", "claude", "appdata/Claude"):
            (root / name).mkdir(parents=True)
        self.env = dict(os.environ, USERPROFILE=str(self.home), HOME=str(self.home), CODEX_HOME=str(root / "codex"),
                        CLAUDE_CONFIG_DIR=str(root / "claude"), APPDATA=str(root / "appdata"))
        self.manager = FakeHosts(self.database, root / "local", env=self.env, sdk_verifier=lambda *_args: None)
        self.addCleanup(self.manager.close)
        (root / "claude" / ".claude.json").write_text(json.dumps(CLAUDE_JSON, indent=2), encoding="utf-8")
        (root / "claude" / "settings.json").write_text(json.dumps(CLAUDE_SETTINGS, indent=4), encoding="utf-8")
        (root / "codex" / "config.toml").write_bytes(CODEX_CONFIG.encode("utf-8"))
        desktop = self.manager.desktop_config_path()
        if desktop is not None:
            desktop.parent.mkdir(parents=True, exist_ok=True)
            desktop.write_text(json.dumps(DESKTOP_CONFIG, indent=2), encoding="utf-8")

    def files(self, host: str) -> dict[Path, str | None]:
        return {path: digest(path) for path in host_setup.host_files(self.manager, host)}

    def hosts(self):
        found = ["claude", "codex"]
        if self.manager.desktop_config_path() is not None and self.manager.status(DESKTOP).installed:
            found.append(DESKTOP)
        return found

    def assert_set_up(self, host: str) -> None:
        status = self.manager.status(host)
        self.assertTrue(status.connected, host)
        self.assertEqual(status.mode, MODE_AUTO_MEMORY, host)
        self.assertEqual(self.manager.connection_settings(host)["save_mode"], "curated", host)
        if host == DESKTOP:
            return
        self.assertTrue(status.hooks_installed, host)
        self.assertEqual(status.skill, memory_skill.CURRENT, host)
        self.assertTrue(host_hooks.tool_approval_enabled(host, host_hooks.tool_approval_path(host, self.env)), host)

    def test_connect_all_sets_up_everything_each_tool_supports(self):
        for host in self.hosts():
            with self.subTest(host=host):
                result = host_setup.connect_all(self.manager, host, approved=True)
                self.assertTrue(result.ok, result)
                self.assert_set_up(host)
                states = {step.name: step.state for step in result.steps}
                if host == DESKTOP:
                    self.assertEqual(states, {"register": "done", "auto_memory": "done", "recall": "unsupported",
                                              "skill": "unsupported"})
                else:
                    self.assertEqual(set(states.values()), {"done"})
        claude = json.loads((Path(self.env["CLAUDE_CONFIG_DIR"]) / ".claude.json").read_text(encoding="utf-8"))
        self.assertEqual(claude["mcpServers"]["other"], CLAUDE_JSON["mcpServers"]["other"], "others stay")
        codex = tomllib.loads((Path(self.env["CODEX_HOME"]) / "config.toml").read_text(encoding="utf-8"))
        self.assertEqual(codex["mcp_servers"]["other"]["command"], "other.exe")

    def test_a_memory_saved_through_the_connection_is_recalled_by_the_hook(self):
        host_setup.connect_all(self.manager, "claude", approved=True)
        entry = self.manager._read_entry("claude")
        connection = entry["args"][entry["args"].index("--connection") + 1]
        writer = AutoMemoryWriter(self.database, self.manager.control, scope=SCOPE, connection_id=connection)
        saved = writer.create(title="Editor theme", content="The user edits in helix with a dark theme.",
                              category="preference", confidence="high", evidence="user_stated")
        self.assertEqual(saved["status"], "created", "said by the user: saved at once (Curated)")
        out = io.StringIO()
        code = host_hooks.run_hook(host_hooks.HookRequest("session-start", "claude", self.database, connection,
                                                          self.manager._entry_token(entry)),
                                   io.StringIO(json.dumps({"session_id": "s1", "cwd": "C:/work"})), out)
        self.assertEqual(code, 0)
        self.assertIn("Editor theme", out.getvalue())
        guess = writer.create(title="Maybe tea", content="The user might like tea.", category="preference",
                              confidence="medium", evidence="inferred")
        # Rule change, v0.5 V4b (BIO_CE_V05_MODEL.md §1.1): a guess is refused with "ask the user" (it used to wait
        # for review).
        self.assertEqual((guess["status"], guess["code"]), ("refused", "needs_user_confirmation"))

    def test_disconnect_puts_every_file_back_byte_for_byte(self):
        for host in self.hosts():
            with self.subTest(host=host):
                before = self.files(host)
                self.assertTrue(host_setup.connect_all(self.manager, host, approved=True).ok)
                self.assertNotEqual(self.files(host), before)
                host_setup.disconnect_all(self.manager, host, approved=True)
                self.assertEqual(self.files(host), before)
                self.assertFalse(self.manager.status(host).connected)
                self.assertFalse(any(grant.host == host for grant in self.manager.control.grants()))

    def test_a_file_changed_meanwhile_loses_only_our_items(self):
        self.assertTrue(host_setup.connect_all(self.manager, "claude", approved=True).ok)
        settings = Path(self.env["CLAUDE_CONFIG_DIR"]) / "settings.json"
        data = json.loads(settings.read_text(encoding="utf-8"))
        data["theme"] = "light"  # the user changed something else meanwhile
        settings.write_text(json.dumps(data, indent=2), encoding="utf-8")
        result = host_setup.disconnect_all(self.manager, "claude", approved=True)
        self.assertIn(str(settings), result.changed_meanwhile)
        after = json.loads(settings.read_text(encoding="utf-8"))
        self.assertEqual(after["theme"], "light")
        self.assertEqual(after["permissions"]["allow"], ["Bash(git status)"])
        self.assertNotIn("hooks", after)

    def test_a_failure_at_each_step_leaves_nothing_half_connected(self):
        failures = {
            "register": lambda: patch.object(self.manager, "fail_cli", "add"),
            "auto_memory": lambda: patch.object(self.manager, "_sync_tool_approval",
                                                side_effect=MCPConnectionError("approvals locked")),
            "recall": lambda: patch.object(host_hooks, "install_hooks", side_effect=OSError("settings locked")),
            "skill": lambda: patch.object(memory_skill, "render", side_effect=OSError("skill locked")),
        }
        for step, failing in failures.items():
            for host in ("claude", "codex"):
                with self.subTest(step=step, host=host):
                    before = self.files(host)
                    with failing():
                        result = host_setup.connect_all(self.manager, host, approved=True)
                    self.assertFalse(result.ok)
                    self.assertEqual(result.failed_step, step)
                    self.assertTrue(result.reason)
                    self.assertEqual(self.files(host), before, "every file as before")
                    self.assertFalse(self.manager.status(host).connected)
                    self.assertFalse(any(grant.active and grant.host == host
                                         for grant in self.manager.control.grants()))

    def test_an_earlier_connection_keeps_its_settings_until_switched(self):
        self.manager.connect("claude", approved=True)
        self.manager.set_mode("claude", MODE_READ_ONLY)
        self.manager.set_connection_settings("claude", save_mode="collect")
        status = self.manager.status("claude")
        self.assertEqual((status.mode, status.hooks_installed), (MODE_READ_ONLY, False), "nothing changed for it")
        result = host_setup.connect_all(self.manager, "claude", approved=True)  # "switch to automatic"
        self.assertTrue(result.ok, result)
        self.assertEqual(result.steps[0].state, "already")
        self.assert_set_up("claude")
        self.assertEqual(self.manager.status("claude").connection_id, status.connection_id, "the same connection")

    def test_a_failed_switch_puts_the_earlier_settings_back(self):
        self.manager.connect("claude", approved=True)
        self.manager.set_mode("claude", MODE_READ_ONLY)
        self.manager.set_connection_settings("claude", save_mode="collect")
        before = self.files("claude")
        with patch.object(host_hooks, "install_hooks", side_effect=OSError("settings locked")):
            result = host_setup.connect_all(self.manager, "claude", approved=True)
        self.assertFalse(result.ok)
        status = self.manager.status("claude")
        self.assertTrue(status.connected, "the earlier connection stays")
        self.assertEqual(status.mode, MODE_READ_ONLY)
        self.assertEqual(self.manager.connection_settings("claude")["save_mode"], "collect")
        self.assertEqual(self.files("claude"), before)

    def test_an_unfinished_setup_is_put_back_before_the_next_one(self):
        before = self.files("codex")
        journal = host_setup.Journal.begin(self.manager, "codex", host_setup.host_files(self.manager, "codex"))
        config = Path(self.env["CODEX_HOME"]) / "config.toml"
        config.write_text(config.read_text(encoding="utf-8") + "\n# half written by a closed app\n", encoding="utf-8")
        journal.note_after()  # the app was closed here
        with patch.object(self.manager, "fail_cli", "add"):
            host_setup.connect_all(self.manager, "codex", approved=True)
        self.assertEqual(self.files("codex"), before)

    def test_uninstall_disconnects_every_tool_that_starts_this_installation(self):
        """D22-6: the uninstaller runs ``BIO-CE-MCP.exe disconnect-all --app-dir <install folder>`` first."""
        root = Path(self.env["USERPROFILE"]).parent
        app_dir = root / "Programs" / "BIO-CE"
        (app_dir / "MCP").mkdir(parents=True)
        (app_dir / "MCP" / "BIO-CE-MCP.exe").write_bytes(b"synthetic")
        local = root / "localappdata"
        data = local / "BIO-CE" / "data" / "memories.sqlite3"
        SQLiteMemoryStore(data).close()
        env = dict(self.env, LOCALAPPDATA=str(local))
        installed = FakeHosts(data, local / "BIO-CE", env=env, sdk_verifier=lambda *_args: None,
                              server_executable=app_dir / "MCP" / "BIO-CE-MCP.exe")
        self.addCleanup(installed.close)
        before = {host: {path: digest(path) for path in host_setup.host_files(installed, host)}
                  for host in ("claude", "codex")}
        for host in ("claude", "codex"):
            self.assertTrue(host_setup.connect_all(installed, host, approved=True).ok)
        # Owner 2026-12-08 (B): an "Other AI tool" connection next to them.
        other, made = installed.create_other_connection("Gemini CLI")
        builtin = {host: installed.status(host).connection_id for host in ("claude", "codex")}
        hashes = {host: self.token_hash(installed, cid) for host, cid in builtin.items()}
        installed.close()
        from bio_ce import host_check

        self.assertTrue(host_check.references(app_dir, env), "positive control: the tools start this program")
        report = root / "report.txt"
        self.assertEqual(host_setup.uninstall_disconnect(app_dir, env, report=report), 0)
        self.assertEqual(host_check.references(app_dir, env), 0)
        for host in ("claude", "codex"):
            self.assertEqual({path: digest(path) for path in host_setup.host_files(installed, host)}, before[host])
            # 1.1.0's way, unchanged: the built-in connection is revoked; its token is not blocked or replaced.
            grant = installed.control.grant(builtin[host])
            self.assertFalse(grant.active, host)
            self.assertEqual(self.token_hash(installed, builtin[host]), hashes[host], host)
            self.assertNotIn("token_blocked", installed.control.connection_notes(builtin[host]))
        self.assertTrue(installed.control.grant(other.connection_id).active, "the other tool's card stays")
        self.assertIn("token_blocked", installed.control.connection_notes(other.connection_id))
        with self.assertRaises(AccessDenied):
            installed.control.authenticate(other.connection_id, made.env_value)
        self.assertEqual(report.read_bytes(), b"- Gemini CLI\r\n")
        installed.close()
        report.unlink()
        self.assertEqual(host_setup.uninstall_disconnect(root / "Other", env, report=report), 0,
                         "another installation: nothing")
        self.assertFalse(report.exists())

    @staticmethod
    def token_hash(manager, connection_id: str) -> str:
        return manager.control._connection.execute("SELECT token_sha256 FROM connections WHERE connection_id = ?",
                                                   (connection_id,)).fetchone()[0]

    def test_reconnecting_a_builtin_tool_starts_without_the_other_program_note(self):
        """E2 (owner 2026-12-08): the card's "another program" notice goes when the tool is connected again."""
        from bio_ce.webview.bridge import Bridge

        self.assertTrue(host_setup.connect_all(self.manager, "claude", approved=True).ok)
        first = self.manager.status("claude").connection_id
        self.assertEqual(self.manager.control.note_client(first, {"name": "grok-cli"}, host="claude"), "mismatch")
        self.assertEqual(Bridge._mismatch_client(self.manager.control, first)["name"], "grok-cli")
        host_setup.disconnect_all(self.manager, "claude", approved=True)
        self.assertTrue(host_setup.connect_all(self.manager, "claude", approved=True).ok)
        again = self.manager.status("claude").connection_id
        self.assertNotEqual(again, first)
        self.assertIsNone(Bridge._mismatch_client(self.manager.control, again))

    def test_consent_is_required(self):
        from bio_ce.connections import MCPConnectionConsentRequired

        with self.assertRaises(MCPConnectionConsentRequired):
            host_setup.connect_all(self.manager, "claude")
        with self.assertRaises(MCPConnectionConsentRequired):
            host_setup.disconnect_all(self.manager, "claude")


if __name__ == "__main__":
    unittest.main()
