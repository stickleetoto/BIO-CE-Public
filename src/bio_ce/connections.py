# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Consent-gated MCP host registration for the supported Windows CLIs."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
from typing import Mapping, Sequence
import uuid

from bio_ce import claude_desktop, codex_options, host_hooks, memory_skill
from bio_ce.control_store import (
    DEFAULT_NAMESPACE,
    DEFAULT_PROJECT,
    AccessDenied,
    ControlStore,
    Grant,
    MODE_AUTO_MEMORY,
    MODE_READ_ONLY,
    control_database_for,
)
from bio_ce.core.models import MemoryScope
from bio_ce.mcp_server import TOKEN_ENVIRONMENT_VARIABLE, TOOL_NAMES
from bio_ce.storage.backup import validate_database
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


SERVER_NAME = "bio-ce"
CLI_TIMEOUT_SECONDS = 30  # each AI tool CLI command (mcp add / remove / get, --version)
CLI_NAMES = {"codex": "Codex", "claude": "Claude Code"}  # for messages the person reads
DESKTOP = claude_desktop.HOST  # the Claude desktop chat app: no CLI, BIO CE edits its settings file (v0.4.3 E-1)
HOSTS = ("codex", "claude", DESKTOP)
_PERSONAL_SCOPE = MemoryScope("bio-ce-personal", "default")
_EXPECTED_TOOLS = set(TOOL_NAMES)


class MCPConnectionError(RuntimeError):
    """A host could not be connected or disconnected safely."""


class MCPConnectionConsentRequired(MCPConnectionError):
    """The caller did not provide explicit approval for a host config change."""


class MCPConnectionConflict(MCPConnectionError):
    """A different entry already owns the BIO CE MCP server name."""


@dataclass(frozen=True, slots=True)
class HostStatus:
    host: str
    installed: bool
    connected: bool
    configuration_conflict: bool = False
    legacy: bool = False
    mode: str | None = None
    connection_id: str | None = None
    hooks_installed: bool = False
    # Codex only: whether BIO CE's entry shows its tools in code mode (codex_options states), else None.
    code_mode: str | None = None
    # The BIO CE memory skill file (memory_skill states), and for Codex its optional AGENTS.md block.
    skill: str | None = None
    agents_block: str | None = None
    # v0.5 V4 (BIO_CE_V05_MODEL.md §7.3): tool approvals made before the space tools; the card offers the update.
    approvals_outdated: bool = False
    # D-159 (owner 2026-12-05): the host's entry runs BIO CE's own server for a connection this data does not know
    # (the data folder was removed while the AI app stayed connected). Shown as disconnected; connecting again
    # replaces the entry after a backup. Not a configuration conflict (that is another program's ``bio-ce`` entry).
    stale: bool = False


@dataclass(frozen=True, slots=True)
class CodeModeResult:
    """Outcome of adding Codex's code-mode option. ``state``: applied, already_applied, user_set,
    unsupported, not_applied (the file could not be edited safely), or restored (written, failed the
    check, and the previous file was put back)."""

    state: str
    detail: str
    backup_file: Path | None = None
    codex_version: str | None = None


@dataclass(frozen=True, slots=True)
class SkillResult:
    """One skill file change. ``state``: installed, updated, unchanged, kept_modified, removed, absent."""

    state: str
    path: Path
    backup_file: Path | None = None


# v0.5 V1 (owner 2026-11-24; BIO_CE_V05_MODEL.md §7): every connection looks the same. The ratings shown before
# ("Available", "Limited", "Not verified") are gone; what really differs between hosts is stated as facts, and
# only in the diagnostics (Advanced → Diagnose). Facts are what BIO CE itself sets up (host_setup.SUPPORTED,
# host_hooks, memory_skill), not judgements of a host's model.
HOST_FACTS = {
    "claude": (
        "Claude Code: BIO CE recalls memories at the start of a conversation and with each prompt (session hooks) "
        "and installs the memory skill in Claude Code's skills folder."
    ),
    DESKTOP: (
        "Claude app: it has no session hooks, so nothing is recalled automatically at the start of a chat; its model "
        "uses BIO CE's tools when it calls them. The memory skill is added by uploading a ZIP in Claude "
        "(Customize → Skills)."
    ),
    "codex": (
        "Codex: BIO CE recalls memories at the start of a conversation and with each prompt (session hooks; Codex "
        "asks you to approve new hooks with /hooks) and installs the memory skill and an AGENTS.md block. Codex runs "
        "its standard models in code mode; with Codex 0.166 and later BIO CE sets the omit_tools_from option so "
        "the model sees BIO CE's tools."
    ),
}


def host_facts(host: str) -> str:
    """What BIO CE sets up for this host, as facts (diagnostics only)."""
    return HOST_FACTS.get(host, f"{host}: BIO CE registers its server; no session hooks or skill are set up.")


@dataclass(frozen=True, slots=True)
class ConnectionResult:
    host: str
    connected: bool
    already_configured: bool
    backup_file: Path | None
    code_mode: CodeModeResult | None = None
    # Design R2 D18 (owner 2026-11-21): a new connection starts in Auto memory, saving what the user said directly.
    # False when allowing BIO CE's tools in the host failed: the connection then stays Read only.
    auto_memory: bool = False


@dataclass(frozen=True, slots=True)
class DiagnosticCheck:
    """One read-only diagnostic step. ``outcome`` is pass, fail, info, or skip."""

    name: str
    outcome: str
    detail: str


