# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Setting an AI tool up in one step, and taking all of it away again (design R2 §13 D22, owner 2026-11-21).

**Connect = everything.** Connecting a tool registers BIO CE's server with it, adds the session hooks (memories
recalled when a conversation starts and with each prompt), installs the memory skill, and turns Auto memory on with
saving Curated (what the user said or confirmed is saved at once; a guess waits for review). A tool that cannot do a
part gets nothing for it, and the result says so (``SUPPORTED``): the Claude desktop app has no session hooks and
takes a skill only as an upload.

**All or nothing.** Every host file a step may write is read before the first step (``Journal``). When a step
fails, what this setup did is taken back: a file nobody else changed since our last write gets its earlier bytes
back (or is removed again when we created it); a file another program changed meanwhile loses only our items. A
new connection's grant is revoked. Nothing is left half connected; the result names the step and why.

**Disconnect = everything we added.** The journal is kept with the connection (in the app's connections folder,
never the tools' folders). Disconnecting puts each file back byte for byte when nobody else changed it since, and
otherwise removes only our items, then removes whatever of ours is still there (a connection made before this
version has no journal: only our items are removed).

Host files are backed up before they change (``MCPConnectionManager._backup_config``), never deleted when they were
there before, and only BIO CE's own entries are added or removed (S1). The MCP server still never creates the data
folder.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import uuid

from bio_ce import claude_desktop, host_hooks
from bio_ce.control_store import MODE_AUTO_MEMORY, SAVE_CURATED, control_database_for

DESKTOP = claude_desktop.HOST
REGISTER, AUTO_MEMORY, RECALL, SKILL = "register", "auto_memory", "recall", "skill"
STEPS = (REGISTER, AUTO_MEMORY, RECALL, SKILL)
SUPPORTED = {"claude": STEPS, "codex": STEPS, DESKTOP: (REGISTER, AUTO_MEMORY)}
DONE, ALREADY, UNSUPPORTED, KEPT_YOURS, FAILED, NOT_RUN = (
    "done", "already", "unsupported", "kept_yours", "failed", "not_run")


@dataclass(frozen=True)
class Step:
    name: str
    state: str  # DONE, ALREADY, UNSUPPORTED, KEPT_YOURS (a skill the user edited is left), FAILED, NOT_RUN
    detail: str = ""


@dataclass(frozen=True)
class SetupResult:
    host: str
    ok: bool
    steps: tuple[Step, ...]
    failed_step: str | None = None
    reason: str = ""
    # Files another program changed while the setup ran or since it: only our items were taken out of them.
    changed_meanwhile: tuple[str, ...] = ()
    new_connection: bool = False


def _digest(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except FileNotFoundError:
        return None


def host_files(manager, host: str) -> list[Path]:
    """Every host file a setup step may write, for ``host``."""
    if host == DESKTOP:
        path = manager.desktop_config_path()
        return [path] if path is not None else []
    files = [manager._config_path(host), host_hooks.hooks_path(host, manager.env),
             host_hooks.tool_approval_path(host, manager.env), manager.memory_skill_path(host)]
    unique: list[Path] = []
    for path in files:
        if path not in unique:
            unique.append(path)
    return unique


@dataclass
class Journal:
    """What a host's files were before setup, and what they were after our last write."""

    folder: Path
    entries: list[dict] = field(default_factory=list)  # {path, before (file name or None), before_sha, after_sha}
    created_dirs: list[str] = field(default_factory=list)
    state: str = "in_progress"

    @classmethod
    def folder_for(cls, manager, host: str) -> Path:
        return manager.local_data_root / "connections" / "setup" / host

    @classmethod
    def begin(cls, manager, host: str, files: list[Path]) -> "Journal":
        folder = cls.folder_for(manager, host)
        if folder.exists():
            shutil.rmtree(folder)
        folder.mkdir(parents=True)
        journal = cls(folder)
        for index, path in enumerate(files):
            entry = {"path": str(path), "before": None, "before_sha": _digest(path), "after_sha": None}
            if entry["before_sha"] is not None:
                entry["before"] = f"{index}.before"
                shutil.copy2(path, folder / entry["before"])
            journal.entries.append(entry)
            missing = []
            parent = path.parent
            while not parent.exists():
                missing.append(str(parent))
                parent = parent.parent
            journal.created_dirs.extend(item for item in missing if item not in journal.created_dirs)
        journal.save()
        return journal

    @classmethod
    def load(cls, manager, host: str) -> "Journal | None":
        folder = cls.folder_for(manager, host)
        try:
            data = json.loads((folder / "journal.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return cls(folder, list(data.get("entries", [])), list(data.get("created_dirs", [])),
                   str(data.get("state", "in_progress")))

    def save(self) -> None:
        temporary = self.folder / f"journal.{uuid.uuid4().hex}.tmp"
        temporary.write_text(json.dumps({"entries": self.entries, "created_dirs": self.created_dirs,
                                         "state": self.state}, indent=2), encoding="utf-8")
        os.replace(temporary, self.folder / "journal.json")

    def note_after(self) -> None:
        """After one of our writes: the files as they are now are ours to put back."""
        for entry in self.entries:
            entry["after_sha"] = _digest(Path(entry["path"]))
        self.save()

    def put_back(self) -> tuple[list[Path], list[Path]]:
        """Files nobody else changed since our last write get their earlier bytes; returns (put back, changed by
        another program meanwhile)."""
        restored, changed = [], []
        for entry in self.entries:
            path = Path(entry["path"])
            now = _digest(path)
            if now == entry["before_sha"]:
                continue
            if now is not None and now == entry["after_sha"] or now is None and entry["after_sha"] is None:
                if entry["before"] is None:
                    path.unlink(missing_ok=True)
                else:
                    temporary = path.with_name(f"{path.name}.{uuid.uuid4().hex}.bio-ce-restore")
                    shutil.copy2(self.folder / entry["before"], temporary)
                    os.replace(temporary, path)
                restored.append(path)
            else:
                changed.append(path)
        for folder in sorted(self.created_dirs, key=len, reverse=True):
            try:
                Path(folder).rmdir()  # only when empty: something else may live there now
            except OSError:
                pass
        return restored, changed

    def keep_before_as_backups(self, backups: Path, host: str) -> None:
        """D-159 (owner 2026-12-05): after a failed Connect again, each file as it was before the button was pressed
        stays in the backups folder (the journal's copies are dropped next). Never raises: the setup already failed."""
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        for entry in self.entries:
            if entry["before"] is None:
                continue
            try:
                backups.mkdir(parents=True, exist_ok=True)
                name = f"{host}-before-connect-again-{Path(entry['path']).name}-{stamp}-{uuid.uuid4().hex[:8]}.backup"
                shutil.copy2(self.folder / entry["before"], backups / name)
            except OSError:
                pass

    def drop(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)


def _remove_ours(manager, host: str) -> None:
    """Take out whatever of ours is still in the host's files (each removal changes a file only if ours is there)."""
    from bio_ce.connections import MCPConnectionError

    if host == DESKTOP:
        try:
            manager._desktop_disconnect()
        except MCPConnectionError:
            pass
        return
    for action in (lambda: manager._sync_tool_approval(host, False),
                   lambda: host_hooks.remove_hooks(host_hooks.hooks_path(host, manager.env),
                                                   manager._server_executable()),
                   lambda: manager._remove_skill_files(host, False)):
        try:
            action()
        except (OSError, ValueError, MCPConnectionError):
            pass
    try:
        if manager._read_entry(host) is not None:
            manager._run_cli(host, manager._remove_arguments(host))
        if host == "codex":
            manager._remove_orphan_code_mode_marker()
    except MCPConnectionError:
        pass


def connect_all(manager, host: str, *, approved: bool = False) -> SetupResult:
    """Connect ``host`` with everything it supports (see the module); all or nothing."""
    from bio_ce.connections import MCPConnectionConsentRequired, MCPConnectionError

    if approved is not True:
        raise MCPConnectionConsentRequired("Host registration requires explicit user approval.")
    supported = SUPPORTED[host]
    status = manager.status(host)
    if not status.installed:
        # D-155: the same sentence connections.connect says, so the screens can show (and translate) it.
        from bio_ce.connections import CLI_NAMES
        reason = f"{CLI_NAMES.get(host, host)} CLI is not installed."
        return SetupResult(host, False, (Step(REGISTER, FAILED, reason),), REGISTER, reason)
    new = not status.connected or status.legacy
    earlier = None if new else (status.mode, (manager.connection_settings(host) or {}).get("save_mode"))
    stale = Journal.load(manager, host)
    if stale is not None and stale.state == "in_progress":  # a setup that never finished (the app was closed)
        stale.put_back()
        stale.drop()
    journal = Journal.begin(manager, host, host_files(manager, host))
    steps: list[Step] = []
    current = REGISTER
    try:
        current = REGISTER
        if new:
            manager.connect(host, approved=True)
            steps.append(Step(REGISTER, DONE))
        else:
            steps.append(Step(REGISTER, ALREADY))
        journal.note_after()
        current = AUTO_MEMORY
        if manager.status(host).mode != MODE_AUTO_MEMORY:
            manager.set_mode(host, MODE_AUTO_MEMORY)
        manager.set_connection_settings(host, save_mode=SAVE_CURATED)
        steps.append(Step(AUTO_MEMORY, DONE))
        journal.note_after()
        current = RECALL
        if RECALL in supported:
            manager.install_hooks(host, approved=True)
            steps.append(Step(RECALL, DONE))
        else:
            steps.append(Step(RECALL, UNSUPPORTED))
        journal.note_after()
        current = SKILL
        if SKILL in supported:
            skill, _agents = manager.install_memory_skill(host, approved=True)
            steps.append(Step(SKILL, KEPT_YOURS if skill.state == "kept_modified" else DONE))
        else:
            steps.append(Step(SKILL, UNSUPPORTED))
        journal.note_after()
    except (MCPConnectionError, OSError, ValueError) as exc:
        steps.append(Step(current, FAILED, str(exc)))
        steps.extend(Step(name, NOT_RUN) for name in STEPS[STEPS.index(current) + 1:])
        if new:
            try:
                manager._revoke_host(host)
            except Exception:  # noqa: BLE001 - the files are put back below either way
                pass
        _restored, changed = journal.put_back()
        if new:
            _remove_ours(manager, host)
        elif earlier is not None:
            try:  # the connection's own settings as they were (its host files were put back above)
                manager.control.set_mode(status.connection_id, earlier[0])
                if earlier[1]:
                    manager.control.set_connection_settings(status.connection_id, save_mode=earlier[1])
            except Exception:  # noqa: BLE001 - reported as the failure below
                pass
        if status.stale:  # Connect again: the old entry, hooks and skill were taken out; their files stay backed up
            journal.keep_before_as_backups(manager.local_data_root / "connections" / "backups", host)
        journal.drop()
        return SetupResult(host, False, tuple(steps), current, str(exc),
                           tuple(str(path) for path in changed), new)
    journal.state = "done"
    journal.save()
    return SetupResult(host, True, tuple(steps), new_connection=new)


def disconnect_all(manager, host: str, *, approved: bool = False) -> SetupResult:
    """Take away everything connecting added (see the module); the files nobody else changed get their earlier bytes
    back."""
    from bio_ce.connections import MCPConnectionConsentRequired

    if approved is not True:
        raise MCPConnectionConsentRequired("Host removal requires explicit user approval.")
    try:
        manager._revoke_host(host)
    except Exception:  # noqa: BLE001 - its files are cleaned below either way
        pass
    journal = Journal.load(manager, host)
    changed: list[Path] = []
    if journal is not None:
        _restored, changed = journal.put_back()
    _remove_ours(manager, host)
    if journal is not None:
        journal.drop()
    return SetupResult(host, True, (), changed_meanwhile=tuple(str(path) for path in changed))


def uninstall_disconnect(app_dir: Path, env=None, *, report: Path | None = None) -> int:
    """For the uninstaller (D22-6): disconnect every AI tool whose settings start this installation's program, as the
    Connections page would. Always returns 0: the uninstall is never blocked (its own check still warns about
    anything left). Prints nothing. The data folder is never created here.

    Owner 2026-12-08 (B): the "Other AI tool" connections' tokens are blocked too (``other_tools.block_for_uninstall``:
    refused from now on, also by a running server; the connections, their names and the author history stay, and the
    person reissues the token after a reinstall). BIO CE does not know those tools' settings files, so it does not
    touch them: ``report`` (optional) receives their names, one "- name" line each (UTF-8), for the uninstaller to
    say that their "bio-ce" entries must be removed by hand. Nothing is written there when there are none."""
    from bio_ce import host_check
    from bio_ce.connections import MCPConnectionManager

    values = dict(os.environ if env is None else env)
    try:
        mask = host_check.references(app_dir, values)
        root = Path(values["LOCALAPPDATA"]) / "BIO-CE"  # the desktop app's AppDataPaths, without its UI imports
        program = host_check.server_executable(app_dir)
    except Exception:  # noqa: BLE001 - never block the uninstall
        return 0
    database = root / "data" / "memories.sqlite3"
    wanted = [host for host, bits in (("codex", host_check.CODEX_MCP | host_check.CODEX_HOOKS),
                                      ("claude", host_check.CLAUDE_MCP | host_check.CLAUDE_HOOKS),
                                      (DESKTOP, host_check.CLAUDE_DESKTOP_MCP)) if mask & bits]
    # The other tools' settings can't be checked: their tokens are blocked when this is a BIO CE installation (its
    # server program is there) and the data has a control file (never made here).
    others = program.is_file() and control_database_for(database).is_file()
    if (not wanted and not others) or not database.is_file():
        return 0
    manager = MCPConnectionManager(database, root, env=values, server_executable=program)
    names: list[str] = []
    try:
        for host in wanted:
            try:
                disconnect_all(manager, host, approved=True)
            except Exception:  # noqa: BLE001 - the next tool still gets disconnected
                pass
        if others:
            try:
                from bio_ce import other_tools

                names = other_tools.block_for_uninstall(manager.control)
            except Exception:  # noqa: BLE001 - never block the uninstall
                names = []
    finally:
        manager.close()
    if report is not None and names:
        try:
            Path(report).write_bytes("".join(f"- {name}\r\n" for name in names).encode("utf-8"))
        except OSError:
            pass
    return 0


def is_automatic(manager, host: str, status=None) -> bool:
    """Whether a connected tool has everything connecting would set up (an earlier connection may not): Auto memory,
    Curated saving, the session hooks and the skill where the tool supports them (a skill the user edited counts)."""
    status = status or manager.status(host)
    if not status.connected or status.legacy or status.mode != MODE_AUTO_MEMORY:
        return False
    # v0.5 V5: the saving mode is not read any more (an old "collect" value is ignored); connecting still writes
    # "curated", so a rollback to an earlier version finds the value it expects.
    if RECALL in SUPPORTED[host] and not status.hooks_installed:
        return False
    return SKILL not in SUPPORTED[host] or status.skill in ("current", "modified")


__all__ = ["ALREADY", "AUTO_MEMORY", "DONE", "FAILED", "Journal", "KEPT_YOURS", "NOT_RUN", "RECALL", "REGISTER",
           "SKILL", "STEPS", "SUPPORTED", "SetupResult", "Step", "UNSUPPORTED", "connect_all", "disconnect_all",
           "host_files", "is_automatic"]
