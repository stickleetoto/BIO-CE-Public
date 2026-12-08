# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The "Other AI tool" connection (v1.2, owner decisions 2026-12-07: H1-H5, H10, H12).

Any AI tool that runs a stdio MCP server from its own settings can use BIO CE: the person creates a connection on the
Connections screen, gives it a name, and pastes one of three snippets into that tool's settings themselves. BIO CE
never writes another tool's files (no hooks, no skill, no tool approvals; H9, H10): this module only makes the
connection and the text to paste.

- Every such connection is a ``connections`` row with host ``other`` (one host for all of them). Its author identity
  is the connection ID (H2); the name the person typed is for display only, an app_settings row
  ``connection.<id>.name`` (no schema change). Renaming never splits the history.
- The token is shown once, inside the snippets. Lost, it is reissued on the same connection (H4): the old token stops
  working at once, the connection ID stays. The token starts with ``TOKEN_PREFIX`` and the row
  ``connection.<id>.token_kind`` says "local", so a later server can refuse local tokens.
- The MCP server writes ``connection.<id>.first_client`` once, on the connection's first call, and
  ``connection.<id>.other_client`` once when a client with another name uses it; the card warns, nothing is refused.
- The snippet names the server program (``connection.<id>.exe``); when BIO CE is installed in another folder later,
  the card says the snippet must be pasted again.
- The server name in every snippet is ``bio-ce`` (H5): a tool that also reads Claude Code's settings (Grok Build
  1.0.104, checked 2026-12-07) then uses its own entry and shows one server, not two.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
from typing import Any, Mapping, Sequence

from bio_ce import control_store
from bio_ce.authorship import OTHER_HOST
from bio_ce.control_store import (
    DEFAULT_NAMESPACE,
    DEFAULT_PROJECT,
    MODE_AUTO_MEMORY,
    AccessDenied,
    ControlStoreError,
    Grant,
)

HOST = OTHER_HOST
# Kept equal to connections.SERVER_NAME and mcp_server.TOKEN_ENVIRONMENT_VARIABLE (a test checks it); written here so
# the app's screens can use this module without loading the MCP server.
SERVER_NAME = "bio-ce"
TOKEN_ENVIRONMENT_VARIABLE = "BIO_CE_CONNECTION_TOKEN"
TOKEN_PREFIX = "bcl_"  # "BIO CE local"
TOKEN_KIND_LOCAL = "local"
NAME_LIMIT = 60
NOTE_NAME = "name"
NOTE_FIRST_CLIENT = "first_client"
NOTE_OTHER_CLIENT = "other_client"
NOTE_TOKEN_KIND = "token_kind"
NOTE_EXE = "exe"
NOTE_TOKEN_BLOCKED = control_store.NOTE_TOKEN_BLOCKED  # set by the uninstaller, cleared by a reissue (owner 2026-12-08)
# E3 (owner 2026-12-08): names a connection can't have: the built-in tools' names as the app shows them (English and
# Korean), compared like the other connections' names (case and spacing ignored).
BUILT_IN_NAMES = ("Claude Code", "Codex", "Claude", "Claude app", "Claude 앱")


# Snippets ----------------------------------------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class Snippets:
    """What the person pastes into the other tool, shown once: the token is in each of them."""

    json: str           # "mcpServers" (Claude Code, Cursor, Gemini CLI and others)
    toml: str           # [mcp_servers.bio-ce] (Grok Build, Codex)
    command_line: str   # the program and its arguments as one Windows command line
    env_name: str       # the environment variable the tool must set for that command line
    env_value: str      # the token

    def as_dict(self) -> dict[str, str]:
        return {"json": self.json, "toml": self.toml, "command_line": self.command_line,
                "env_name": self.env_name, "env_value": self.env_value}


def json_snippet(command: str, args: Sequence[str], token: str) -> str:
    entry = {"command": str(command), "args": [str(arg) for arg in args], "env": {TOKEN_ENVIRONMENT_VARIABLE: token}}
    return json.dumps({"mcpServers": {SERVER_NAME: entry}}, indent=2, ensure_ascii=False)


def toml_snippet(command: str, args: Sequence[str], token: str) -> str:
    listed = ", ".join(_toml_string(str(arg)) for arg in args)
    return (f"[mcp_servers.{SERVER_NAME}]\n"
            f"command = {_toml_string(str(command))}\n"
            f"args = [{listed}]\n"
            f"\n"
            f"[mcp_servers.{SERVER_NAME}.env]\n"
            f"{TOKEN_ENVIRONMENT_VARIABLE} = {_toml_string(token)}\n")


def command_line(command: str, args: Sequence[str]) -> str:
    """One Windows command line (the C runtime's quoting rules, as CommandLineToArgvW splits it again)."""
    return subprocess.list2cmdline([str(command), *(str(arg) for arg in args)])


def snippets(command: str, args: Sequence[str], token: str) -> Snippets:
    return Snippets(json_snippet(command, args, token), toml_snippet(command, args, token),
                    command_line(command, args), TOKEN_ENVIRONMENT_VARIABLE, token)


