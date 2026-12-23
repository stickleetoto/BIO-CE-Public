# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
# BIO CE-7 candidate modification: licensing/provenance header added; behavior unchanged.

"""Command-line entry point for the BIO CE preview."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

from bio_ce.demo import run_demo


def utf8_output() -> None:
    """Output sent to a file or a pipe is UTF-8 (v0.4.4 U5). Windows would use the console code page (CP949 on a
    Korean PC), so text it can't hold would stop the command; a console window already gets Unicode."""
    for stream in (sys.stdout, sys.stderr):
        try:
            if not stream.isatty():
                stream.reconfigure(encoding="utf-8", errors="backslashreplace")  # type: ignore[union-attr]
        except (AttributeError, ValueError, OSError):
            pass


COMMANDS = ("demo", "desktop", "seed-synthetic-mcp-demo", "mcp-stdio", "hook", "host-check", "disconnect-all")
HOOK_EVENT_WORDS = ("session-start", "user-prompt", "stop")  # stop: the R2 §5.6 spike


class _HookArgumentError(Exception):
    pass


class _HookParser(argparse.ArgumentParser):
    def error(self, message: str):  # type: ignore[override]
        raise _HookArgumentError(message)  # never a usage text, never exit 2


def _hook_parser() -> argparse.ArgumentParser:
    parser = _HookParser(prog="bio-ce hook", add_help=False, exit_on_error=False)
    parser.add_argument("event", choices=HOOK_EVENT_WORDS)
    parser.add_argument("--host", required=True, choices=("codex", "claude"))
    parser.add_argument("--db", required=True)
    parser.add_argument("--connection", required=True)
    parser.add_argument("--token", required=True)
    parser.add_argument("--project")  # optional; must match the connection's scope
    parser.add_argument("--namespace")
    return parser


def _option_value(words: list[str], name: str) -> str | None:
    for index, word in enumerate(words):
        if word == name and index + 1 < len(words):
            return words[index + 1]
        if word.startswith(name + "="):
            return word.split("=", 1)[1]
    return None


def hook_main(words: list[str]) -> int:
    """The hook entry point (owner 2026-11-28 item 6): no arguments, ``hook ...``, or an unknown command. An AI tool
    runs it before every prompt and reads exit 2 as "block the prompt" (Claude Code, Cursor, Devin), so whatever goes
    wrong it exits 0 and prints nothing; the cause goes to ``runtime/diagnostics/hook-errors.jsonl`` only. Under
    another tool that runs Claude Code's hooks (Grok Build), nothing is recalled or saved."""
    try:
        from bio_ce.host_hooks import SESSION_START, HookRequest, foreign_tool, note_hook_problem, run_hook
    except BaseException:  # noqa: BLE001 - a broken install must not block the AI tool either
        return 0
    database: Path | None = None
    try:
        given = _option_value(words, "--db")
        database = Path(given) if given else None
        event = words[1] if len(words) > 1 and words[1] in HOOK_EVENT_WORDS else None
        tool = foreign_tool(os.environ)
        if tool is not None:
            note_hook_problem(database, "foreign-host", tool=tool, event=event, arguments=len(words))
            return 0
        if not words:
            note_hook_problem(None, "no-arguments")
            return 0
        if words[0] != "hook":
            note_hook_problem(database, "unknown-command", arguments=len(words))
            return 0
        try:
            args = _hook_parser().parse_args(words[1:])
        except (_HookArgumentError, argparse.ArgumentError, SystemExit):
            note_hook_problem(database, "arguments", event=event, arguments=len(words))
            return 0
        import io

        request = HookRequest(args.event, args.host, Path(args.db), args.connection, args.token,
                              args.project, args.namespace)
        stdin = io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8", errors="replace") if sys.stdin else None
        stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", newline="\n")
        try:
            from bio_ce.project_entry import hook_reader
            reader = hook_reader(request) if request.event == SESSION_START else None
            if reader is not None or getattr(sys, "frozen", False):
                return run_hook(request, stdin, stdout, handoff=reader, replacements=True)
            return run_hook(request, stdin, stdout)
        finally:
            stdout.detach()
    except BaseException as exc:  # noqa: BLE001 - never block the AI tool
        note_hook_problem(database, "exception", exception=type(exc).__name__)
        return 0


