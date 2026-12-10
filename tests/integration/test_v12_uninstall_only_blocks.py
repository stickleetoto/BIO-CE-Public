# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Owner decisions 2026-12-08 on the uninstaller's token block (synthetic data in a scratch folder only).

U1. Installing over an existing installation (an upgrade, or going back to an earlier release) never blocks an "Other
    AI tool" token; only the uninstall does:
    (a) in packaging/BIO-CE.iss, ``disconnect-all`` (and its ``--report``) is reached only from the uninstall event
        functions, no install-time routine runs a program at all, and nothing there starts an earlier uninstaller;
    (b) what an install or upgrade can run of BIO CE (the app's start and its Connections screen, reconnecting the
        built-in tools, ``host-check``) leaves an "Other AI tool" connection's token working: the same stored hash,
        no ``token_blocked`` note, and the server takes the token. In the code, only ``uninstall_disconnect`` (the
        ``disconnect-all`` command) reaches ``block_token``.
U2. A silent uninstall (/SILENT, /VERYSILENT) never shows a message box: every message box on the uninstall path is
    guarded by ``UninstallSilent()``; the new one is also a ``SuppressibleMsgBox`` with a default answer; the blocked
    connections' names always go to the uninstall log, one line each.
"""

from __future__ import annotations

import ast
import asyncio
from contextlib import closing
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import unittest
from unittest import mock

from mcp import Client
from mcp.types import Implementation

from bio_ce import cli, host_setup
from bio_ce.control_store import NOTE_TOKEN_BLOCKED, AccessDenied, ControlStore, control_database_for
from bio_ce.desktop import AppDataPaths, DesktopMemoryService
from bio_ce.mcp_server import create_mcp_server
from bio_ce.webview.bridge import Bridge, Context
from tests.integration.test_host_setup import FakeHosts
from tests.integration.test_webview_bridge import FakeDialogs

REPOSITORY = Path(__file__).resolve().parents[2]
SCRIPT = REPOSITORY / "packaging" / "BIO-CE.iss"
SOURCE = REPOSITORY / "src" / "bio_ce"

# Inno Setup's event functions (Pascal Scripting: Event Functions).
UNINSTALL_EVENTS = ("InitializeUninstall", "InitializeUninstallProgressForm", "CurUninstallStepChanged",
                    "UninstallNeedRestart", "DeinitializeUninstall")
INSTALL_EVENTS = ("InitializeSetup", "InitializeWizard", "DeinitializeSetup", "CurStepChanged",
                  "CurInstallProgressChanged", "NextButtonClick", "BackButtonClick", "CancelButtonClick",
                  "ShouldSkipPage", "CurPageChanged", "CheckPassword", "NeedRestart", "UpdateReadyMemo",
                  "RegisterPreviousData", "CheckSerial", "GetCustomSetupExitCode", "PrepareToInstall",
                  "RegisterExtraCloseApplicationsResources")
RUNS_A_PROGRAM = re.compile(r"\b(Exec|ExecAsOriginalUser|ShellExec|ShellExecAsOriginalUser|CreateShellLink)\s*\(",
                            re.IGNORECASE)
EARLIER_UNINSTALLER = re.compile(r"unins\d{3}|UninstallString|QuietUninstallString", re.IGNORECASE)
MESSAGE_BOX = re.compile(r"\b(Suppressible)?MsgBox\s*\(", re.IGNORECASE)
BLOCKED_LOG = 'Blocked the token of the "Other AI tool" connection: '


# A small reader for the [Code] section -----------------------------------------------------------------------------

def without_comments(code: str) -> str:
    """Pascal code with its comments ({...}, (*...*), //...) replaced by spaces; string literals stay as they are."""
    out, index, size = [], 0, len(code)
    while index < size:
        char = code[index]
        if char == "'":
            end = index + 1
            while end < size:
                if code[end] == "'":
                    if end + 1 < size and code[end + 1] == "'":
                        end += 2
                        continue
                    break
                end += 1
            out.append(code[index:end + 1])
            index = end + 1
        elif char == "{":
            end = code.find("}", index)
            end = size if end < 0 else end + 1
            out.append(re.sub(r"[^\n]", " ", code[index:end]))
            index = end
        elif code.startswith("(*", index):
            end = code.find("*)", index)
            end = size if end < 0 else end + 2
            out.append(re.sub(r"[^\n]", " ", code[index:end]))
            index = end
        elif code.startswith("//", index):
            end = code.find("\n", index)
            end = size if end < 0 else end
            out.append(" " * (end - index))
            index = end
        else:
            out.append(char)
            index += 1
    return "".join(out)


def masked(code: str) -> str:
    """``code`` (without comments) with every string literal's content replaced by spaces, the same length."""
    return re.sub(r"'(?:[^']|'')*'", lambda match: "'" + " " * (len(match.group(0)) - 2) + "'", code)


def sections(script: str) -> dict[str, str]:
    found, name = {}, ""
    for line in script.splitlines(keepends=True):
        header = re.match(r"^\[(\w+)\]\s*$", line)
        if header:
            name = header.group(1)
            found.setdefault(name, "")
            continue
        found[name] = found.get(name, "") + line
    return found


def routines(script: str) -> dict[str, str]:
    """Each top-level function or procedure of [Code] with its body (comments removed), by name."""
    code = without_comments(sections(script)["Code"])
    starts = [(match.start(), match.group(2)) for match in
              re.finditer(r"^(function|procedure)\s+(\w+)", code, re.MULTILINE | re.IGNORECASE)]
    return {name: code[start:(starts[number + 1][0] if number + 1 < len(starts) else len(code))]
            for number, (start, name) in enumerate(starts)}


def referenced_from_sections(script: str) -> set[str]:
    """Functions the other sections call while installing (Check:, BeforeInstall:, AfterInstall:, {code:...})."""
    rest = "".join(text for name, text in sections(script).items() if name != "Code")
    names = set(re.findall(r"\b(?:Check|BeforeInstall|AfterInstall)\s*:\s*(?:not\s+)?(\w+)", rest, re.IGNORECASE))
    return names | set(re.findall(r"\{code:(\w+)", rest, re.IGNORECASE))


def reachable(found: dict[str, str], roots) -> set[str]:
    seen, waiting = set(), [root for root in roots if root in found]
    while waiting:
        name = waiting.pop()
        if name in seen:
            continue
        seen.add(name)
        body = masked(found[name])
        waiting += [other for other in found if other != name and re.search(rf"\b{other}\b", body)]
    return seen


def install_and_uninstall_paths(script: str) -> tuple[dict[str, str], set[str], set[str]]:
    found = routines(script)
    return (found, reachable(found, (*INSTALL_EVENTS, *referenced_from_sections(script))),
            reachable(found, UNINSTALL_EVENTS))


def guarded_regions(body: str) -> list[tuple[int, int, str]]:
    """(start, end, condition) for each ``if <condition> then <statement>`` in ``body``: the statement is the
    begin...end block that follows ``then``, or what follows up to the next ``;``."""
    text = masked(body)
    regions = []
    for match in re.finditer(r"\bif\b", text, re.IGNORECASE):
        then = re.compile(r"\bthen\b", re.IGNORECASE).search(text, match.end())
        if then is None:
            continue
        condition = text[match.end():then.start()]
        start = then.end()
        following = re.compile(r"\s*(\w+)").match(text, start)
        if following and following.group(1).lower() == "begin":
            depth, end = 0, len(text)
            for word in re.finditer(r"\b(begin|case|try|end)\b", text[start:], re.IGNORECASE):
                depth += -1 if word.group(1).lower() == "end" else 1
                if depth == 0:
                    end = start + word.end()
                    break
        else:
            semicolon = text.find(";", start)
            end = len(text) if semicolon < 0 else semicolon
        regions.append((start, end, condition))
    return regions


def silent_guard(body: str, index: int) -> bool:
    """Whether the code at ``index`` of a routine is never reached by a silent uninstall: an earlier
    ``if UninstallSilent() then Exit;``, or an enclosing ``if`` whose condition holds ``not UninstallSilent()``."""
    text = re.sub(r"\s+", " ", masked(body)[:index]).lower()
    if "if uninstallsilent() then exit;" in text:
        return True
    return any(start <= index < end and re.search(r"\bnot\s*\(?\s*UninstallSilent\s*\(\s*\)", condition, re.I)
               for start, end, condition in guarded_regions(body))


def unguarded_message_boxes(script: str) -> list[str]:
    found, _install, uninstall = install_and_uninstall_paths(script)
    return [f"{name}: {found[name][match.start():match.start() + 60]!r}" for name in sorted(uninstall)
            for match in MESSAGE_BOX.finditer(masked(found[name])) if not silent_guard(found[name], match.start())]


def uninstall_only(script: str, pattern: str) -> tuple[set[str], set[str]]:
    """The routines that contain ``pattern`` (in code or a string), and those of them an install can reach or that
    no uninstall event reaches."""
    found, install, uninstall = install_and_uninstall_paths(script)
    holding = {name for name, body in found.items() if pattern in body}
    return holding, {name for name in holding if name in install or name not in uninstall}


# U1 (a), U2: the installer script ----------------------------------------------------------------------------------

class InstallerScriptTests(unittest.TestCase):
    def setUp(self) -> None:
        self.script = SCRIPT.read_text(encoding="utf-8-sig")

    def test_disconnect_all_and_its_report_are_reached_only_from_the_uninstall(self):
        for pattern in ("disconnect-all", "--report", "TellOtherTools"):
            with self.subTest(pattern=pattern):
                holding, wrong = uninstall_only(self.script, pattern)
                self.assertTrue(holding, "positive control: the script has it")
                self.assertEqual(wrong, set(), "reached while installing, or not from an uninstall event")
        found, install, uninstall = install_and_uninstall_paths(self.script)
        self.assertIn("InitializeUninstall", uninstall)
        self.assertIn("disconnect-all", found["InitializeUninstall"])
        self.assertIn("PrepareToInstall", install, "positive control: the install events are found")
        self.assertIn("IsBioCeInstallDir", install, "positive control: Check: functions count as install-time")
        for name, text in sections(self.script).items():
            if name != "Code":
                entries = "".join(line for line in text.splitlines(keepends=True) if not line.lstrip().startswith(";"))
                with self.subTest(section=name):
                    self.assertNotIn("disconnect-all", entries)
                    self.assertNotIn("BIO-CE-MCP.exe", entries, "no install step starts the MCP program")

    def test_the_check_would_catch_disconnect_all_on_the_install_path(self):
        """Negative control for the test above: the same call copied into PrepareToInstall is found."""
        call = ("  Exec(ExpandConstant('{app}\\MCP\\BIO-CE-MCP.exe'), 'disconnect-all --app-dir \"' + "
                "ExpandConstant('{app}') + '\"', '', SW_HIDE, ewWaitUntilTerminated, Code);\n")
        changed = self.script.replace("function PrepareToInstall(var NeedsRestart: Boolean): String;\nbegin\n",
                                      "function PrepareToInstall(var NeedsRestart: Boolean): String;\nbegin\n" + call)
        self.assertNotEqual(changed, self.script)
        self.assertEqual(uninstall_only(changed, "disconnect-all")[1], {"PrepareToInstall"})
        helper = self.script.replace("[Code]\n", "[Code]\nprocedure Helper();\nvar\n  Code: Integer;\nbegin\n"
                                     + call + "end;\n\n", 1).replace(
            "function PrepareToInstall(var NeedsRestart: Boolean): String;\nbegin\n",
            "function PrepareToInstall(var NeedsRestart: Boolean): String;\nbegin\n  Helper();\n")
        self.assertEqual(uninstall_only(helper, "disconnect-all")[1], {"Helper"}, "through a helper too")

    def test_no_install_time_routine_runs_a_program_or_an_earlier_uninstaller(self):
        found, install, _uninstall = install_and_uninstall_paths(self.script)
        for name in sorted(install):
            with self.subTest(routine=name):
                self.assertIsNone(RUNS_A_PROGRAM.search(found[name]))
        code = without_comments(sections(self.script)["Code"])
        self.assertIsNone(EARLIER_UNINSTALLER.search(code), "Setup never starts an earlier version's uninstaller")
        self.assertNotIn("[UninstallRun]", self.script)
        for line in sections(self.script)["Run"].splitlines():
            if line.startswith("Filename:"):
                with self.subTest(line=line):
                    self.assertIn('Filename: "{app}\\BIO-CE.exe"', line, "the app only, started after setup")
                    self.assertIn("skipifsilent", line)

    def test_every_message_box_of_the_uninstall_is_skipped_when_it_runs_silently(self):
        found, _install, uninstall = install_and_uninstall_paths(self.script)
        boxes = sum(len(MESSAGE_BOX.findall(masked(found[name]))) for name in uninstall)
        self.assertGreaterEqual(boxes, 5, "positive control: the uninstall's message boxes are found")
        self.assertEqual(unguarded_message_boxes(self.script), [])
        # Negative control: the check finds a message box that a silent uninstall would reach.
        changed = self.script.replace("  if not FileExists(Report) then\n    Exit;\n",
                                      "  if not FileExists(Report) then\n    Exit;\n"
                                      "  MsgBox('x', mbInformation, MB_OK);\n")
        self.assertNotEqual(changed, self.script)
        self.assertEqual(len(unguarded_message_boxes(changed)), 1)
        changed = self.script.replace("if UninstallSilent() then\n    Exit;", "if False then\n    Exit;")
        self.assertNotEqual(changed, self.script)
        self.assertEqual(len(unguarded_message_boxes(changed)), 2, "the two after the early exit")

    def test_the_blocked_names_go_to_the_log_and_the_box_can_be_suppressed(self):
        body = routines(self.script)["TellOtherTools"]
        code = masked(body)
        self.assertEqual(re.findall(r"\b\w*MsgBox\b", code), ["SuppressibleMsgBox"])
        box = re.search(r"SuppressibleMsgBox\((.*)\);", body)
        self.assertIsNotNone(box)
        self.assertTrue(box.group(1).replace(" ", "").endswith("mbInformation,MB_OK,IDOK"),
                        "/SUPPRESSMSGBOXES answers OK by itself")
        self.assertTrue(silent_guard(body, body.index("SuppressibleMsgBox")))
        logged = body.index(BLOCKED_LOG)
        self.assertIn("Log(", body[max(0, logged - 10):logged])
        self.assertFalse(silent_guard(body, logged), "the names are logged in a silent uninstall too")
        self.assertIn("UTF8Decode(Raw)", body, "the report is UTF-8 (host_setup.uninstall_disconnect)")
        # The same text the release E2E reads from the uninstall log (tests/host_harness/release_e2e.py).
        harness = (REPOSITORY / "tests" / "host_harness" / "release_e2e.py").read_text(encoding="utf-8")
        self.assertIn("BLOCKED_LOG = " + "'" + BLOCKED_LOG + "'", harness)


# U1 (b): what an install or upgrade runs of BIO CE ------------------------------------------------------------------

def calls_in(path: Path, name: str) -> set[str]:
    """The functions of ``path`` (module-level or methods) whose bodies call ``name``."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for inner in ast.walk(node):
                if isinstance(inner, ast.Call):
                    called = inner.func.attr if isinstance(inner.func, ast.Attribute) else getattr(inner.func, "id", "")
                    if called == name:
                        found.add(node.name)
    return found


class OnlyTheUninstallBlocksTests(unittest.TestCase):
    def test_block_token_is_reached_only_from_the_disconnect_all_command(self):
        chain = {}
        for name in ("block_token", "block_for_uninstall", "uninstall_disconnect"):
            chain[name] = {(path.relative_to(SOURCE).as_posix(), function) for path in SOURCE.rglob("*.py")
                           for function in calls_in(path, name)}
        self.assertEqual(chain, {"block_token": {("other_tools.py", "block_for_uninstall")},
                                 "block_for_uninstall": {("host_setup.py", "uninstall_disconnect")},
                                 "uninstall_disconnect": {("cli.py", "main")}})
        text = (SOURCE / "cli.py").read_text(encoding="utf-8")
        self.assertRegex(text, r'if args\.command == "disconnect-all":\n\s+from bio_ce\.host_setup import '
                               r'uninstall_disconnect\n\n\s+return uninstall_disconnect\(')
        # No other code names the command (comments and docstrings may mention it).
        naming = {path.relative_to(SOURCE).as_posix() for path in SOURCE.rglob("*.py")
                  for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
                  if isinstance(node, ast.Constant) and node.value == "disconnect-all"}
        self.assertEqual(naming, {"cli.py"})
        scripts = [path.relative_to(SOURCE).as_posix() for path in SOURCE.rglob("*")
                   if path.suffix in {".js", ".ps1", ".cmd", ".bat"}
                   and "disconnect-all" in path.read_text(encoding="utf-8", errors="replace")]
        self.assertEqual(scripts, [])


class InstallPathKeepsOtherTokensTests(unittest.TestCase):
    """An installation in a scratch profile with an "Other AI tool" connection; then what an install or upgrade can
    run of BIO CE. Its token keeps working; the uninstall's disconnect-all (last, positive control) blocks it."""

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-v12-install-")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.local = root / "local"
        self.app_dir = self.local / "Programs" / "BIO-CE"
        (self.app_dir / "MCP").mkdir(parents=True)
        (self.app_dir / "BIO-CE.exe").write_bytes(b"synthetic gui placeholder")
        self.mcp_exe = self.app_dir / "MCP" / "BIO-CE-MCP.exe"
        self.mcp_exe.write_bytes(b"synthetic mcp placeholder")
        self.paths = AppDataPaths.under(self.local / "BIO-CE")
        home = root / "home"
        for folder in (home, root / "codex", root / "claude", root / "appdata"):
            folder.mkdir(parents=True)
        self.env = dict(os.environ, USERPROFILE=str(home), HOME=str(home), LOCALAPPDATA=str(self.local),
                        APPDATA=str(root / "appdata"), CODEX_HOME=str(root / "codex"),
                        CLAUDE_CONFIG_DIR=str(root / "claude"))
        self.service = DesktopMemoryService(self.paths.user_database)
        self.addCleanup(self.service.close)
        self.manager = self.make_manager()
        found, made = self.manager.create_other_connection("Gemini CLI")
        self.cid, self.token = found.connection_id, made.env_value
        self.hash = self.stored_hash()

    def make_manager(self) -> FakeHosts:
        manager = FakeHosts(self.paths.user_database, self.paths.root, env=self.env,
                            sdk_verifier=lambda *_args: None, server_executable=self.mcp_exe)
        self.addCleanup(manager.close)
        return manager

    def stored_hash(self) -> str:
        with closing(sqlite3.connect(control_database_for(self.paths.user_database))) as raw:
            return raw.execute("SELECT token_sha256 FROM connections WHERE connection_id = ?",
                               (self.cid,)).fetchone()[0]

    def assert_token_works(self, after: str) -> None:
        with self.subTest(after=after):
            self.assertEqual(self.stored_hash(), self.hash, "the same token")
            with ControlStore(control_database_for(self.paths.user_database)) as control:
                self.assertNotIn(NOTE_TOKEN_BLOCKED, control.connection_notes(self.cid))
                grant, matches = control.connection_check(self.cid, self.token)
                self.assertTrue(grant is not None and grant.active and matches)
            server, close = create_mcp_server(self.paths.user_database, connection_id=self.cid, token=self.token)
            try:
                async def run():
                    async with Client(server, client_info=Implementation(name="gemini-cli", version="1"),
                                      raise_exceptions=True) as session:
                        return await session.call_tool("bio_memory_search", {"query": "x"})
                result = asyncio.run(run())
            finally:
                close()
            self.assertFalse(result.is_error, result.content)

    def test_what_an_install_or_upgrade_runs_leaves_the_token_working(self):
        # The app after setup (the [Run] entry, or the person starting it): its start and the Connections screen.
        control = ControlStore(control_database_for(self.paths.user_database))
        self.addCleanup(control.close)
        bridge = Bridge(Context(paths=self.paths, dialogs=FakeDialogs(), service=self.service, control=control,
                                connections=self.manager, clipboard=lambda _text: None))
        others = bridge.connections()["others"]
        self.assertEqual([card["name"] for card in others], ["Gemini CLI"])
        self.assertIsNone(others[0]["token_blocked"])
        self.manager.detect()
        self.manager.other_connections()
        self.assert_token_works("the app's start and its Connections screen")
        # Reconnecting the built-in tools after an upgrade or a reinstall (D-159), and disconnecting one again.
        for host in ("claude", "codex"):
            self.assertTrue(host_setup.connect_all(self.manager, host, approved=True).ok, host)
        self.assert_token_works("connecting the built-in tools")
        self.assertTrue(host_setup.disconnect_all(self.manager, "codex", approved=True).ok)
        self.assert_token_works("disconnecting a built-in tool")
        # The installed program's other commands (host-check is read-only; it is the uninstaller's too).
        self.manager.close()
        with mock.patch.dict("os.environ", self.env, clear=True):
            self.assertIn(cli.main(["host-check", "--app-dir", str(self.app_dir)]), (0, *range(101, 132)))
        self.assert_token_works("host-check")
        # Positive control: the uninstall's disconnect-all blocks it.
        report = self.local / "report.txt"
        self.assertEqual(host_setup.uninstall_disconnect(self.app_dir, self.env, report=report), 0)
        self.assertNotEqual(self.stored_hash(), self.hash)
        with ControlStore(control_database_for(self.paths.user_database)) as control:
            self.assertIn(NOTE_TOKEN_BLOCKED, control.connection_notes(self.cid))
        with self.assertRaises(AccessDenied):
            create_mcp_server(self.paths.user_database, connection_id=self.cid, token=self.token)
        self.assertEqual(report.read_bytes(), "- Gemini CLI\r\n".encode("utf-8"))


if __name__ == "__main__":
    unittest.main()