_TOML_ESCAPES = {'"': '\\"', "\\": "\\\\", "\b": "\\b", "\t": "\\t", "\n": "\\n", "\f": "\\f", "\r": "\\r"}


def _toml_string(value: str) -> str:
    """A TOML basic string: backslashes and quotes escaped, control characters as \\uXXXX, everything else as it is
    (TOML files are UTF-8, so a Korean folder name stays readable)."""
    out = []
    for char in value:
        if char in _TOML_ESCAPES:
            out.append(_TOML_ESCAPES[char])
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            out.append(f"\\u{ord(char):04X}")
        else:
            out.append(char)
    return '"' + "".join(out) + '"'


# Connections -------------------------------------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class OtherConnection:
    connection_id: str
    name: str
    mode: str
    created_at: str
    first_client: dict[str, str] | None
    other_client: dict[str, str] | None
    exe: str | None
    token_kind: str | None
    token_blocked: str | None = None  # when the uninstaller blocked the token (owner 2026-12-08, B); a reissue clears it
    used_before: str | None = None  # the client notes were cleared by a reissue (E2) after the connection was used

    @property
    def used(self) -> bool:
        return self.first_client is not None or self.used_before is not None


def clean_name(name: Any) -> str:
    """The display name as kept: spaces folded, no control characters, 1 to ``NAME_LIMIT`` characters."""
    text = "".join(char for char in str(name or "") if ord(char) >= 32 and ord(char) != 127)
    text = " ".join(text.split())
    if not text:
        raise ControlStoreError("Give the connection a name.")
    if len(text) > NAME_LIMIT:
        raise ControlStoreError("Connection names can be at most 60 characters.")  # NAME_LIMIT
    return text


def _same_name(name: str) -> str:
    return " ".join(str(name or "").split()).casefold()


def check_name(manager, name: Any, *, connection_id: str | None = None) -> str:
    """E3 (owner 2026-12-08): ``clean_name``, and refused when it is a built-in tool's name or the name of another
    "Other AI tool" connection that is not disconnected (case and spacing ignored). ``connection_id``: the connection
    being renamed, whose own name is allowed."""
    shown = clean_name(name)
    wanted = _same_name(shown)
    if wanted in {_same_name(builtin) for builtin in BUILT_IN_NAMES}:
        raise ControlStoreError("This is the name of an AI tool BIO CE connects itself. Choose another name.")
    for grant in manager.control.grants():
        if grant.host == HOST and grant.connection_id != connection_id \
                and _same_name(manager.control.connection_notes(grant.connection_id).get(NOTE_NAME) or "") == wanted:
            raise ControlStoreError("Another connection already has this name. Choose another name.")
    return shown


def create(manager, name: str) -> tuple[OtherConnection, Snippets]:
    """Make a connection for another AI tool and return it with its snippets (the only time the token is shown).

    Like every new connection it starts in Auto memory (H3) with the default space access (General and the project
    spaces, Personal off). Nothing is written to the other tool, so nothing is checked by starting the server here:
    that would itself be the connection's first use."""
    shown = check_name(manager, name)
    command, _args = manager._mcp_server_command()  # the program must be there before a connection is made
    control = manager.control
    grant, token = control.create_grant(HOST, mode=MODE_AUTO_MEMORY, project=DEFAULT_PROJECT,
                                        namespace=DEFAULT_NAMESPACE, token_prefix=TOKEN_PREFIX)
    try:
        control.set_connection_note(grant.connection_id, NOTE_NAME, shown)
        control.set_connection_note(grant.connection_id, NOTE_TOKEN_KIND, TOKEN_KIND_LOCAL)
        made = _snippets_for(manager, grant.connection_id, token)
    except Exception:
        control.revoke(grant.connection_id)  # never a working connection the person never saw
        control.remove_connection_notes(grant.connection_id)
        raise
    return connection(manager, grant.connection_id), made


def connections(manager) -> tuple[OtherConnection, ...]:
    """The other tools' connections that are not disconnected, oldest first."""
    return tuple(_connection(manager.control, grant) for grant in manager.control.grants() if grant.host == HOST)


def connection(manager, connection_id: str) -> OtherConnection:
    return _connection(manager.control, _active(manager, connection_id))


def rename(manager, connection_id: str, name: str) -> OtherConnection:
    """Only the display name changes; the author of everything it wrote is the same connection ID."""
    _active(manager, connection_id)
    shown = check_name(manager, name, connection_id=connection_id)
    manager.control.set_connection_note(connection_id, NOTE_NAME, shown)
    return connection(manager, connection_id)


def set_mode(manager, connection_id: str, mode: str) -> Grant:
    """Read only, Auto memory or Paused. No tool approvals are changed: BIO CE never writes the other tool's files."""
    _active(manager, connection_id)
    return manager.control.set_mode(connection_id, mode)