def main(argv: list[str] | None = None) -> int:
    words = list(sys.argv[1:] if argv is None else argv)
    if not words or words[0] == "hook" or (words[0] not in COMMANDS and words[0] not in ("-h", "--help")):
        return hook_main(words)
    utf8_output()
    parser = argparse.ArgumentParser(prog="bio-ce", description="BIO Community Edition tools")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("demo", help="run the synthetic-only local memory demonstration")
    desktop = commands.add_parser("desktop", help="open the Windows local memory manager")
    desktop.add_argument("--restarted", action="store_true", help=argparse.SUPPRESS)
    seed = commands.add_parser(
        "seed-synthetic-mcp-demo",
        help="create a fresh SQLite database containing only the fixed synthetic MCP fixture",
    )
    seed.add_argument("--db", required=True, help="new SQLite file path; existing paths are refused")
    mcp = commands.add_parser(
        "mcp-stdio",
        help="run the MCP stdio server for one exact local scope",
    )
    mcp.add_argument("--db", required=True, help="existing BIO CE SQLite database")
    mcp.add_argument("--project", help="exact project scope; required without --connection, "
                     "otherwise it must match the connection's scope")
    mcp.add_argument("--namespace", help="exact namespace scope; required without --connection, "
                     "otherwise it must match the connection's scope")
    mcp.add_argument(
        "--connection",
        help="connection created by the desktop app; its token is read from BIO_CE_CONNECTION_TOKEN. "
             "Without it the server is read-only.",
    )
    commands.add_parser("hook", help="host session hook: print BIO CE context for Codex or Claude Code "
                        "(handled by hook_main; listed here for --help)")
    check = commands.add_parser(
        "host-check",
        help="read-only: exit 100+mask if an AI host still starts this installation's MCP server (for the uninstaller)",
    )
    check.add_argument("--app-dir", required=True, help="the BIO CE installation folder")
    disconnect = commands.add_parser(
        "disconnect-all",
        help="for the uninstaller: take BIO CE's setup out of every AI tool that starts this installation",
    )
    disconnect.add_argument("--app-dir", required=True, help="the BIO CE installation folder")
    disconnect.add_argument("--report", help="a file that receives the names of the \"Other AI tool\" connections "
                            "whose tokens were blocked (their settings must be cleaned by hand)")
    args = parser.parse_args(argv)
    if args.command == "disconnect-all":
        from bio_ce.host_setup import uninstall_disconnect

        return uninstall_disconnect(Path(args.app_dir), report=Path(args.report) if args.report else None)
    if args.command == "host-check":
        from bio_ce.host_check import main as host_check

        return host_check(args.app_dir)
    if args.command == "demo":
        return run_demo()
    if args.command == "desktop":
        from bio_ce.desktop import run_desktop

        return run_desktop(["--restarted"] if args.restarted else [])
    if args.command == "seed-synthetic-mcp-demo":
        from bio_ce.demo_fixture import (
            DEMO_NAMESPACE,
            DEMO_PROJECT,
            seed_synthetic_mcp_demo,
        )

        revisions = seed_synthetic_mcp_demo(args.db)
        print(
            f"Seeded {len(revisions)} synthetic memories in "
            f"project={DEMO_PROJECT!r}, namespace={DEMO_NAMESPACE!r}."
        )
        return 0
    if args.command == "mcp-stdio":
        from bio_ce.mcp_server import run_mcp_stdio

        if args.connection is None and (args.project is None or args.namespace is None):
            parser.error("mcp-stdio needs --project and --namespace unless --connection is given")

        return run_mcp_stdio(
            args.db, project=args.project, namespace=args.namespace, connection_id=args.connection
        )
    parser.error("unknown command")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
