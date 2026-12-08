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

# Rule 3: the screens' calls (bio_ce.webview.bridge.Bridge has exactly these public methods). Reads change nothing.
# Each write goes to one method of the app's service objects — the desktop memory service ("service",
# bio_ce.desktop), its control store ("control") or the connection manager ("connections") — the objects the Tk screens
# used; never the memory store or SQLite. (Owner 2026-11-30: the person writes no memory text: no add, no edit.)
READ_METHODS = (
    "texts",            # the screen words and the mark
    "overview",         # app state: ready, first-run notice, refused data file; migration and first setup offers
    "spaces",           # spaces with kind and count
    "memories",         # memory rows of one space or all
    "deleted",          # deleted (retracted) memories
    "memory",           # one memory: text, versions, moves, authors, mark
    "connections",      # connection cards
    "activity",         # recent AI activity
    "settings",         # space details, backup, migration record, diagnostics
    "skill_text",       # the memory skill text the connections install
    "servers",          # running BIO CE MCP servers per connection and how many are idle
    "imports",          # recent imports and whether each can be undone (rc2)
)
SERVICE_CALLS = {
    "create_space": ("control", "create_space"),
    "rename_space": ("control", "rename_space"),
    "archive_space": ("control", "archive_space"),
    "set_space_details": ("control", "set_space_description"),
    "link_folder": ("control", "link_folder"),
    "unlink_folder": ("control", "unlink_folder"),
    "move": ("service", "move_to_space"),
    "undo_move": ("service", "undo_space_move"),
    "flag_wrong": ("service", "flag_wrong"),
    "clear_flag": ("service", "clear_flag"),
    "revert_to": ("service", "revert_to"),
    "restore": ("service", "restore_retracted"),
    "forget": ("service", "forget"),
    "bulk_preview": ("service", "bulk_revert_preview"),
    "bulk_apply": ("service", "bulk_revert_apply"),
    "bulk_undo": ("service", "bulk_revert_undo"),
    "connect": ("connections", "connect_all"),
    "disconnect": ("connections", "disconnect_all"),
    "set_mode": ("connections", "set_mode"),
    "set_hooks": ("connections", "install_hooks"),
    "update_guidance": ("connections", "install_memory_skill"),
    "apply_code_mode": ("connections", "apply_codex_code_mode"),
    "save_skill_zip": ("connections", "skill_zip"),  # for the Claude app to upload; never overwrites a file
    "end_idle_servers": ("service", "end_idle_mcp_servers"),  # only when the person asks
    "release_brake": ("control", "release_brakes"),
    "set_personal_access": ("connections", "set_personal_access"),
    "set_all_projects": ("connections", "set_connection_settings"),
    "pause_all": ("control", "pause_all"),
    # v1.2 (owner 2026-12-07): "Other AI tool" connections; BIO CE never writes the other tool's files
    "create_other_connection": ("connections", "create_other_connection"),
    "rename_other_connection": ("connections", "rename_other_connection"),
    "set_other_mode": ("connections", "set_other_mode"),
    "reissue_other_token": ("connections", "reissue_other_token"),
    "disconnect_other": ("connections", "disconnect_other"),
    "delete_other_connection": ("connections", "delete_other_connection"),
    "release_other_brake": ("control", "release_brakes"),
    "copy_text": ("app", "clipboard"),  # the snippets' Copy buttons
    "set_personal_enabled": ("control", "set_personal_enabled"),
    "set_language": ("control", "set_ui_language"),
    "set_backup_keep": ("control", "set_auto_backup_keep"),
    "create_backup": ("service", "create_backup"),
    "restore_backup": ("service", "restore_backup"),
    "export_memories": ("service", "export_text"),
    "copy_context": ("service", "copy_text"),
    "import_preview": ("service", "import_planner"),
    "import_commit": ("service", "import_service"),
    "import_undo": ("service", "import_service"),  # deletes (restorably) what one import brought in
    "migrate": ("service", "migrate_to_memories"),
    "undo_migration": ("service", "undo_migration"),
    "choose_folder": ("dialogs", "ask_folder"),
    "acknowledge_privacy": ("app", "open_data"),
    "open_notices": ("app", "open_file"),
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