def reissue(manager, connection_id: str) -> tuple[OtherConnection, Snippets]:
    """A new token on the same connection (H4); the old token is refused from now on, by new and running servers.
    It also ends an uninstall's block and clears the client notes, so the card's warning about another client goes
    (owner 2026-12-08, B and E2; ``ControlStore.reissue_token``)."""
    _active(manager, connection_id)
    manager._mcp_server_command()  # the snippets name the program: it must be there
    token = manager.control.reissue_token(connection_id, token_prefix=TOKEN_PREFIX)
    manager.control.set_connection_note(connection_id, NOTE_TOKEN_KIND, TOKEN_KIND_LOCAL)
    return connection(manager, connection_id), _snippets_for(manager, connection_id, token)


def disconnect(manager, connection_id: str) -> None:
    """Revoke the connection: every call with its token is refused. The "bio-ce" entry stays in the other tool's
    settings until the person removes it there (BIO CE does not know that file). Its notes stay, so the author of what
    it wrote keeps its name."""
    _active(manager, connection_id)
    manager.control.revoke(connection_id)


def delete(manager, connection_id: str) -> None:
    """Delete a connection that was never used (11): revoke it and remove its notes. A used one is disconnected
    instead, so the author of what it wrote keeps its name."""
    found = connection(manager, connection_id)
    if found.used:
        raise ControlStoreError("This connection was used, so it can't be deleted. Disconnect it instead.")
    manager.control.revoke(connection_id)
    manager.control.remove_connection_notes(connection_id)


def block_for_uninstall(control) -> list[str]:
    """The uninstaller's "disconnect all" for these connections (owner 2026-12-08, B): every one that is not
    disconnected gets its token blocked (``ControlStore.block_token``): the old token is refused from now on, also by a
    running server on its next call. The connection, its name and the author history stay, so after a reinstall its
    card is still there and the person reissues the token. BIO CE never touches the other tool's settings: the "bio-ce"
    entry stays there until the person removes it. Returns the names of these connections (blocked now or before),
    oldest first, for the uninstaller to tell the person."""
    names = []
    for grant in control.grants():
        if grant.host != HOST:
            continue
        control.block_token(grant.connection_id)
        names.append(control.connection_notes(grant.connection_id).get(NOTE_NAME) or grant.connection_id)
    return names


def name_of(control, connection_id: str | None) -> str | None:
    """The display name of an "Other AI tool" connection, also after it was disconnected; None when it has none."""
    if not connection_id:
        return None
    try:
        return control.connection_notes(connection_id).get(NOTE_NAME) or None
    except Exception:  # noqa: BLE001 - an older control file, or a busy one: the neutral label
        return None


def install_moved(manager, found: OtherConnection) -> bool:
    """Whether the server program the snippet named differs from this installation's (BIO CE was installed in another
    folder): the tool would start a program that is not there, so the snippet must be pasted again."""
    if not found.exe:
        return False
    try:
        current = str(manager._server_executable())
    except Exception:  # noqa: BLE001
        return False
    return _same_path(found.exe) != _same_path(current)


def _same_path(path: str) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _snippets_for(manager, connection_id: str, token: str) -> Snippets:
    command, args = manager._mcp_server_command(connection_id)
    manager.control.set_connection_note(connection_id, NOTE_EXE, str(Path(command)))
    return snippets(command, args, token)


def _active(manager, connection_id: str) -> Grant:
    try:
        grant = manager.control.grant(str(connection_id or ""))
    except AccessDenied:
        raise ControlStoreError("That connection no longer exists or was revoked.") from None
    if grant.host != HOST or not grant.active:
        raise ControlStoreError("That connection no longer exists or was revoked.")
    return grant


def _connection(control, grant: Grant) -> OtherConnection:
    notes = control.connection_notes(grant.connection_id)
    return OtherConnection(grant.connection_id, notes.get(NOTE_NAME) or "", grant.mode, grant.created_at,
                           _client(notes.get(NOTE_FIRST_CLIENT)), _client(notes.get(NOTE_OTHER_CLIENT)),
                           notes.get(NOTE_EXE) or None, notes.get(NOTE_TOKEN_KIND) or None,
                           notes.get(NOTE_TOKEN_BLOCKED) or None, notes.get(control_store.NOTE_USED) or None)


def _client(raw: str | None) -> dict[str, str] | None:
    if raw is None:
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        return {"name": "", "version": "", "at": ""}
    if not isinstance(value, Mapping):
        return {"name": "", "version": "", "at": ""}
    return {key: str(value.get(key) or "") for key in ("name", "version", "at")}


__all__ = [
    "BUILT_IN_NAMES", "HOST", "NAME_LIMIT", "OtherConnection", "SERVER_NAME", "Snippets", "TOKEN_KIND_LOCAL",
    "TOKEN_PREFIX", "block_for_uninstall", "check_name", "clean_name", "command_line", "connection", "connections",
    "create", "delete", "disconnect", "install_moved",
    "json_snippet", "name_of", "reissue", "rename", "set_mode", "snippets", "toml_snippet",
]