class MCPConnectionManager:
    """Run official host management CLIs and verify the local SDK route.

    Configuration backups are made only after explicit consent is passed.
    CLI output is captured and discarded so it cannot echo credentials or local
    configuration into the GUI, logs, or test evidence.
    """

    def __init__(
        self,
        database: str | Path,
        local_data_root: str | Path,
        *,
        env: Mapping[str, str] | None = None,
        sdk_verifier=None,
        server_executable: Path | None = None,
    ) -> None:
        self.database = Path(database).expanduser().resolve()
        self.local_data_root = Path(local_data_root).expanduser().resolve()
        self.env = dict(os.environ if env is None else env)
        self._sdk_verifier = sdk_verifier or self._verify_local_sdk
        self._control: ControlStore | None = None
        # The uninstaller runs the MCP program itself (``disconnect-all``): it names the installation's program.
        self._server_override = Path(server_executable) if server_executable is not None else None

    @property
    def control(self) -> ControlStore:
        """Grants for host connections, kept beside the memory database."""
        if self._control is None:
            self._control = ControlStore(control_database_for(self.database))
        return self._control

    def close(self) -> None:
        if self._control is not None:
            self._control.close()
            self._control = None

    def detect(self) -> tuple[HostStatus, ...]:
        return tuple(self.status(host) for host in HOSTS)

    def status(self, host: str) -> HostStatus:
        if host == DESKTOP:
            return self._desktop_status()
        host = _validate_host(host)
        executable = self._find_cli(host)
        if executable is None:
            return HostStatus(host, False, False)
        try:
            entry = self._read_entry(host)
        except MCPConnectionError:
            return HostStatus(host, True, False, True)
        if entry is None:
            return HostStatus(host, True, False)
        grant = self._grant_for_entry(host, entry)
        if grant is not None:
            hooks = host_hooks.hooks_installed(
                host_hooks.hooks_path(host, self.env), self._server_executable(), grant.connection_id
            )
            return HostStatus(host, True, True, mode=grant.mode, connection_id=grant.connection_id,
                              hooks_installed=hooks,
                              code_mode=self._code_mode_state() if host == "codex" else None,
                              skill=memory_skill.file_state(self.memory_skill_path(host),
                                                            self._skill_mode(grant.connection_id)),
                              agents_block=(memory_skill.agents_state(memory_skill.agents_path(self.env),
                                                                      self._skill_mode(grant.connection_id))
                                            if host == "codex" else None),
                              approvals_outdated=host_hooks.tool_approval_outdated(
                                  host, host_hooks.tool_approval_path(host, self.env)))
        if self._matches_legacy_server(entry):
            return HostStatus(host, True, True, legacy=True, mode=MODE_READ_ONLY)
        if self._is_stale(host, entry):
            return HostStatus(host, True, False, stale=True)
        return HostStatus(host, True, False, True)

    def connect(self, host: str, *, approved: bool = False) -> ConnectionResult:
        if approved is not True:
            raise MCPConnectionConsentRequired("Host registration requires explicit user approval.")
        if host == DESKTOP:
            return self._desktop_connect()
        host = _validate_host(host)
        if self._find_cli(host) is None:
            raise MCPConnectionError(f"{CLI_NAMES.get(host, host)} CLI is not installed.")
        try:
            validate_database(self.database)
        except Exception as exc:
            raise MCPConnectionError("BIO CE personal database is not ready for a read-only connection.") from exc

        existing = self._read_entry(host)
        if existing is not None:
            grant = self._grant_for_entry(host, existing)
            if grant is not None:
                self._verify_or_raise(grant.connection_id, self._entry_token(existing))
                return ConnectionResult(host, True, True, None)
            if not self._matches_legacy_server(existing) and not self._is_stale(host, existing):
                raise MCPConnectionConflict(
                    "The server name bio-ce is already used by a different MCP configuration."
                )
            # A v0.2 read-only entry, or one whose connection this data no longer knows (D-159): replace it with a
            # managed connection.
            self._backup_config(host, self._config_path(host))
            self._run_cli(host, self._remove_arguments(host))
            if self._read_entry(host) is not None:
                # The sentence is translated as it is (ui/service_text.py), so it keeps "read-only".
                raise MCPConnectionError("BIO CE could not replace its earlier read-only host entry.")

        config_path = self._config_path(host)
        backup_file = self._backup_config(host, config_path)
        grant, token = self.control.create_grant(
            host, project=_PERSONAL_SCOPE.project, namespace=_PERSONAL_SCOPE.namespace
        )
        command, server_args = self._mcp_server_command(grant.connection_id)
        arguments = self._add_arguments(host, command, server_args, token)
        try:
            completed = self._run_cli(host, arguments)
        except MCPConnectionError:
            self.control.revoke(grant.connection_id)
            raise
        configured = self._read_entry(host)
        if completed.returncode != 0 or configured is None or self._grant_for_entry(host, configured) is None:
            self.control.revoke(grant.connection_id)
            if configured is not None:
                self._rollback_added(host, backup_file)
            raise MCPConnectionError("The host did not save the expected BIO CE MCP configuration.")

        try:
            self._sdk_verifier(self.database, _PERSONAL_SCOPE, command, server_args,
                               {TOKEN_ENVIRONMENT_VARIABLE: token})
        except Exception as exc:
            self.control.revoke(grant.connection_id)
            self._rollback_added(host, backup_file)
            raise MCPConnectionError(
                "BIO CE MCP verification failed; the host registration was rolled back."
            ) from exc
        auto = self._start_with_auto_memory(host, grant.connection_id)
        code_mode = self._apply_code_mode() if host == "codex" else None
        return ConnectionResult(host, True, False, backup_file, code_mode, auto)

    def connect_all(self, host: str, *, approved: bool = False):
        """Design R2 D22: connect with everything the tool supports, all or nothing (``host_setup.connect_all``)."""
        from bio_ce.host_setup import connect_all

        return connect_all(self, host, approved=approved)

    def disconnect_all(self, host: str, *, approved: bool = False):
        """Design R2 D22-6: take away everything connecting added (``host_setup.disconnect_all``)."""
        from bio_ce.host_setup import disconnect_all

        return disconnect_all(self, host, approved=approved)

    # "Other AI tool" connections (v1.2, owner 2026-12-07; bio_ce.other_tools): BIO CE makes the connection and the
    # text to paste, and never writes the other tool's files.

    def create_other_connection(self, name: str):
        from bio_ce import other_tools

        return other_tools.create(self, name)

    def other_connections(self):
        from bio_ce import other_tools

        return other_tools.connections(self)

    def rename_other_connection(self, connection_id: str, name: str):
        from bio_ce import other_tools

        return other_tools.rename(self, connection_id, name)

    def set_other_mode(self, connection_id: str, mode: str) -> Grant:
        from bio_ce import other_tools

        return other_tools.set_mode(self, connection_id, mode)

    def reissue_other_token(self, connection_id: str):
        from bio_ce import other_tools

        return other_tools.reissue(self, connection_id)

    def disconnect_other(self, connection_id: str) -> None:
        from bio_ce import other_tools

        other_tools.disconnect(self, connection_id)

    def delete_other_connection(self, connection_id: str) -> None:
        from bio_ce import other_tools

        other_tools.delete(self, connection_id)

    def is_automatic(self, host: str, status: HostStatus | None = None) -> bool:
        from bio_ce.host_setup import is_automatic

        return is_automatic(self, host, status)

    def _start_with_auto_memory(self, host: str, connection_id: str) -> bool:
        """Design R2 D18 (owner 2026-11-21): a local AI tool connected now starts in Auto memory with the save mode
        Curated (the connection's default): what the user said or confirmed is saved at once, a guess waits for
        review, and a retraction always does. Revisions and undo make a saved memory recoverable. As with a mode
        change, BIO CE's tools are allowed in the host first; when that fails, the connection stays Read only and
        the result says so. Connections made before keep their mode."""
        try:
            if host != DESKTOP:  # the Claude desktop app asks per tool itself
                self._sync_tool_approval(host, True)
            self.control.set_mode(connection_id, MODE_AUTO_MEMORY)
        except MCPConnectionError:
            return False
        return True

    def set_mode(self, host: str, mode: str) -> Grant:
        """Change what a connected host may do. Running servers apply it on their next call."""
        status = self.status(host)
        if not status.connected or status.connection_id is None:
            raise MCPConnectionError(
                "Reconnect this host in BIO CE first; only connections made by this version can change modes."
            )
        if host == DESKTOP:
            return self.control.set_mode(status.connection_id, mode)  # the app asks per tool itself
        auto = mode == MODE_AUTO_MEMORY
        if auto:
            # Allow BIO CE's tools first: if that fails, the mode stays as it was.
            self._sync_tool_approval(host, True)
            return self.control.set_mode(status.connection_id, mode)
        grant = self.control.set_mode(status.connection_id, mode)
        self._sync_tool_approval(host, False)
        return grant

    def connection_settings(self, host: str) -> dict | None:
        """Save mode and project-space access for a connected host, or None when it is not connected."""
        status = self.status(host)
        if not status.connected or status.connection_id is None:
            return None
        return self.control.connection_settings(status.connection_id)

    def personal_access(self, host: str) -> tuple[bool, bool] | None:
        """(can_read, can_write) in Personal for a connected host, None when it is not connected."""
        status = self.status(host)
        if not status.connected or status.connection_id is None:
            return None
        return self.control.personal_access(status.connection_id)

    def set_personal_access(self, host: str, *, can_read: bool, can_write: bool) -> tuple[bool, bool]:
        """Running servers apply the change on their next call. The app asks for the transfer consent first."""
        status = self.status(host)
        if not status.connected or status.connection_id is None:
            raise MCPConnectionError("Connect this host in BIO CE first.")
        return self.control.set_personal_access(status.connection_id, can_read=can_read, can_write=can_write)

    def set_connection_settings(self, host: str, *, save_mode: str | None = None,
                                all_projects: bool | None = None) -> dict:
        """Running servers apply the change on their next call, like a mode change."""
        status = self.status(host)
        if not status.connected or status.connection_id is None:
            raise MCPConnectionError("Connect this host in BIO CE first.")
        return self.control.set_connection_settings(status.connection_id, save_mode=save_mode,
                                                    all_projects=all_projects)

    def _sync_tool_approval(self, host: str, enabled: bool) -> None:
        path = host_hooks.tool_approval_path(host, self.env)
        if not enabled and not path.is_file():
            return
        if host_hooks.tool_approval_enabled(host, path) == enabled and not (
                enabled and host_hooks.tool_approval_outdated(host, path)):
            return  # an approval list from before v0.5 is brought up to date when the user turns it on (V4, §7.3)
        self._backup_config(f"{host}-approvals", path)
        try:
            host_hooks.set_tool_approval(host, path, enabled)
        except (OSError, ValueError) as exc:
            raise MCPConnectionError(
                f"BIO CE could not update {host_name_for(host)}'s tool approvals in {path.name}; "
                "it was left unchanged."
            ) from exc

    def install_hooks(self, host: str, *, approved: bool = False) -> Path | None:
        """Add BIO CE's SessionStart/UserPromptSubmit hooks to the host's user settings."""
        if approved is not True:
            raise MCPConnectionConsentRequired("Installing host hooks requires explicit user approval.")
        host = _validate_host(host)
        entry = self._read_entry(host)
        grant = self._grant_for_entry(host, entry) if entry is not None else None
        if grant is None:
            raise MCPConnectionError("Connect this host first; hooks use the same BIO CE connection.")
        path = host_hooks.hooks_path(host, self.env)
        backup = self._backup_config(f"{host}-hooks", path)
        command = host_hooks.HookCommand(
            self._server_executable_or_raise(), self.database, grant.connection_id, self._entry_token(entry),
            () if getattr(sys, "frozen", False) else ("-m", "bio_ce"),
        )
        try:
            # The R2 §5.6 spike (Stop hook) only where the owner turned it on for this PC.
            host_hooks.install_hooks(host, path, command,
                                     stop_extract=self.env.get(host_hooks.STOP_EXTRACT_ENV) == "1")
        except (OSError, ValueError) as exc:
            raise MCPConnectionError(f"BIO CE could not update {path.name}; it was left unchanged.") from exc
        return backup

    def remove_hooks(self, host: str, *, approved: bool = False) -> Path | None:
        if approved is not True:
            raise MCPConnectionConsentRequired("Removing host hooks requires explicit user approval.")
        host = _validate_host(host)
        path = host_hooks.hooks_path(host, self.env)
        if not path.is_file():
            return None
        backup = self._backup_config(f"{host}-hooks", path)
        try:
            host_hooks.remove_hooks(path, self._server_executable())
        except (OSError, ValueError) as exc:
            raise MCPConnectionError(f"BIO CE could not update {path.name}; it was left unchanged.") from exc
        return backup

    def disconnect(self, host: str, *, approved: bool = False, remove_skill: bool = False,
                   remove_modified_skill: bool = False) -> ConnectionResult:
        if approved is not True:
            raise MCPConnectionConsentRequired("Host removal requires explicit user approval.")
        if host == DESKTOP:
            return self._desktop_disconnect()
        host = _validate_host(host)
        if self._find_cli(host) is None:
            raise MCPConnectionError(f"{CLI_NAMES.get(host, host)} CLI is not installed.")
        existing = self._read_entry(host)
        if existing is None:
            self._revoke_host(host)
            return ConnectionResult(host, False, False, None)
        if self._grant_for_entry(host, existing) is None and not self._matches_legacy_server(existing) \
                and not self._is_stale(host, existing):
            raise MCPConnectionConflict(
                "The configured bio-ce entry does not match BIO CE; it was left untouched."
            )
        # Revoke first: even if the host keeps a stale entry, its token no longer works.
        self._revoke_host(host)
        try:
            self._sync_tool_approval(host, False)
        except MCPConnectionError:
            pass  # the entry is removed below; leftover approvals then name a server that no longer exists
        backup_file = self._backup_config(host, self._config_path(host))
        self._run_cli(host, self._remove_arguments(host))
        if self._read_entry(host) is not None:
            raise MCPConnectionError(
                "BIO CE revoked this connection but could not remove its host entry. "
                "The configuration backup was retained."
            )
        if host == "codex":
            self._remove_orphan_code_mode_marker()
        try:
            hooks_file = host_hooks.hooks_path(host, self.env)
            if hooks_file.is_file():
                self._backup_config(f"{host}-hooks", hooks_file)
                host_hooks.remove_hooks(hooks_file, self._server_executable())
        except (OSError, ValueError, MCPConnectionError):
            pass  # hooks of a revoked connection print nothing, so leaving them is harmless
        if remove_skill:
            try:
                self._remove_skill_files(host, remove_modified_skill)
            except (OSError, MCPConnectionError):
                pass  # a leftover skill only names tools that no longer answer
        return ConnectionResult(host, False, False, backup_file)

    # Claude desktop app (v0.4.3 E-1) -------------------------------------------------------------------

    def desktop_config_path(self) -> Path | None:
        return claude_desktop.locate(self.env)[1]

    def _desktop_status(self) -> HostStatus:
        installed, path, _kind = claude_desktop.locate(self.env)
        if not installed or path is None:
            return HostStatus(DESKTOP, False, False)
        try:
            data, _raw = claude_desktop.read_config(path)
        except (OSError, ValueError):
            return HostStatus(DESKTOP, True, False, True)
        found = claude_desktop.entry(data)
        if found is None:
            return HostStatus(DESKTOP, True, False)
        grant = self._grant_for_entry(DESKTOP, found)
        if grant is None:
            stale = self._is_stale(DESKTOP, found)
            return HostStatus(DESKTOP, True, False, not stale, stale=stale)
        return HostStatus(DESKTOP, True, True, mode=grant.mode, connection_id=grant.connection_id,
                          skill=memory_skill.ABSENT)

    def _desktop_connect(self) -> ConnectionResult:
        installed, path, _kind = claude_desktop.locate(self.env)
        if not installed or path is None:
            raise MCPConnectionError("The Claude desktop app is not installed for this Windows user.")
        if not path.parent.is_dir():
            raise MCPConnectionError("Open the Claude desktop app once so it creates its settings, then connect.")
        try:
            validate_database(self.database)
        except Exception as exc:
            raise MCPConnectionError("BIO CE personal database is not ready for a read-only connection.") from exc
        try:
            data, original = claude_desktop.read_config(path)
        except (OSError, ValueError) as exc:
            raise MCPConnectionError("The Claude desktop settings file can't be read as JSON; BIO CE left it "
                                     "unchanged.") from exc
        existing = claude_desktop.entry(data)
        if existing is not None:
            grant = self._grant_for_entry(DESKTOP, existing)
            if grant is not None:
                self._verify_or_raise(grant.connection_id, self._entry_token(existing))
                return ConnectionResult(DESKTOP, True, True, None)
            if not self._is_stale(DESKTOP, existing):
                raise MCPConnectionConflict("The server name bio-ce is already used by a different MCP configuration.")
            # D-159: an entry whose connection this data no longer knows is replaced below (after the backup).
        backup_file = self._backup_config(DESKTOP, path)
        grant, token = self.control.create_grant(
            DESKTOP, project=_PERSONAL_SCOPE.project, namespace=_PERSONAL_SCOPE.namespace)
        command, server_args = self._mcp_server_command(grant.connection_id)
        written = claude_desktop.render(
            claude_desktop.with_entry(data, command, server_args, TOKEN_ENVIRONMENT_VARIABLE, token), original)
        try:
            claude_desktop.write_atomically(path, written)
            check, _raw = claude_desktop.read_config(path)
            if {k: v for k, v in check.items() if k != "mcpServers"} != \
                    {k: v for k, v in data.items() if k != "mcpServers"} or \
                    self._grant_for_entry(DESKTOP, claude_desktop.entry(check) or {}) is None:
                raise MCPConnectionError("The Claude desktop settings did not keep the expected entry.")
            self._sdk_verifier(self.database, _PERSONAL_SCOPE, command, server_args,
                               {TOKEN_ENVIRONMENT_VARIABLE: token})
        except Exception as exc:
            self.control.revoke(grant.connection_id)
            self._desktop_put_back(path, written, original)
            if isinstance(exc, MCPConnectionError):
                raise
            raise MCPConnectionError("BIO CE MCP verification failed; the Claude desktop settings were put "
                                     "back.") from exc
        auto = self._start_with_auto_memory(DESKTOP, grant.connection_id)
        return ConnectionResult(DESKTOP, True, False, backup_file, None, auto)

    def _desktop_put_back(self, path: Path, written: bytes, original: bytes | None) -> None:
        """Undo our write only if nobody changed the file since; otherwise keep the backup and say so."""
        try:
            current = path.read_bytes() if path.exists() else None
        except OSError:
            current = None
        if current is not None and current != written:
            raise MCPConnectionError("The Claude desktop settings changed meanwhile; BIO CE kept its backup and did "
                                     "not overwrite them.")
        if original is None:
            path.unlink(missing_ok=True)
        else:
            claude_desktop.write_atomically(path, original)

    def _desktop_disconnect(self) -> ConnectionResult:
        installed, path, _kind = claude_desktop.locate(self.env)
        self._revoke_host(DESKTOP)
        if not installed or path is None or not path.exists():
            return ConnectionResult(DESKTOP, False, False, None)
        try:
            data, original = claude_desktop.read_config(path)
        except (OSError, ValueError) as exc:
            raise MCPConnectionError("BIO CE revoked this connection, but the Claude desktop settings file can't be "
                                     "read, so its entry was left in place.") from exc
        found = claude_desktop.entry(data)
        if found is None:
            return ConnectionResult(DESKTOP, False, False, None)
        if not self._entry_matches(found, self._entry_connection(found)):
            raise MCPConnectionConflict("The configured bio-ce entry does not match BIO CE; it was left untouched.")
        backup_file = self._backup_config(DESKTOP, path)
        claude_desktop.write_atomically(path, claude_desktop.render(
            claude_desktop.without_entry(data, had_servers_key=False), original))
        if claude_desktop.entry(claude_desktop.read_config(path)[0]) is not None:
            raise MCPConnectionError("BIO CE revoked this connection but could not remove its entry. The settings "
                                     "backup was kept.")
        return ConnectionResult(DESKTOP, False, False, backup_file)

    @staticmethod
    def _entry_connection(found: Mapping[str, object]) -> str | None:
        args = found.get("args")
        if isinstance(args, list) and "--connection" in args:
            index = args.index("--connection")
            if index + 1 < len(args):
                return str(args[index + 1])
        return None

    def _desktop_diagnose(self, run_server_check: bool) -> tuple[DiagnosticCheck, ...]:
        installed, path, kind = claude_desktop.locate(self.env)
        checks = [DiagnosticCheck("Claude desktop app", "pass" if installed else "fail",
                                  ("Found the " + ("Microsoft Store" if kind == "msix" else "installer") + " version.")
                                  if installed else "The Claude desktop app was not found for this Windows user.")]
        if not installed or path is None:
            return tuple(checks)
        try:
            data, _raw = claude_desktop.read_config(path)
            checks.append(DiagnosticCheck("Settings file", "pass" if path.exists() else "info",
                                          f"{path}" if path.exists() else "Not created yet; open the app once."))
        except (OSError, ValueError):
            checks.append(DiagnosticCheck("Settings file", "fail", "The settings file can't be read as JSON."))
            return tuple(checks)
        found = claude_desktop.entry(data)
        grant = self._grant_for_entry(DESKTOP, found) if found is not None else None
        checks.append(DiagnosticCheck(
            "BIO CE entry", "pass" if grant is not None else ("fail" if found is not None else "info"),
            "Connected." if grant is not None else ("An entry named bio-ce exists but doesn't match BIO CE."
                                                    if found is not None else "Not connected.")))
        if grant is not None and run_server_check:
            try:
                self._verify_or_raise(grant.connection_id, self._entry_token(found))
                checks.append(DiagnosticCheck("Server check", "pass", "BIO CE's server answered search and read."))
            except MCPConnectionError as exc:
                checks.append(DiagnosticCheck("Server check", "fail", str(exc)))
        return tuple(checks)

    def skill_zip(self, host: str = DESKTOP) -> bytes:
        """The memory skill as a ZIP for Claude's Customize → Skills. The user uploads it; BIO CE never does."""
        status = self.status(host)
        mode = self._skill_mode(status.connection_id) if status.connection_id else memory_skill.CURATED
        return memory_skill.skill_zip(mode=mode)

    # Memory skill --------------------------------------------------------------------------------

    def _skill_mode(self, connection_id: str) -> str:
        """v0.5 V5 (BIO_CE_V05_MODEL.md §9.1): one skill text for every connection. The saving mode is not read any
        more; a "collect" value an old version left is ignored."""
        del connection_id
        return memory_skill.CURATED

    def memory_skill_path(self, host: str) -> Path:
        return memory_skill.skill_path(_validate_host(host), self.env)

    def install_memory_skill(self, host: str, *, approved: bool = False, replace_modified: bool = False,
                             agents_md: bool = False) -> tuple[SkillResult, SkillResult | None]:
        """Install or update the memory skill (and, for Codex if asked, the AGENTS.md block)."""
        if approved is not True:
            raise MCPConnectionConsentRequired("Installing the memory skill requires explicit user approval.")
        host = _validate_host(host)
        status = self.status(host)
        if not status.connected or status.connection_id is None:
            raise MCPConnectionError("Connect this host first; the skill uses its BIO CE connection.")
        path = self.memory_skill_path(host)
        mode = self._skill_mode(status.connection_id)
        state = memory_skill.file_state(path, mode)
        if state == memory_skill.CURRENT:
            skill = SkillResult("unchanged", path)
        elif state == memory_skill.MODIFIED and not replace_modified:
            skill = SkillResult("kept_modified", path)
        else:
            backup = self._backup_config(f"{host}-skill", path)
            path.parent.mkdir(parents=True, exist_ok=True)
            self._replace_file(path, memory_skill.render(mode=mode).encode("utf-8"))
            skill = SkillResult("installed" if state == memory_skill.ABSENT else "updated", path, backup)
        agents = None
        if agents_md and host == "codex":
            agents = self._install_agents_block(replace_modified, mode)
        if status.approvals_outdated:  # v0.5 V4 (§7.3): the user's Update also adds the space tools (backup first)
            self._sync_tool_approval(host, True)
        return skill, agents

    def remove_memory_skill(self, host: str, *, approved: bool = False,
                            remove_modified: bool = False) -> tuple[SkillResult, SkillResult | None]:
        if approved is not True:
            raise MCPConnectionConsentRequired("Removing the memory skill requires explicit user approval.")
        return self._remove_skill_files(_validate_host(host), remove_modified)

    def _remove_skill_files(self, host: str, remove_modified: bool) -> tuple[SkillResult, SkillResult | None]:
        path = self.memory_skill_path(host)
        state = memory_skill.file_state(path)
        if state == memory_skill.ABSENT:
            skill = SkillResult("absent", path)
        elif state == memory_skill.MODIFIED and not remove_modified:
            skill = SkillResult("kept_modified", path)
        else:
            backup = self._backup_config(f"{host}-skill", path)
            path.unlink()
            try:
                path.parent.rmdir()  # only if the user put nothing else there
            except OSError:
                pass
            skill = SkillResult("removed", path, backup)
        agents = None
        if host == "codex":
            agents_file = memory_skill.agents_path(self.env)
            agents_state = memory_skill.agents_state(agents_file)
            if agents_state == memory_skill.MODIFIED and not remove_modified:
                agents = SkillResult("kept_modified", agents_file)
            elif agents_state != memory_skill.ABSENT:
                backup = self._backup_config("codex-agents", agents_file)
                text = agents_file.read_text(encoding="utf-8")
                self._replace_file(agents_file, memory_skill.without_agents_block(text).encode("utf-8"))
                agents = SkillResult("removed", agents_file, backup)
        return skill, agents

    def _install_agents_block(self, replace_modified: bool, mode: str = memory_skill.CURATED) -> SkillResult:
        path = memory_skill.agents_path(self.env)
        state = memory_skill.agents_state(path, mode)
        if state == memory_skill.CURRENT:
            return SkillResult("unchanged", path)
        if state == memory_skill.MODIFIED and not replace_modified:
            return SkillResult("kept_modified", path)
        backup = self._backup_config("codex-agents", path)
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            text = ""
        path.parent.mkdir(parents=True, exist_ok=True)
        self._replace_file(path, memory_skill.with_agents_block(text, mode=mode).encode("utf-8"))
        return SkillResult("installed" if state == memory_skill.ABSENT else "updated", path, backup)

    # Codex code mode -----------------------------------------------------------------------------

    def codex_version(self) -> tuple[tuple[int, int, int] | None, str]:
        """The installed Codex CLI version, and the text it printed (for messages)."""
        try:
            completed = self._run_cli("codex", ("--version",))
        except MCPConnectionError:
            return None, ""
        lines = (completed.stdout or "").strip().splitlines()
        shown = lines[0][:80] if lines else ""
        return (codex_options.parse_codex_version(shown) if completed.returncode == 0 else None), shown

    def apply_codex_code_mode(self, *, approved: bool = False) -> CodeModeResult:
        """Add ``omit_tools_from = ["code_mode"]`` to BIO CE's Codex entry (for a connection made earlier)."""
        if approved is not True:
            raise MCPConnectionConsentRequired("Changing Codex settings requires explicit user approval.")
        status = self.status("codex")
        if not status.connected or status.connection_id is None or status.legacy:
            raise MCPConnectionError("Connect Codex in BIO CE first.")
        return self._apply_code_mode()

    def _code_mode_state(self) -> str | None:
        path = self._config_path("codex")
        try:
            return codex_options.option_state(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            return None

    def _apply_code_mode(self) -> CodeModeResult:
        """Write the option after a verified connection. The connection itself is never undone here."""
        version, shown = self.codex_version()
        if not codex_options.version_supported(version):
            minimum = ".".join(map(str, codex_options.MINIMUM_CODEX_VERSION))
            found = f"found {shown}" if shown else "its version could not be read"
            return CodeModeResult("unsupported", f"Codex {minimum} or later is needed ({found}).", None,
                                  shown or None)
        path = self._config_path("codex")
        for _attempt in range(2):
            try:
                original = path.read_bytes()
                raw = original.decode("utf-8")
                state = codex_options.option_state(raw)
            except (OSError, UnicodeError, ValueError):
                return CodeModeResult("not_applied", "Codex's settings file could not be read.", None, shown)
            if state == codex_options.APPLIED:
                return CodeModeResult("already_applied", "BIO CE's tools are already shown in code mode.", None,
                                      shown)
            if state == codex_options.USER_SET:
                return CodeModeResult("user_set", "Codex's settings already set omit_tools_from for bio-ce "
                                      "differently; BIO CE left it as it is.", None, shown)
            if state != codex_options.MISSING:
                return CodeModeResult("not_applied", "BIO CE's entry was not found in Codex's settings.", None,
                                      shown)
            try:
                updated = codex_options.add_option(raw)
            except ValueError as exc:
                return CodeModeResult("not_applied", f"BIO CE could not add the option safely ({exc}).", None,
                                      shown)
            backup = self._backup_config("codex-code-mode", path)
            if path.read_bytes() != original:
                continue  # Codex (or another app) rewrote the file meanwhile: start over once
            self._replace_file(path, updated.encode("utf-8"))
            if self._code_mode_written_correctly(path):
                return CodeModeResult("applied", "BIO CE's tools and instructions are now shown in Codex code "
                                      "mode.", backup, shown)
            self._restore_file(path, backup, original)
            return CodeModeResult("restored", "Codex did not accept the option, so BIO CE put the previous "
                                  "settings back.", backup, shown)
        return CodeModeResult("not_applied", "Codex's settings kept changing; BIO CE left them as they are.",
                              None, shown)

    def _code_mode_written_correctly(self, path: Path) -> bool:
        try:
            if codex_options.option_state(path.read_text(encoding="utf-8")) != codex_options.APPLIED:
                return False
            entry = self._read_entry("codex")
            if entry is None or self._grant_for_entry("codex", entry) is None:
                return False
            # Codex validates the whole file; a non-zero exit means it no longer reads its settings.
            return self._run_cli("codex", ("mcp", "get", SERVER_NAME)).returncode == 0
        except (OSError, UnicodeError, ValueError, MCPConnectionError):
            return False

    def _restore_file(self, path: Path, backup: Path | None, original: bytes) -> None:
        self._replace_file(path, original)
        try:
            healthy = self._run_cli("codex", ("mcp", "get", SERVER_NAME)).returncode == 0
        except MCPConnectionError:
            healthy = False
        if path.read_bytes() != original or not healthy:
            where = f" A copy is in {backup}." if backup is not None else ""
            raise MCPConnectionError("BIO CE could not confirm that Codex's settings were restored." + where)

    @staticmethod
    def _replace_file(path: Path, data: bytes) -> None:
        temporary = path.with_name(f"{path.name}.bio-ce-tmp")
        temporary.write_bytes(data)
        os.replace(temporary, path)

    def _remove_orphan_code_mode_marker(self) -> None:
        path = self._config_path("codex")
        try:
            raw = path.read_text(encoding="utf-8")
            cleaned = codex_options.remove_orphan_marker(raw)
        except (OSError, UnicodeError, ValueError):
            return
        if cleaned != raw:
            self._replace_file(path, cleaned.encode("utf-8"))

    def _revoke_host(self, host: str) -> None:
        for grant in self.control.grants():
            if grant.host == host:
                self.control.revoke(grant.connection_id)

    def diagnose(self, host: str, *, run_server_check: bool = True) -> tuple[DiagnosticCheck, ...]:
        """Explain the connection state without changing any host configuration.

        The optional server check starts the local read-only MCP server once
        and exercises search/read exactly like the post-connect verification.
        """
        if host == DESKTOP:
            return self._desktop_diagnose(run_server_check)
        host = _validate_host(host)
        checks: list[DiagnosticCheck] = []
        cli_found = self._find_cli(host) is not None
        checks.append(DiagnosticCheck(
            "Host command",
            "pass" if cli_found else "fail",
            f"The {host} command is available." if cli_found
            else f"The {host} command was not found on PATH. Install the host, open a new terminal to confirm "
                 f"`{host} --version` works, then refresh.",
        ))
        entry_ok = False
        try:
            entry = self._read_entry(host)
        except MCPConnectionError:
            checks.append(DiagnosticCheck(
                "Host settings", "fail",
                "The host MCP settings file could not be read. BIO CE will not change it until it is valid.",
            ))
        else:
            config_exists = self._config_path(host).is_file()
            checks.append(DiagnosticCheck(
                "Host settings", "pass",
                "The host MCP settings file is readable." if config_exists
                else "No host settings file exists yet; connecting will create one.",
            ))
            grant = self._grant_for_entry(host, entry) if entry is not None else None
            if entry is None:
                checks.append(DiagnosticCheck("BIO CE entry", "info", "BIO CE is not registered with this host."))
            elif grant is not None:
                entry_ok = True
                checks.append(DiagnosticCheck(
                    "BIO CE entry", "pass", "Registered and pointing at this BIO CE installation and database.",
                ))
                checks.append(DiagnosticCheck(
                    "Permissions", "info",
                    {"read_only": "Read only: the host can search and read memories.",
                     "auto_memory": "Auto memory: the host can also save and update memories under the BIO CE "
                                    "policy. Retractions wait for your approval.",
                     "paused": "Paused: the host cannot read or change memories until you resume it."}[grant.mode],
                ))
            elif self._matches_legacy_server(entry):
                entry_ok = True
                checks.append(DiagnosticCheck(
                    "BIO CE entry", "info",
                    "Registered by BIO CE v0.2 (read only, no permission controls). Reconnect to manage permissions.",
                ))
            else:
                checks.append(DiagnosticCheck(
                    "BIO CE entry", "fail",
                    f"Another MCP server already uses the name {SERVER_NAME}. BIO CE left it untouched; remove or "
                    "rename that entry in the host, then refresh.",
                ))
        try:
            validate_database(self.database)
        except Exception:
            database_ok = False
            checks.append(DiagnosticCheck(
                "Memory database", "fail", "The personal memory database could not be validated.",
            ))
        else:
            database_ok = True
            checks.append(DiagnosticCheck("Memory database", "pass", "The personal memory database is valid."))
        try:
            command, server_args = self._mcp_server_command()
        except MCPConnectionError as exc:
            checks.append(DiagnosticCheck("MCP server", "fail", str(exc)))
            return tuple(checks)
        checks.append(DiagnosticCheck("MCP server", "pass", "The BIO CE MCP server program is present."))
        if not run_server_check or not database_ok:
            checks.append(DiagnosticCheck(
                "Server check", "skip",
                "Skipped because the database is not valid." if not database_ok else "Not run.",
            ))
            return tuple(checks)
        try:
            self._sdk_verifier(self.database, _PERSONAL_SCOPE, command, server_args, {})
        except Exception:
            checks.append(DiagnosticCheck(
                "Server check", "fail",
                "The local MCP server did not start or did not answer the search/read check.",
            ))
        else:
            checks.append(DiagnosticCheck(
                "Server check", "pass",
                "The server started locally and answered a search/read check without changing anything. "
                "No AI model was called.",
            ))
        checks.append(DiagnosticCheck("Host", "info", host_facts(host)))
        if cli_found and not entry_ok:
            checks.append(DiagnosticCheck(
                "Next step", "info", "Select Connect to register BIO CE with this host.",
            ))
        return tuple(checks)

    def _verify_or_raise(self, connection_id: str, token: str | None) -> None:
        command, server_args = self._mcp_server_command(connection_id)
        try:
            self._sdk_verifier(self.database, _PERSONAL_SCOPE, command, server_args,
                               {TOKEN_ENVIRONMENT_VARIABLE: token or ""})
        except Exception as exc:
            raise MCPConnectionError("The configured BIO CE MCP server did not pass local SDK verification.") from exc

    def _server_executable(self) -> Path:
        """The program hosts start: the packaged MCP exe, or this Python when running from source."""
        if self._server_override is not None:
            return self._server_override
        if getattr(sys, "frozen", False):
            return Path(sys.executable).resolve().parent / "MCP" / "BIO-CE-MCP.exe"
        return Path(sys.executable).resolve()

    def _server_executable_or_raise(self) -> Path:
        executable = self._server_executable()
        if not executable.is_file():
            raise MCPConnectionError("The packaged MCP/BIO-CE-MCP.exe is missing beside the desktop app.")
        return executable

    def _mcp_server_command(self, connection_id: str | None = None) -> tuple[str, tuple[str, ...]]:
        command = str(self._server_executable_or_raise())
        args: tuple[str, ...] = () if getattr(sys, "frozen", False) else ("-m", "bio_ce")
        args = args + (
            "mcp-stdio",
            "--db",
            str(self.database),
            "--project",
            "bio-ce-personal",
            "--namespace",
            "default",
        )
        if connection_id is not None:
            args = args + ("--connection", connection_id)
        return command, args

    def _add_arguments(
        self, host: str, command: str, server_args: Sequence[str], token: str
    ) -> tuple[str, ...]:
        secret = f"{TOKEN_ENVIRONMENT_VARIABLE}={token}"
        if host == "codex":
            return ("mcp", "add", SERVER_NAME, "--env", secret, "--", command, *server_args)
        return (
            "mcp",
            "add",
            "--transport",
            "stdio",
            "--scope",
            "user",
            SERVER_NAME,
            "-e",
            secret,
            "--",
            command,
            *server_args,
        )

    def _remove_arguments(self, host: str) -> tuple[str, ...]:
        if host == "codex":
            return ("mcp", "remove", SERVER_NAME)
        return ("mcp", "remove", "--scope", "user", SERVER_NAME)

    def _find_cli(self, host: str) -> Path | None:
        found = shutil.which(host, path=self.env.get("PATH"))
        if not found:
            return None
        path = Path(found)
        if path.suffix.lower() in {".cmd", ".bat"}:
            powershell_peer = path.with_suffix(".ps1")
            if powershell_peer.is_file():
                return powershell_peer
            return None
        return path

    def _run_cli(self, host: str, args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        executable = self._find_cli(host)
        if executable is None:
            raise MCPConnectionError(f"{CLI_NAMES.get(host, host)} CLI is not installed or cannot be launched safely.")
        if executable.suffix.lower() == ".ps1":
            powershell = shutil.which("powershell.exe", path=self.env.get("PATH"))
            if powershell is None:
                raise MCPConnectionError("Windows PowerShell is required to run the Codex CLI wrapper.")
            command = [
                powershell,
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(executable),
                *args,
            ]
        else:
            command = [str(executable), *args]
        try:
            return subprocess.run(
                command,
                cwd=str(self.database.parent),
                env=self.env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=CLI_TIMEOUT_SECONDS,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as exc:
            # D-155 (owner 2026-12-03): say which tool did not answer, and that pressing again may work.
            raise MCPConnectionError(
                f"{CLI_NAMES.get(host, host)} did not answer within {CLI_TIMEOUT_SECONDS} seconds. "
                "Press it again to try once more.") from exc
        except OSError as exc:
            raise MCPConnectionError(f"{host} MCP command could not be completed.") from exc

    def _config_path(self, host: str) -> Path:
        if host == "codex":
            profile = self.env.get("CODEX_HOME")
            if profile:
                return Path(profile).expanduser().resolve() / "config.toml"
            user_profile = self.env.get("USERPROFILE")
            base = Path(user_profile).expanduser() if user_profile else Path.home()
            return (base / ".codex" / "config.toml").resolve()
        profile = self.env.get("CLAUDE_CONFIG_DIR")
        if profile:
            return Path(profile).expanduser().resolve() / ".claude.json"
        user_profile = self.env.get("USERPROFILE")
        base = Path(user_profile).expanduser() if user_profile else Path.home()
        return (base / ".claude.json").resolve()

    def _read_entry(self, host: str) -> Mapping[str, object] | None:
        path = self._config_path(host)
        if not path.exists():
            return None
        try:
            raw = path.read_text(encoding="utf-8")
            if host == "codex":
                config = tomllib.loads(raw)
                entries = config.get("mcp_servers", {})
            else:
                config = json.loads(raw)
                entries = config.get("mcpServers", {})
            if not isinstance(entries, dict):
                raise ValueError("MCP server collection is not an object")
            if SERVER_NAME not in entries:
                return None
            entry = entries[SERVER_NAME]
            if not isinstance(entry, dict):
                raise ValueError("BIO CE MCP entry is not an object")
            return entry
        except (OSError, UnicodeError, ValueError, json.JSONDecodeError, tomllib.TOMLDecodeError) as exc:
            raise MCPConnectionError(
                f"{host} MCP configuration is unreadable; BIO CE left it unchanged."
            ) from exc

    def _entry_matches(self, entry: Mapping[str, object], connection_id: str | None) -> bool:
        try:
            command, args = self._mcp_server_command(connection_id)
        except MCPConnectionError:
            return False
        actual_command = entry.get("command")
        actual_args = entry.get("args", ())
        return (
            isinstance(actual_command, str)
            and os.path.normcase(os.path.normpath(actual_command))
            == os.path.normcase(os.path.normpath(command))
            and isinstance(actual_args, list)
            and tuple(str(value) for value in actual_args) == tuple(args)
        )

    def _is_stale(self, host: str, entry: Mapping[str, object]) -> bool:
        """D-159 (owner 2026-12-05): the entry runs BIO CE's own server (this program, this data) for a connection
        that does not authenticate here, as after the data folder was removed while the AI app stayed connected."""
        connection_id = self._entry_connection(entry)
        return connection_id is not None and self._entry_matches(entry, connection_id) \
            and self._grant_for_entry(host, entry) is None

    def _matches_legacy_server(self, entry: Mapping[str, object]) -> bool:
        """A v0.2 entry: same server and database, but no connection or token."""
        return self._entry_matches(entry, None)

    @staticmethod
    def _entry_token(entry: Mapping[str, object] | None) -> str:
        env = entry.get("env") if isinstance(entry, Mapping) else None
        value = env.get(TOKEN_ENVIRONMENT_VARIABLE) if isinstance(env, Mapping) else None
        return value if isinstance(value, str) else ""

    def _grant_for_entry(self, host: str, entry: Mapping[str, object]) -> Grant | None:
        """The active grant this host entry authenticates as, if it is a current BIO CE entry."""
        args = entry.get("args")
        if not isinstance(args, list) or "--connection" not in args:
            return None
        index = args.index("--connection")
        if index + 1 >= len(args):
            return None
        connection_id = str(args[index + 1])
        if not self._entry_matches(entry, connection_id):
            return None
        try:
            grant = self.control.authenticate(connection_id, self._entry_token(entry))
        except AccessDenied:
            return None
        return grant if grant.host == host else None

    def _backup_config(self, host: str, config_path: Path) -> Path | None:
        if not config_path.is_file():
            return None
        backup_root = self.local_data_root / "connections" / "backups"
        backup_root.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        destination = backup_root / f"{host}-mcp-config-{timestamp}-{uuid.uuid4().hex[:8]}.backup"
        try:
            shutil.copy2(config_path, destination)
        except OSError as exc:
            raise MCPConnectionError(
                "BIO CE could not back up the host MCP configuration; no host change was attempted."
            ) from exc
        return destination

    def _rollback_added(self, host: str, backup_file: Path | None) -> None:
        config_path = self._config_path(host)
        after_hash = _file_digest(config_path)
        try:
            self._run_cli(host, self._remove_arguments(host))
            if self._read_entry(host) is None:
                return
        except MCPConnectionError:
            pass
        # Restore only when the config is byte-for-byte unchanged since our add.
        # If another process changed it, keep the backup and refuse to overwrite.
        if after_hash is None or _file_digest(config_path) != after_hash:
            raise MCPConnectionError(
                "Automatic rollback could not be verified. The MCP configuration backup was retained."
            )
        try:
            if backup_file is None:
                config_path.unlink(missing_ok=True)
            else:
                temporary = config_path.with_name(f"{config_path.name}.{uuid.uuid4().hex}.restore")
                shutil.copy2(backup_file, temporary)
                os.replace(temporary, config_path)
            if self._read_entry(host) is not None:
                raise MCPConnectionError("BIO CE host entry remains after rollback.")
        except (OSError, MCPConnectionError) as exc:
            raise MCPConnectionError(
                "Automatic rollback failed. The MCP configuration backup was retained."
            ) from exc

    def _verify_local_sdk(
        self,
        database: Path,
        scope: MemoryScope,
        command: str,
        args: Sequence[str],
        env: Mapping[str, str] | None = None,
    ) -> None:
        try:
            from mcp import Client, StdioServerParameters, stdio_client
        except ImportError as exc:
            raise MCPConnectionError("The official Python MCP SDK is unavailable.") from exc

        store = SQLiteMemoryStore(database, read_only=True)
        try:
            sample = store.list_current(scope, limit=1)
        finally:
            store.close()

        stderr = tempfile.TemporaryFile(mode="w+t", encoding="utf-8")
        parameters = StdioServerParameters(command=command, args=list(args), env=dict(env) if env else None)

        async def exercise() -> None:
            from mcp.types import Implementation

            from bio_ce import display_version
            from bio_ce.authorship import SELF_CHECK_CLIENT

            # E1 (owner 2026-12-08): BIO CE's own check names itself, so the connection notes no other program.
            info = Implementation(name=SELF_CHECK_CLIENT, version=display_version())
            async with Client(stdio_client(parameters, errlog=stderr), client_info=info) as client:
                discovered = await asyncio.wait_for(client.list_tools(), timeout=15)
                if {tool.name for tool in discovered.tools} != _EXPECTED_TOOLS:
                    raise MCPConnectionError("The MCP tool set does not match this BIO CE version.")
                search = await asyncio.wait_for(
                    client.call_tool(
                        "bio_memory_search",
                        {
                            "project": scope.project,
                            "namespace": scope.namespace,
                            "query": "bioce-connection-probe-7d8f4a",
                            "limit": 1,
                        },
                    ),
                    timeout=15,
                )
                data = search.structured_content
                if search.is_error or not isinstance(data, dict):
                    raise MCPConnectionError("The MCP search probe failed.")
                # v1.1 D (N9): a connection with spaces answers without project/namespace and names its space; a
                # connection bound to one scope still gives both.
                if "project" in data or "namespace" in data:
                    if data.get("project") != scope.project or data.get("namespace") != scope.namespace:
                        raise MCPConnectionError("The MCP search probe returned an unexpected scope.")
                elif (scope.project, scope.namespace) != (DEFAULT_PROJECT, DEFAULT_NAMESPACE) \
                        or not isinstance(data.get("space"), dict):
                    raise MCPConnectionError("The MCP search probe returned an unexpected scope.")
                if sample:
                    record = sample[0]
                    read = await asyncio.wait_for(
                        client.call_tool(
                            "bio_memory_read",
                            {
                                "project": scope.project,
                                "namespace": scope.namespace,
                                "memory_id": record.memory_id,
                                "revision_id": record.revision_id,
                            },
                        ),
                        timeout=15,
                    )
                    read_data = read.structured_content
                    if (
                        read.is_error
                        or not isinstance(read_data, dict)
                        or read_data.get("memory_id") != record.memory_id
                        or read_data.get("revision_id") != record.revision_id
                    ):
                        raise MCPConnectionError("The MCP read probe did not match the selected revision.")
                else:
                    missing = await asyncio.wait_for(
                        client.call_tool(
                            "bio_memory_read",
                            {
                                "project": scope.project,
                                "namespace": scope.namespace,
                                "memory_id": "mem_bio_ce_connectprobe_0001",
                            },
                        ),
                        timeout=15,
                    )
                    if not missing.is_error:
                        raise MCPConnectionError("The MCP read probe did not fail closed for an absent ID.")

        try:
            asyncio.run(asyncio.wait_for(exercise(), timeout=40))
        finally:
            stderr.close()


def host_name_for(host: str) -> str:
    return {"codex": "Codex (CLI · desktop app)", "claude": "Claude Code", DESKTOP: "Claude desktop app"}.get(
        host, host)


def _validate_host(host: str) -> str:
    if host not in {"codex", "claude"}:
        raise ValueError("host must be codex or claude")
    return host


def _file_digest(path: Path) -> str | None:
    try:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


__all__ = [
    "AUTO_MEMORY_SUPPORT",
    "AutoMemorySupport",
    "CodeModeResult",
    "ConnectionResult",
    "SkillResult",
    "DiagnosticCheck",
    "HostStatus",
    "MCPConnectionConflict",
    "MCPConnectionConsentRequired",
    "MCPConnectionError",
    "MCPConnectionManager",
    "SERVER_NAME",
    "auto_memory_support",
]
