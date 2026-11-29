# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The rules of the v0.5 webview screens (BIO_CE_V05_MODEL.md §8), as constants the tests pin.

No screen uses this yet: the screens are wired only after the owner approves the static mocks (owner 2026-11-29).
What is fixed here does not depend on how the screens look:

1. Memory text reaches the page as text only: the screens' code never uses an HTML sink (``FORBIDDEN_DOM_SINKS``).
2. Nothing outside the app's own files loads: every page carries ``CONTENT_SECURITY_POLICY``.
3. The screens may call only the methods in ``JS_API``; each write goes to the desktop service method named in
   ``SERVICE_CALLS`` (bio_ce.desktop), and nothing else.
4. A permanent delete (``PERMANENT_DELETE``) runs only after a confirmation the operating system shows, outside the page.
5. The page is a file in ``SCREEN_FOLDER`` opened without pywebview's local server (``START_OPTIONS``); memory data
   moves only through the js_api bridge.
"""

from __future__ import annotations

from pathlib import Path
import re

SCREEN_FOLDER = Path(__file__).resolve().parent / "screens"

# Rule 1
FORBIDDEN_DOM_SINKS = ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "document.writeln")
_SINK = re.compile(r"\b(?:innerHTML|outerHTML|insertAdjacentHTML)\b|\bdocument\.write(?:ln)?\b")

# Rule 2
CONTENT_SECURITY_POLICY = "default-src 'self'"

# Rule 3: the screens' calls. Reads change nothing; writes go to one desktop-service method each.
READ_METHODS = (
    "spaces",           # spaces with kind, description, aliases, counts
    "memories",         # one space's memories, a page at a time
    "search",
    "memory",           # one memory with its marks
    "history",          # revisions and move rows of one memory
    "retracted",        # deleted memories
    "connections",      # connection cards and recent AI activity
    "settings",         # backup, migration record, diagnostics
)
SERVICE_CALLS = {
    "add": "add",
    "revise": "revise",
    "retract": "retract",
    "restore": "restore_retracted",
    "revert_to": "revert_to",
    "move": "move_memories",
    "flag_wrong": "flag_wrong",
    "clear_flag": "clear_flag",
    "bulk_revert_preview": "bulk_revert_preview",
    "bulk_revert_apply": "bulk_revert_apply",
    "bulk_revert_undo": "bulk_revert_undo",
    "undo_migration": "undo_migration",
    "create_backup": "create_backup",
    "restore_backup": "restore_backup",
    "forget": "forget",
}
WRITE_METHODS = tuple(SERVICE_CALLS)
JS_API = READ_METHODS + WRITE_METHODS

# Rule 4
PERMANENT_DELETE = frozenset({"forget"})

# Rule 5: a file URL, no local server, no stored browser profile.
START_OPTIONS = {"gui": "edgechromium", "http_server": False, "private_mode": True}


def forbidden_sinks(text: str) -> list[str]:
    """The HTML sinks used in a script or page (rule 1), in order of appearance."""
    return [match.group(0) for match in _SINK.finditer(text)]


__all__ = ["CONTENT_SECURITY_POLICY", "FORBIDDEN_DOM_SINKS", "JS_API", "PERMANENT_DELETE", "READ_METHODS",
           "SCREEN_FOLDER", "SERVICE_CALLS", "START_OPTIONS", "WRITE_METHODS", "forbidden_sinks"]
