# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Owner questions 2026-12-05 about "Connect again" (D-159 D1), answered with tests. No product change here.

1. A failure while "Connect again" changes an AI app's settings (Claude app, Claude Code, Codex). Owner rule
   2026-12-05: a failed connect or Connect again ends in "Not connected" with no BIO CE entry; the rest of each
   settings file stays as it was (read in its format), a backup of each file as it was is kept, and Connect works.
2. Uninstall with the data, then install again: the uninstaller takes BIO CE's entries out of every AI app first;
   when one was left behind, the reinstalled app shows it as disconnected and "Connect again" fixes it, if the
   reinstall uses the same folder.
3. The data is there but the connection's grant is not ("access unavailable"). Owner 2026-12-05: the hook tells the
   AI why in one line (code connection_unknown, next step: connect this AI app again), exit code 0; a connection the
   user paused or disconnected, every connection paused, and Grok or Devin: nothing.
4. "Connect again" shows only for an entry that starts exactly this installation's MCP server with this data; a
   working connection (any mode) is never shown as disconnected.

Synthetic data and settings in a scratch folder only; each AI tool's CLI is simulated (test_host_setup.FakeHosts).
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from bio_ce import claude_desktop, host_check, host_hooks, host_setup, memory_skill
from bio_ce.connections import DESKTOP, MCPConnectionConflict, MCPConnectionError
from bio_ce.control_store import MODE_AUTO_MEMORY, MODE_PAUSED, MODE_READ_ONLY
from bio_ce.desktop import DesktopMemoryService, save_privacy_acknowledgement
from tests.integration.test_d159_reconnect_after_folder_removed import HOSTS, _Profile
from tests.integration.test_host_setup import FakeHosts


def _raise(exc):
    def go(*_args, **_kwargs):
        raise exc
    return go


class _Installed(_Profile):
    """The profile with BIO CE installed in ``<scratch>/<folder>/BIO-CE`` (its MCP program a stand-in file)."""

    def __init__(self, case: unittest.TestCase, folder: str = "Programs") -> None:
        super().__init__(case)
        self.install(folder)

    def install(self, folder: str) -> None:
        self.app_dir = self.local.parent / folder / "BIO-CE"
        executable = host_check.server_executable(self.app_dir)
        executable.parent.mkdir(parents=True, exist_ok=True)
        executable.write_bytes(b"synthetic stand-in")

    def open_app(self) -> FakeHosts:
        self.close_app()
        save_privacy_acknowledgement(self.paths.settings_file)
        self.service = DesktopMemoryService(self.paths.user_database)
        self.manager = FakeHosts(self.service.database, self.paths.root, env=self.env,
                                 sdk_verifier=lambda *_args: None,
                                 server_executable=host_check.server_executable(self.app_dir))
        return self.manager


def _stale_profile(case: unittest.TestCase) -> tuple[_Installed, FakeHosts]:
    """Every AI tool connected, the data folder removed by hand, the app opened again: every card says
    disconnected."""
    profile = _Installed(case)
    case.addCleanup(profile.close_app)
    manager = profile.open_app()
    for host in HOSTS:
        case.assertTrue(host_setup.connect_all(manager, host, approved=True).ok, host)
    profile.close_app()
    shutil.rmtree(profile.paths.root)
    manager = profile.open_app()
    for host in HOSTS:
        case.assertTrue(manager.status(host).stale, host)
    return profile, manager


# Question 1 --------------------------------------------------------------------------------------------------------
# Owner rule 2026-12-05: "connecting or connecting again, a failure ends in 'Not connected' with no BIO CE entry".
# What must hold after a failed Connect again, at every failure point of each AI app (13 in all):
#   (a) every settings file still reads in its app's format (JSON, TOML), and without BIO CE's own entry, hooks,
#       approvals and skill its content is what it was before the button was pressed (indentation and line endings
#       may differ);
#   (b) a backup of each file as it was before the button was pressed is kept (connections/backups), same bytes;
#   (c) pressing Connect afterwards connects normally.

CLI_FAILURES = {
    "register: removing the old entry": lambda m: patch.object(m, "fail_cli", "remove"),
    "register: adding the new entry": lambda m: patch.object(m, "fail_cli", "add"),
    "auto_memory": lambda m: patch.object(m, "set_connection_settings", side_effect=MCPConnectionError("locked")),
    "recall": lambda m: patch.object(host_hooks, "install_hooks", side_effect=OSError("settings locked")),
    # The old skill file is "kept_modified" after the data went (its mode is unknown), so render is not reached:
    # the step itself fails here.
    "skill": lambda m: patch.object(m, "install_memory_skill", side_effect=OSError("skill locked")),
}


def _first_write_fails():
    """The Claude app's settings file is locked for the first write only (a later write, putting things back,
    works)."""
    original = claude_desktop.write_atomically
    calls = []

    def write(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("settings locked")
        return original(*args, **kwargs)
    return patch.object(claude_desktop, "write_atomically", write)


DESKTOP_FAILURES = {
    "register: writing the settings": lambda m: _first_write_fails(),
    "register: checking the new entry": lambda m: patch.object(m, "_sdk_verifier",
                                                               _raise(RuntimeError("probe failed"))),
    "auto_memory": lambda m: patch.object(m, "set_connection_settings", side_effect=MCPConnectionError("locked")),
}
FAILURE_POINTS = [(host, step, failing) for host, failures in (("claude", CLI_FAILURES), ("codex", CLI_FAILURES),
                                                               (DESKTOP, DESKTOP_FAILURES))
                  for step, failing in failures.items()]


def _prune(value):
    """Empty tables and lists left by taking BIO CE's items out count as absent."""
    if isinstance(value, dict):
        pruned = {key: _prune(item) for key, item in value.items()}
        return {key: item for key, item in pruned.items() if item not in ({}, [])}
    if isinstance(value, list):
        return [_prune(item) for item in value if _prune(item) not in ({}, [])]
    return value


def _without_bio_ce(path: Path, executable: str):
    """The file's content read in its app's format, without BIO CE's own entry, hooks and approvals. None for BIO CE's
    own files (the skill). An absent settings file reads as empty."""
    name = path.name
    if name in ("SKILL.md", "AGENTS.md"):
        return None
    raw = path.read_text(encoding="utf-8") if path.exists() else ""
    data = (tomllib.loads(raw) if name.endswith(".toml") else json.loads(raw)) if raw.strip() else {}
    if name.endswith(".toml"):
        data.get("mcp_servers", {}).pop("bio-ce", None)
    else:
        data.get("mcpServers", {}).pop("bio-ce", None)
        allow = data.get("permissions", {}).get("allow")
        if isinstance(allow, list):
            data["permissions"]["allow"] = [item for item in allow if not str(item).startswith("mcp__bio-ce__")]
        needle = json.dumps(executable)[1:-1]  # the program's path as it is written inside JSON text

        for event, groups in list((data.get("hooks") or {}).items()):
            kept = [dict(group, hooks=[hook for hook in group.get("hooks", []) if needle not in json.dumps(hook)])
                    for group in groups]
            data["hooks"][event] = [group for group in kept if group["hooks"]]  # a group of only ours goes
    return _prune(data)


class ConnectAgainFailureTests(unittest.TestCase):
    """Question 1, under the owner's rule of 2026-12-05."""

    def test_the_fake_codex_cli_removes_as_the_real_one(self):
        # Observed with the real Codex CLI 0.166 in an isolated CODEX_HOME: the whole bio-ce table goes,
        # with the comment and blank lines before its headers, and a "[" inside a value does not end it.
        from tests.integration.test_host_setup import _codex_remove

        kept = '# mine\nmodel = "x"\n\n[mcp_servers.other]\ncommand = "o.exe"\nargs = ["--x"]\n'
        ours = ('\n[mcp_servers.bio-ce]\n# Added by BIO CE: code mode.\nomit_tools_from = ["code_mode"]\n'
                'command = "b.exe"\nargs = ["mcp-stdio"]\n\n[mcp_servers.bio-ce.env]\nBIO_CE_CONNECTION_TOKEN = "t"\n'
                '\n# Added by BIO CE: approve.\n[mcp_servers.bio-ce.tools.bio_memory_read]\napproval_mode = "approve"\n')
        self.assertEqual(_codex_remove(kept + ours), kept)  # byte for byte, as observed
        tail = '\n[mcp_servers.z]\ncommand = "z.exe"\n'
        self.assertEqual(tomllib.loads(_codex_remove(kept + ours + tail)), tomllib.loads(kept + tail))

    def test_a_failure_at_each_point_keeps_the_rest_and_a_backup_and_connect_works(self):
        for host, step, failing in FAILURE_POINTS:
            with self.subTest(host=host, step=step):
                profile, manager = _stale_profile(self)
                executable = str(host_check.server_executable(profile.app_dir))
                files = host_setup.host_files(manager, host)
                before = {path: path.read_bytes() if path.exists() else None for path in files}
                with failing(manager):
                    result = host_setup.connect_all(manager, host, approved=True)
                self.assertFalse(result.ok, "the failure was injected")
                # (a) readable, and the rest as before
                for path in files:
                    rest_after = _without_bio_ce(path, executable)  # raises if the file does not read any more
                    rest_before = _rest_of(before[path], path.name, executable)
                    self.assertEqual(rest_after, rest_before, f"(a) {path.name}")
                # (b) a backup of each changed file, as it was before the button was pressed
                backups = profile.paths.root / "connections" / "backups"
                kept = {item.read_bytes() for item in backups.iterdir()} if backups.is_dir() else set()
                for path in files:
                    now = path.read_bytes() if path.exists() else None
                    if before[path] is not None and now != before[path]:
                        self.assertIn(before[path], kept, f"(b) no backup of {path.name} as it was before")
                # (c) Connect works afterwards
                again = host_setup.connect_all(manager, host, approved=True)
                self.assertTrue(again.ok, f"(c) {again}")
                status = manager.status(host)
                self.assertEqual((status.connected, status.stale, status.configuration_conflict), (True, False, False))
                if host != DESKTOP:
                    self.assertTrue(status.hooks_installed)
                profile.close_app()

    def test_after_a_failure_the_card_says_not_connected_without_a_bio_ce_entry(self):
        # The owner's rule; except where removing the old entry is what failed (the AI tool's CLI refused): the old
        # entry is then still there and the card still says disconnected.
        for host, step, failing in FAILURE_POINTS:
            with self.subTest(host=host, step=step):
                profile, manager = _stale_profile(self)
                with failing(manager):
                    self.assertFalse(host_setup.connect_all(manager, host, approved=True).ok)
                status = manager.status(host)
                if step == "register: removing the old entry":
                    self.assertTrue(status.stale)
                else:
                    self.assertIsNone(profile.entry(host))
                    self.assertEqual((status.connected, status.stale, status.configuration_conflict),
                                     (False, False, False))
                profile.close_app()


def _rest_of(content: bytes | None, name: str, executable: str):
    """``_without_bio_ce`` for a file's earlier bytes (None: the file was not there)."""
    with tempfile.TemporaryDirectory(prefix="bio-ce-rest-") as folder:
        path = Path(folder) / name
        if content is not None:
            path.write_bytes(content)
        return _without_bio_ce(path, executable)


# Question 2 --------------------------------------------------------------------------------------------------------

class UninstallWithDataThenReinstallTests(unittest.TestCase):
    def connected(self) -> _Installed:
        profile = _Installed(self)
        self.addCleanup(profile.close_app)
        manager = profile.open_app()
        for host in HOSTS:
            self.assertTrue(host_setup.connect_all(manager, host, approved=True).ok, host)
        profile.close_app()
        mask = host_check.references(profile.app_dir, profile.env)
        for bit in (host_check.CODEX_MCP, host_check.CLAUDE_MCP, host_check.CLAUDE_DESKTOP_MCP):
            self.assertTrue(mask & bit, f"positive control: mask {mask} has {bit}")
        return profile

    def remove_data_and_reinstall(self, profile: _Installed, folder: str = "Programs") -> FakeHosts:
        shutil.rmtree(profile.paths.root)  # "also remove BIO CE local data": DelTree of %LOCALAPPDATA%\BIO-CE
        shutil.rmtree(profile.app_dir)
        profile.install(folder)
        return profile.open_app()

    def test_the_uninstaller_takes_every_entry_out_first_and_the_reinstall_starts_clean(self):
        profile = self.connected()
        # InitializeUninstall: BIO-CE-MCP.exe disconnect-all --app-dir <install folder>, before anything is removed.
        self.assertEqual(host_setup.uninstall_disconnect(profile.app_dir, profile.env), 0)
        self.assertEqual(host_check.references(profile.app_dir, profile.env), 0, "no AI tool starts it any more")
        manager = self.remove_data_and_reinstall(profile)
        for host in HOSTS:
            with self.subTest(host=host):
                self.assertIsNone(profile.entry(host))
                status = manager.status(host)
                self.assertEqual((status.connected, status.stale, status.configuration_conflict),
                                 (False, False, False), "plain 'Not connected' with the Connect button")
                self.assertTrue(host_setup.connect_all(manager, host, approved=True).ok)

    def test_an_entry_left_behind_shows_disconnected_after_a_reinstall_in_the_same_folder(self):
        profile = self.connected()  # the uninstaller could not take them out (the user chose "uninstall anyway")
        manager = self.remove_data_and_reinstall(profile)
        for host in HOSTS:
            with self.subTest(host=host):
                status = manager.status(host)
                self.assertTrue(status.stale, status)
                self.assertFalse(status.configuration_conflict)
                self.assertTrue(host_setup.connect_all(manager, host, approved=True).ok)
                self.assertTrue(manager.status(host).connected)

    def test_an_entry_left_behind_is_another_programs_entry_after_a_reinstall_in_another_folder(self):
        # The rule of question 4: only an entry that starts exactly this installation's MCP server is BIO CE's to
        # replace. An entry that starts the removed installation's program is a conflict (no button): reported
        # 2026-12-05, the user then has to remove it in the AI app's settings by hand.
        profile = self.connected()
        manager = self.remove_data_and_reinstall(profile, folder="Other Programs")
        for host in HOSTS:
            with self.subTest(host=host):
                status = manager.status(host)
                self.assertEqual((status.connected, status.stale, status.configuration_conflict), (False, False, True))
                with self.assertRaises(MCPConnectionConflict):
                    manager.connect(host, approved=True)


# Question 3 --------------------------------------------------------------------------------------------------------

class HookWithoutTheGrantTests(unittest.TestCase):
    def setUp(self) -> None:
        self.profile, self.manager = _stale_profile(self)  # data there, the entries' grants are not

    def run_hook(self, host: str) -> tuple[int, str]:
        entry = self.profile.entry(host)
        connection = entry["args"][entry["args"].index("--connection") + 1]
        token = entry["env"]["BIO_CE_CONNECTION_TOKEN"]
        out = io.StringIO()
        request = host_hooks.HookRequest("session-start", host, self.profile.paths.user_database, connection, token,
                                         None, None)
        # What Claude Code sends (permission_mode is one of its marker fields). Without any marker, and without
        # CLAUDECODE in the environment (CI has none; a run inside a Claude Code session has it), the hook writes its
        # names-only "no-claude-marker" diagnostic line (owner 2026-11-28) — not the notice's doing (release-
        # qualification 47483389730 failed on that).
        payload = {"session_id": "s1", "cwd": "C:\\", "permission_mode": "default"}
        code = host_hooks.run_hook(request, io.StringIO(json.dumps(payload)), out)
        return code, out.getvalue()

    def files_in_data(self) -> dict[str, int]:
        return {str(path): path.stat().st_size for path in self.profile.paths.root.rglob("*") if path.is_file()}

    def test_an_unknown_connection_gets_one_line_and_nothing_is_written(self):
        # Owner 2026-12-05 (question 3, D2 conditions): the data does not accept this connection -> one line with
        # the reason and the next step, exit code 0, nothing written.
        for host in ("claude", "codex"):
            with self.subTest(host=host):
                before = self.files_in_data()
                code, out = self.run_hook(host)
                self.assertEqual(code, 0)
                context = json.loads(out)["hookSpecificOutput"]["additionalContext"]
                self.assertNotIn("\n", context)
                self.assertLess(len(context), 500)
                self.assertIn("connection_unknown", context)
                self.assertIn("connect this AI app again", context)
                self.assertEqual(self.files_in_data(), before)

    def test_under_grok_or_devin_nothing(self):
        for marker in ("GROK_HOOK_EVENT", "DEVIN_PROJECT_DIR"):
            with self.subTest(marker=marker), patch.dict(os.environ, {marker: "1"}):
                self.assertEqual(self.run_hook("claude"), (0, ""))

    def test_while_every_connection_is_paused_nothing(self):
        # "Pause all AI access" pressed (another AI app is connected and paused): an unknown connection says nothing.
        self.assertTrue(host_setup.connect_all(self.manager, DESKTOP, approved=True).ok)
        self.assertGreater(self.manager.control.pause_all(), 0)
        for host in ("claude", "codex"):
            with self.subTest(host=host):
                self.assertEqual(self.run_hook(host), (0, ""))


class HookOfAKnownConnectionTurnedOffTests(unittest.TestCase):
    """The connections the user turned off stay quiet (owner 2026-12-05): paused, or disconnected (revoked) while the
    AI app's file still names it."""

    def setUp(self) -> None:
        self.profile = _Installed(self)
        self.addCleanup(self.profile.close_app)
        self.manager = self.profile.open_app()
        for host in ("claude", "codex"):
            self.assertTrue(host_setup.connect_all(self.manager, host, approved=True).ok)

    def run_hook(self, host: str) -> tuple[int, str]:
        return HookWithoutTheGrantTests.run_hook(self, host)

    def test_a_paused_connection_says_nothing(self):
        for host in ("claude", "codex"):
            with self.subTest(host=host):
                self.manager.set_mode(host, MODE_PAUSED)
                self.assertEqual(self.run_hook(host), (0, ""))

    def test_a_revoked_connection_says_nothing(self):
        for host in ("claude", "codex"):
            with self.subTest(host=host):
                self.manager.control.revoke(self.manager.status(host).connection_id)
                self.assertEqual(self.run_hook(host), (0, ""))

    def test_a_known_connection_with_another_token_says_nothing(self):
        # Narrowed 2026-12-05 to keep the contract snapshot and the Core-bound-grant safety test: only a connection
        # this data does not have at all gets the notice.
        for host in ("claude", "codex"):
            with self.subTest(host=host):
                connection = self.manager.status(host).connection_id
                out = io.StringIO()
                request = host_hooks.HookRequest("session-start", host, self.profile.paths.user_database, connection,
                                                 "not-the-token", None, None)
                self.assertEqual(host_hooks.run_hook(request, io.StringIO("{}"), out), 0)
                self.assertEqual(out.getvalue(), "")

    def test_a_working_connection_gets_no_notice(self):
        for host in ("claude", "codex"):
            with self.subTest(host=host):
                code, out = self.run_hook(host)
                self.assertEqual(code, 0)
                self.assertNotIn("connection_unknown", out)

# Question 4 --------------------------------------------------------------------------------------------------------

class DisconnectedOnlyForThisInstallationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.profile = _Installed(self)
        self.addCleanup(self.profile.close_app)
        self.manager = self.profile.open_app()
        for host in HOSTS:
            self.assertTrue(host_setup.connect_all(self.manager, host, approved=True).ok, host)

    def set_entry(self, host: str, change) -> None:
        """Rewrite this host's bio-ce entry (as a person editing the AI app's settings would)."""
        if host in (DESKTOP, "claude"):
            path = (self.profile.desktop_file if host == DESKTOP
                    else Path(self.profile.env["CLAUDE_CONFIG_DIR"]) / ".claude.json")
            data = json.loads(path.read_text(encoding="utf-8"))
            change(data["mcpServers"]["bio-ce"])
            path.write_text(json.dumps(data, indent=2), encoding="utf-8")
            wanted = data["mcpServers"]["bio-ce"]
        else:  # Codex: edit the values in config.toml where they are
            path = Path(self.profile.env["CODEX_HOME"]) / "config.toml"
            old = json.loads(json.dumps(self.manager._read_entry(host)))
            wanted = json.loads(json.dumps(old))
            change(wanted)
            text = path.read_text(encoding="utf-8")
            for before, after in ((json.dumps(old["command"]), json.dumps(wanted["command"])),
                                  (json.dumps(old["args"]), json.dumps(wanted["args"])),
                                  (json.dumps(old["env"]["BIO_CE_CONNECTION_TOKEN"]),
                                   json.dumps(wanted["env"]["BIO_CE_CONNECTION_TOKEN"]))):
                if before != after:
                    self.assertIn(before, text)
                    text = text.replace(before, after)
            path.write_text(text, encoding="utf-8")
        entry = self.manager._read_entry(host) if host != DESKTOP else claude_desktop.entry(
            claude_desktop.read_config(self.profile.desktop_file)[0])
        for key in ("command", "args", "env"):
            self.assertEqual(entry[key] if key != "args" else list(entry[key]), wanted[key], f"the edit took: {key}")

    def test_a_working_connection_is_never_shown_as_disconnected_in_any_mode(self):
        for mode in (MODE_AUTO_MEMORY, MODE_READ_ONLY, MODE_PAUSED):
            for host in HOSTS:
                with self.subTest(mode=mode, host=host):
                    self.manager.set_mode(host, mode)
                    status = self.manager.status(host)
                    self.assertEqual((status.connected, status.stale, status.configuration_conflict),
                                     (True, False, False))
                    self.assertEqual(status.mode, mode)

    def test_an_entry_that_starts_another_program_or_other_data_is_never_disconnected(self):
        other_program = str(self.profile.local.parent / "Other Programs" / "BIO-CE" / "MCP" / "BIO-CE-MCP.exe")

        def other_folder(entry):
            entry["command"] = other_program

        def other_data(entry):
            args = list(entry["args"])
            args[args.index("--db") + 1] = str(self.profile.local / "Elsewhere" / "memories.sqlite3")
            entry["args"] = args

        def extra_argument(entry):
            entry["args"] = list(entry["args"]) + ["--verbose"]

        for name, change in (("another installation's program", other_folder), ("other data", other_data),
                             ("an extra argument", extra_argument)):
            for host in HOSTS:
                with self.subTest(case=name, host=host):
                    profile = _Installed(self)
                    self.addCleanup(profile.close_app)
                    manager = profile.open_app()
                    self.assertTrue(host_setup.connect_all(manager, host, approved=True).ok)
                    self.profile, self.manager = profile, manager
                    self.set_entry(host, change)
                    status = manager.status(host)
                    self.assertEqual((status.connected, status.stale, status.configuration_conflict),
                                     (False, False, True))

    def test_same_program_and_data_but_a_connection_this_data_does_not_accept_is_disconnected(self):
        # The cases "Connect again" is for: the grant is gone (data folder removed), revoked (a disconnect that could
        # not edit the AI app's file), or the token in the AI app's file is not the one BIO CE gave.
        cases = {
            "revoked": lambda host: self.manager.control.revoke(self.manager.status(host).connection_id),
            "another token": lambda host: self.set_entry(
                host, lambda entry: entry["env"].__setitem__("BIO_CE_CONNECTION_TOKEN", "not-the-token")),
        }
        for name, make in cases.items():
            for host in HOSTS:
                with self.subTest(case=name, host=host):
                    if not self.manager.status(host).connected:
                        self.assertTrue(host_setup.connect_all(self.manager, host, approved=True).ok)
                    make(host)
                    status = self.manager.status(host)
                    self.assertEqual((status.connected, status.stale, status.configuration_conflict),
                                     (False, True, False))


if __name__ == "__main__":
    unittest.main()
