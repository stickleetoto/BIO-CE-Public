# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""What the webview screens may call (pywebview's js_api; BIO_CE_V05_MODEL.md §8 rule 3).

The public methods of ``Bridge`` are exactly ``rules.JS_API``; everything else is private (pywebview exposes only
public attributes). Reads change nothing. Writes go to the app's service objects: the desktop memory service
(bio_ce.desktop), its control store and the connection manager, the same objects the Tk screens used; never the
memory store or SQLite directly. Every call runs under one lock (pywebview calls from its own threads, and the
service has one connection and a current space), returns plain JSON data, and turns an error into
``{"ok": False, "error": ...}`` instead of raising into the page.

Rule 4: ``forget`` (the one permanent delete) runs only after ``dialogs.confirm_native``, a confirmation Windows shows
outside the page.

Owner 2026-11-30: there is no way for the person to write a memory here (no add, no edit); the person views, marks
wrong, goes back to a version, undoes what one tool wrote, makes and arranges spaces, moves memories, and forgets.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import functools
import json
import os
from pathlib import Path
import secrets
import sqlite3
import sys
import threading
from typing import Any, Callable

from bio_ce import brand, display_version
from bio_ce.auto_memory import MAX_WRITES_PER_HOUR
from bio_ce.authorship import OTHER_HOST, shown_author
from bio_ce.core.models import SnapshotChangedError
from bio_ce.spaces import PERSONAL_SPACE, Space
from bio_ce.webview import texts as screen_texts
from bio_ce.webview.rules import READ_METHODS

ALL_SPACES = "all"
DELETED = "deleted"
LIST_LIMIT = 300
IDLE_SERVER_SECONDS = 12 * 3600  # "end idle servers" ends only those with no request for this long (v0.4.4)
SUMMARY_CHARS = 280
HOST_ORDER = ("claude", "codex", "claude_desktop")
# The AI tools, and the names BIO CE itself writes into the activity log (owner's screen, 2026-11-30: rows from an
# earlier version's conversation capture showed as "bio-ce-capture").
HOST_NAMES = {"claude": "Claude Code", "codex": "Codex", "claude_desktop": "Claude app",
              "bio-ce-desktop": "BIO CE (you, in the app)", "bio-ce-import": "Import",
              "bio-ce-capture": "Conversation capture (earlier version)"}
HOST_NAMES_KO = {"claude": "Claude Code", "codex": "Codex", "claude_desktop": "Claude 앱",
                 "bio-ce-desktop": "BIO CE (앱에서 직접)", "bio-ce-import": "가져오기",
                 "bio-ce-capture": "대화 수집(이전 버전)"}
MODES = ("read_only", "auto_memory", "paused")


@dataclass
class Context:
    """What the bridge works with. ``service``, ``control`` and ``connections`` are None until the data is open
    (before the first-run notice is accepted, or when a data file was refused)."""

    paths: Any
    dialogs: Any  # confirm_native(title, message) -> bool; ask_open_file(kinds); ask_save_file(name); ask_folder()
    service: Any = None
    control: Any = None
    connections: Any = None
    state: str = "ready"  # ready | privacy | refused | disk | failed
    problem: dict = field(default_factory=dict)
    open_data: Callable[[], None] | None = None  # opens service/control/connections after the notice
    clipboard: Callable[[str], None] | None = None
    open_file: Callable[[Path], None] | None = None


def _say(exc: BaseException) -> str:
    text = str(exc).strip()
    return text or type(exc).__name__


def _call(method):
    # D-160 (owner 2026-12-05): a read that meets another program's write in the middle is read once more; a write is
    # never run again. Either way the page then says to try again, not the storage's own words.
    reads = method.__name__ in READ_METHODS

    @functools.wraps(method)
    def run(self, *args):
        with self._lock:
            try:
                try:
                    result = method(self, *args)
                except SnapshotChangedError:
                    if not reads:
                        raise
                    result = method(self, *args)
            except SnapshotChangedError:
                return {"ok": False, "error": self._t("error.retry")}
            except Exception as exc:  # noqa: BLE001 - every failure is reported to the page, never raised into it
                return {"ok": False, "error": self._translated(exc)}
        if isinstance(result, dict) and "ok" not in result:
            result = {"ok": True, **result}
        return result
    return run


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Bridge:
    def __init__(self, context: Context, *, current_only=False) -> None:
        self._current_only = current_only
        self._ctx = context
        self._lock = threading.RLock()
        self._plans: dict[str, Any] = {}
        self._imports: dict[str, Any] = {}

    # Helpers (private) -----------------------------------------------------------------------------------------

    @property
    def _service(self):
        if self._ctx.service is None:
            raise RuntimeError("BIO CE's data is not open")
        return self._ctx.service

    @property
    def _control(self):
        if self._ctx.control is None:
            raise RuntimeError("BIO CE's connection file is not open")
        return self._ctx.control

    def _language(self) -> str:
        choice = "auto"
        if self._ctx.control is not None:
            try:
                choice = self._ctx.control.ui_language()
            except Exception:  # noqa: BLE001 - an unreadable setting: same as Windows
                choice = "auto"
        if choice in ("ko", "en"):
            return choice
        try:
            import ctypes
            lang = ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF
            return "ko" if lang == 0x12 else "en"
        except Exception:  # noqa: BLE001
            return "en"

    def _translated(self, exc: BaseException) -> str:
        """A service message in the screens' language (the same templates the Tk screens used)."""
        text = _say(exc)
        try:
            from bio_ce.ui import i18n
            from bio_ce.ui.service_text import say
        except Exception:  # noqa: BLE001 - the message as it is
            return text
        before = i18n.language()  # a process-wide setting: put back after (found 2026-11-30 by the commit run)
        try:
            i18n.set_language(self._language())
            return screen_texts.particles(say(text) or text)  # "Codex가", not "Codex이(가)" (1.0.0-rc1)
        except Exception:  # noqa: BLE001 - the message as it is
            return text
        finally:
            i18n.set_language(before)

    def _t(self, key: str, **values) -> str:
        text = screen_texts.texts(self._language()).get(key, key)
        return screen_texts.particles(text.format(**values)) if values else text

    def _host_name(self, host: str) -> str:
        names = HOST_NAMES_KO if self._language() == "ko" else HOST_NAMES
        if host in names:
            return names[host]
        return "BIO CE" if str(host or "").startswith("bio-ce-") else host  # another internal name: never shown raw

    def _spaces(self) -> list[Space]:
        """Always first, then projects, then Personal (owner 2026-11-30); by name inside each group."""
        control = self._control
        spaces = list(control.spaces())
        if control.personal_enabled() and not any(s.is_personal for s in spaces):
            spaces.append(PERSONAL_SPACE)
        rank = {"always": 0, "project": 1, "personal": 2}
        return sorted(spaces, key=lambda s: (rank.get(s.recall_kind, 1), not s.is_general,
                                             s.display_name.casefold()))

    def _space(self, space_id: str) -> Space:
        found = next((s for s in self._spaces() if s.space_id == space_id), None)
        if found is None:
            raise ValueError("That space no longer exists.")
        return found

    def _archived_spaces(self) -> list[Space]:
        """Archived spaces: their deleted memories are listed, and can be brought back or forgotten (dev7)."""
        return [s for s in self._control.spaces(include_archived=True) if s.archived_at]

    def _space_any(self, space_id: str) -> Space:
        found = next((s for s in self._archived_spaces() if s.space_id == space_id), None)
        return found if found is not None else self._space(space_id)

    def _space_name(self, space: Space) -> str:
        if space.is_personal:
            return "개인" if self._language() == "ko" else "Personal"
        if space.is_general:
            return "일반" if self._language() == "ko" else "General"
        return space.display_name

    def _use(self, space: Space) -> None:
        self._service.use_space(space.curated)

    def _author(self, revision) -> dict[str, Any]:
        # v1.1 N12 (owner 2026-12-05): the author the AI tools see (E-9), an AI worked out for an old revision marked
        # as estimated; what is stored is unchanged.
        author = shown_author(revision) or {}
        kind = author.get("kind") or "unknown"
        key = author.get("host") if kind == "ai" and author.get("host") in ("codex", "claude", "claude_desktop",
                                                                             "chatgpt", OTHER_HOST) else kind
        name = self._t(f"author.{key}") if f"author.{key}" in screen_texts.KO else self._t("author.unknown")
        if key == OTHER_HOST:
            # v1.2 H2 (owner 2026-12-07): the author is the connection; it shows under its current name.
            name = self._other_name(author.get("connection_id")) or name
        client = author.get("client")
        if kind == "ai" and author.get("client_matches") is False and isinstance(client, dict) \
                and str(client.get("name") or "").strip():
            # v1.2 H7 (b), owner 2026-12-07: another program used this tool's connection (for example Grok Build
            # reading Claude Code's settings). Shown only; what is stored is unchanged.
            name = self._t("author.other_program", name=name, client=str(client["name"]).strip())
        if author.get("derived"):
            name = self._t("author.estimated", name=name)
        return {"kind": kind, "name": name, "connection_id": author.get("connection_id"), "host": author.get("host")}

    def _other_name(self, connection_id: str | None) -> str | None:
        from bio_ce import other_tools
        return other_tools.name_of(self._ctx.control, connection_id) if self._ctx.control is not None else None

    def _who(self, host: str, connection_id: str | None) -> str:
        """The AI tool in the activity and move lists: an "Other AI tool" connection by its name (v1.2)."""
        if host == OTHER_HOST:
            return self._other_name(connection_id) or self._t("author.other")
        return self._host_name(host)

    def _desktop_view(self):
        enabled = self._current_only() if callable(self._current_only) else self._current_only
        if not enabled:
            return None
        return self._service.project_view(self._control, self._spaces)

    def _flagged(self) -> set[str]:
        return {flag["memory_id"] for flag in self._control.open_flags()}

    def _row(self, space: Space, revision, created: str | None, flagged: set[str]) -> dict[str, Any]:
        content = " ".join((revision.content or "").split())
        return {"id": revision.memory_id, "space_id": space.space_id, "space": self._space_name(space),
                "title": revision.title, "summary": content[:SUMMARY_CHARS], "changed_at": revision.recorded_at,
                "created_at": created or revision.recorded_at, "author": self._author(revision)["name"],
                "flagged": revision.memory_id in flagged}

    # Reads ---------------------------------------------------------------------------------------------------

    @_call
    def texts(self) -> dict:
        language = self._language()
        return {"language": language, "texts": screen_texts.texts(language),
                "mark": {"tile": brand.TILE, "radius": brand.TILE_RADIUS, "lines": brand.LINES}}

    @_call
    def overview(self) -> dict:
        ctx = self._ctx
        result: dict[str, Any] = {"state": ctx.state, "version": display_version(), "problem": ctx.problem}
        if ctx.state != "ready":
            return result
        control = self._control
        result["personal_enabled"] = control.personal_enabled()
        try:
            counts = self._service.migration_counts(control)
        except Exception:  # noqa: BLE001 - nothing can be counted: nothing is asked
            counts = {}
        result["migration"] = counts if any(counts.values()) else None
        result["migration_folder"] = str(Path(os.environ.get("USERPROFILE") or Path.home()) / "Documents")
        result["first_setup"] = self._first_setup_hosts()
        return result

    def _first_setup_hosts(self) -> list[dict]:
        """R2 D22-3: on the first start with AI tools found and none connected, offer to connect them (once)."""
        control, manager = self._ctx.control, self._ctx.connections
        notice = "first_setup"
        try:
            if manager is None or control.notice_shown(notice):
                return []
            statuses = manager.detect()
            if any(status.connected for status in statuses):
                control.mark_notice_shown(notice)
                return []
            found = [status.host for status in statuses if status.installed and not status.configuration_conflict]
            if found:
                control.mark_notice_shown(notice)
            return [{"host": host, "name": self._host_name(host)} for host in found]
        except Exception:  # noqa: BLE001 - an older control file: nothing is asked
            return []

    @_call
    def spaces(self) -> dict:
        view = self._desktop_view()
        service = self._service
        before = service.scope
        rows, total, deleted = [], 0, 0
        try:
            for space in self._spaces():
                self._use(space)
                count = service.count() if view is None else view.listed_count(space.curated)
                total += count
                deleted += service.retracted_count()
                rows.append({"id": space.space_id, "name": self._space_name(space), "kind": space.recall_kind,
                             "count": count, "description": space.description, "general": space.is_general,
                             "personal": space.is_personal})
        finally:
            service.use_space(before)
        if view is not None:
            view.validate()
            return {"spaces": rows, "total": total, "deleted": deleted, "current_only": True}
        return {"spaces": rows, "total": total, "deleted": deleted}

    @_call
    def memories(self, space_id: str, query: str = "", sort: str = "changed", flagged_only: bool = False,
                 include_history: bool = False) -> dict:
        view = self._desktop_view()
        service = self._service
        before = service.scope
        words = [word for word in str(query or "").casefold().split() if word]
        flagged = self._flagged() if view is None else view.flagged
        chosen = self._spaces() if space_id == ALL_SPACES else [self._space(space_id)]
        rows: list[dict] = []
        try:
            for space in chosen:
                self._use(space)
                facts = service.memory_facts()
                if view is not None:
                    for revision, status in view.matching(space.curated, words, management=include_history is True,
                                                          flagged_only=flagged_only is True):
                        created = facts.get(revision.memory_id, {}).get("created_at")
                        rows.append({**self._row(space, revision, created, flagged), "status": status})
                    continue
                offset = 0
                while True:
                    page = service.list(limit=500, offset=offset)
                    for revision in page:
                        if words and not all(word in f"{revision.title}\n{revision.content or ''}".casefold()
                                             for word in words):
                            continue
                        if flagged_only and revision.memory_id not in flagged:
                            continue
                        rows.append(self._row(space, revision, facts.get(revision.memory_id, {}).get("created_at"),
                                              flagged))
                    if len(page) < 500:
                        break
                    offset += 500
        finally:
            service.use_space(before)
        if view is not None:
            view.validate()
        key = "created_at" if sort == "created" else "changed_at"
        rows.sort(key=lambda row: row[key] or "", reverse=True)
        return {"rows": rows[:LIST_LIMIT], "total": len(rows)}

    @_call
    def deleted(self, space_id: str = ALL_SPACES) -> dict:
        service = self._service
        before = service.scope
        chosen = (self._spaces() + self._archived_spaces()) if space_id == ALL_SPACES else [self._space_any(space_id)]
        rows = []
        try:
            for space in chosen:
                self._use(space)
                for entry in service.retracted(limit=500):
                    last = entry.last
                    content = " ".join((last.content or "").split())
                    rows.append({"id": last.memory_id, "space_id": space.space_id, "space": self._space_name(space),
                                 "title": last.title, "summary": content[:SUMMARY_CHARS],
                                 "deleted_at": entry.retracted_at, "author": self._author(last)["name"]})
        finally:
            service.use_space(before)
        rows.sort(key=lambda row: row["deleted_at"] or "", reverse=True)
        return {"rows": rows[:LIST_LIMIT], "total": len(rows)}

    @_call
    def memory(self, space_id: str, memory_id: str) -> dict:
        view = self._desktop_view()
        service, control = self._service, self._control
        space = self._space(space_id)
        before = service.scope
        try:
            self._use(space)
            current = service.read(memory_id)
            history = service.history(memory_id)
            flag = service.flag_of(control, memory_id)
        finally:
            service.use_space(before)
        versions = [{"id": rev.revision_id, "number": rev.revision_number, "at": rev.recorded_at,
                     "title": rev.title, "content": rev.content or "", "author": self._author(rev)["name"],
                     "current": rev.revision_id == current.revision_id}
                    for rev in reversed(history) if rev.content is not None]
        first = self._author(history[0]) if history else self._author(current)
        now = self._author(current)
        names = {s.project + "/" + s.namespace: self._space_name(s) for s in self._spaces()}
        for s in control.spaces(include_archived=True):
            names.setdefault(s.project + "/" + s.namespace, s.display_name)
        moves = []
        for row in control.space_moves_of(memory_id):
            moves.append({"id": row["move_id"], "at": row["moved_at"],
                          "source": names.get(f"{row['from_project']}/{row['from_namespace']}", row["from_project"]),
                          "target": names.get(f"{row['to_project']}/{row['to_namespace']}", row["to_project"]),
                          "by": self._who(self._connection_host(row.get("connection_id")), row.get("connection_id"))
                          if row.get("connection_id") else self._t("author.user_app"),
                          "undone": bool(row.get("undone_by")), "undoes": row.get("undoes")})
        targets = [{"id": s.space_id, "name": self._space_name(s)} for s in self._spaces()
                   if s.space_id != space.space_id]
        extra = {}
        if view is not None:
            status = view.status(space.curated, memory_id)
            extra["status"] = status
            for version in versions:
                latest = version["current"]
                version.update(latest=latest, current=latest and status == "current",
                               status=status if latest else "historical")
            view.validate()
        return {"memory": {**extra, "id": current.memory_id, "revision_id": current.revision_id, "title": current.title,
                           "content": current.content or "", "space_id": space.space_id,
                           "space": self._space_name(space), "number": current.revision_number,
                           "changed_at": current.recorded_at, "created_at": history[0].recorded_at if history
                           else current.recorded_at},
                "first": first, "now": now, "versions": versions, "moves": list(reversed(moves)),
                "flag": {"on": True, "id": str(flag["flag_id"]), "revision_id": flag["revision_id"],
                         "at": flag["created_at"]} if flag
                else {"on": False}, "targets": targets,
                "bulk": {"connection_id": now["connection_id"], "name": now["name"]} if now["kind"] == "ai"
                and now["connection_id"] else None}

    def _connection_host(self, connection_id: str | None) -> str:
        if not connection_id:
            return ""
        try:
            grant = self._control.grant(connection_id)
            return grant.host if grant is not None else connection_id
        except Exception:  # noqa: BLE001
            return connection_id

    @_call
    def connections(self) -> dict:
        manager, control = self._ctx.connections, self._control
        if manager is None:
            return {"cards": [], "others": []}
        from bio_ce import recalls
        personal_on = control.personal_enabled()
        cards = []
        statuses = {status.host: status for status in manager.detect()}
        for host in HOST_ORDER:
            status = statuses.get(host)
            if status is None:
                continue
            card: dict[str, Any] = {
                "host": host, "name": self._host_name(host), "installed": status.installed,
                "connected": status.connected, "conflict": status.configuration_conflict, "legacy": status.legacy,
                "stale": status.stale,
                "mode": status.mode, "hooks": None if host == "claude_desktop" else status.hooks_installed,
                "skill": status.skill, "approvals_outdated": bool(status.approvals_outdated),
                "code_mode": status.code_mode if host == "codex" else None, "connection_id": status.connection_id}
            if status.connected and status.connection_id:
                try:
                    card["refusals"] = sum(control.refusals(status.connection_id).values())
                    card["brakes"] = sorted(control.brakes(status.connection_id))
                    # Owner 2026-11-30: the hourly write cap shows like a brake, and the person releases it the same way.
                    if control.write_cap_reached(status.connection_id, MAX_WRITES_PER_HOUR):
                        card["brakes"].append("rate")
                except Exception:  # noqa: BLE001 - numbers only
                    card["refusals"], card["brakes"] = 0, []
                try:
                    card["missed"] = recalls.missed_recalls(Path(self._service.database).parent, control,
                                                            status.connection_id)
                except Exception:  # noqa: BLE001
                    card["missed"] = 0
                card["other_program"] = self._mismatch_client(control, status.connection_id)
                try:
                    settings = manager.connection_settings(host) or {}
                    card["all_projects"] = settings.get("all_projects", True)
                except Exception:  # noqa: BLE001
                    card["all_projects"] = True
                if personal_on:
                    try:
                        access = manager.personal_access(host)
                        card["personal"] = ("write" if access[1] else "read" if access[0] else "none") \
                            if access else "none"
                    except Exception:  # noqa: BLE001
                        card["personal"] = "none"
                else:
                    card["personal"] = "off"
            cards.append(card)
        try:
            others = self._other_cards(manager, control)
        except Exception:  # noqa: BLE001 - the three tools' cards still show
            others = []
        return {"cards": cards, "others": others}

    @staticmethod
    def _mismatch_client(control, connection_id: str) -> dict | None:
        """v1.2 H7 (owner 2026-12-08, E1): a client whose name does not fit this tool used its connection (noted by
        the MCP server); the card says another program uses it. Reconnecting makes a new connection without it."""
        try:
            raw = control.connection_notes(connection_id).get("mismatch_client")
            value = json.loads(raw) if raw else None
        except Exception:  # noqa: BLE001 - a note only
            return None
        if not isinstance(value, dict):
            return None
        return {key: str(value.get(key) or "") for key in ("name", "version", "at")}

    def _other_cards(self, manager, control) -> list[dict]:
        """v1.2 (owner 2026-12-07): the "Other AI tool" connections, oldest first. Never the token: it is shown once,
        when the connection is made or its token reissued."""
        from bio_ce import other_tools
        cards = []
        for found in manager.other_connections():
            card: dict[str, Any] = {
                "connection_id": found.connection_id, "name": found.name or self._t("author.other"),
                "mode": found.mode, "created_at": found.created_at, "used": found.used,
                "first_client": found.first_client, "other_client": found.other_client,
                "install_moved": other_tools.install_moved(manager, found), "token_kind": found.token_kind,
                "token_blocked": found.token_blocked}
            try:
                card["refusals"] = sum(control.refusals(found.connection_id).values())
                card["brakes"] = sorted(control.brakes(found.connection_id))
                if control.write_cap_reached(found.connection_id, MAX_WRITES_PER_HOUR):
                    card["brakes"].append("rate")
            except Exception:  # noqa: BLE001 - numbers only
                card["refusals"], card["brakes"] = 0, []
            cards.append(card)
        return cards

    @_call
    def activity(self) -> dict:
        rows = []
        for entry in self._control.recent_activity(limit=40):
            rows.append({"at": entry.recorded_at, "host": self._who(entry.host, entry.connection_id),
                         "action": entry.action,
                         "outcome": entry.outcome, "title": entry.title or "",
                         "code": (entry.detail or {}).get("code") if isinstance(entry.detail, dict) else None})
        return {"rows": rows}

    @_call
    def settings(self) -> dict:
        control, service = self._control, self._service
        aliases = control.space_aliases()
        folders: dict[str, list[dict]] = {}
        for space_id, key, label in control.folder_links():
            folders.setdefault(space_id, []).append({"key": key, "label": label})
        spaces = [{"id": s.space_id, "name": self._space_name(s), "kind": s.recall_kind,
                   "description": s.description, "aliases": aliases.get(s.space_id, []),
                   "folders": folders.get(s.space_id, []), "general": s.is_general, "personal": s.is_personal}
                  for s in self._spaces() if not s.is_personal]
        migration = None
        try:
            state = control.migration_state()
            if state:
                made = len(control.migration_items(state["batch_id"])) if state.get("batch_id") else 0
                migration = {"at": state.get("at"), "choice": state.get("choice"), "file": state.get("export"),
                             "made": made, "undone_at": state.get("undone_at"), "batch_id": state.get("batch_id")}
        except Exception:  # noqa: BLE001 - an older control file: nothing to show
            migration = None
        return {"spaces": spaces, "personal_enabled": control.personal_enabled(), "language": control.ui_language(),
                "backup_keep": control.auto_backup_keep(), "migration": migration,
                "diagnostics": self._diagnostics(service)}

    def _diagnostics(self, service) -> dict:
        from bio_ce.webview.runtime import webview2_version
        return {"app": display_version(), "webview": webview2_version() or "", "sqlite": sqlite3.sqlite_version,
                "data": str(Path(service.database).parent), "python": sys.version.split()[0]}

    @_call
    def skill_text(self, host: str) -> dict:
        from bio_ce import memory_skill
        return {"text": memory_skill.render(), "path": str(self._ctx.connections.memory_skill_path(host))
                if host != "claude_desktop" else ""}

    @_call
    def servers(self) -> dict:
        """BIO CE's running MCP servers: per connection, in total, and how many had no request for 12 hours."""
        records = [record for record in self._service.mcp_servers() if record.pid != os.getpid()]
        per: dict[str, int] = {}
        for record in records:
            if record.connection_id:
                per[record.connection_id] = per.get(record.connection_id, 0) + 1
        idle = sum(1 for record in records if record.idle_seconds() >= IDLE_SERVER_SECONDS)
        return {"total": len(records), "per_connection": per, "idle": idle, "idle_hours": IDLE_SERVER_SECONDS // 3600}

    # Writes: spaces ------------------------------------------------------------------------------------------

    @_call
    def create_space(self, name: str, description: str = "", always: bool = False) -> dict:
        from bio_ce.control_store import check_space_text
        control = self._control
        if str(description or "").strip():
            check_space_text(" ".join(str(description).split()))  # before the space exists: never half made
        made = control.create_space(" ".join(str(name or "").split()))
        if str(description or "").strip():
            control.set_space_description(made.space_id, description)
        control.set_space_recall(made.space_id, "always" if always else "relevant")
        return {"space": {"id": made.space_id, "name": made.display_name}}

    @_call
    def rename_space(self, space_id: str, name: str) -> dict:
        renamed = self._control.rename_space(space_id, " ".join(str(name or "").split()))
        return {"space": {"id": renamed.space_id, "name": renamed.display_name}}

    @_call
    def archive_space(self, space_id: str) -> dict:
        space = self._space(space_id)
        if space.is_general or space.is_personal:
            raise ValueError("General and Personal can't be archived.")
        self._control.archive_space(space_id)
        return {}

    @_call
    def set_space_details(self, space_id: str, description: str, aliases: list, always: bool) -> dict:
        control = self._control
        space = self._space(space_id)
        control.set_space_description(space_id, description or "")
        wanted = [" ".join(str(a).split()) for a in (aliases or []) if str(a).strip()]
        have = control.space_aliases().get(space_id, [])
        for alias in have:
            if alias not in wanted:
                control.remove_space_alias(space_id, alias)
        for alias in wanted:
            if alias not in have:
                control.add_space_alias(space_id, alias)
        if not space.is_personal:
            control.set_space_recall(space_id, "always" if always else "relevant")
        return {}

    @_call
    def link_folder(self, space_id: str) -> dict:
        folder = self._ctx.dialogs.ask_folder()
        if not folder:
            return {"cancelled": True}
        self._control.link_folder(space_id, folder)
        return {}

    @_call
    def unlink_folder(self, space_id: str, key: str) -> dict:
        self._control.unlink_folder(space_id, key)
        return {}

    # Writes: memories ----------------------------------------------------------------------------------------

    @_call
    def move(self, space_id: str, memory_id: str, target_id: str) -> dict:
        result = self._service.move_to_space(self._control, [memory_id], self._space(space_id),
                                             self._space(target_id))
        return {"result": {"moved": len(result["moved"]), "already": len(result["already_in_target"]),
                           "refused": [r.get("code") for r in result["refused"]],
                           "missing": len(result["not_found"])},
                "target": self._space_name(self._space(target_id))}

    @_call
    def undo_move(self, move_id: str) -> dict:
        result = self._service.undo_space_move(self._control, move_id)
        if result.get("status") == "undone":
            return {"result": result}
        # D-156 (owner 2026-12-04): say why it was refused (the page said only "That didn't work").
        key = "move.undo.already" if result.get("status") == "already_undone" else {
            "moved_since": "move.undo.moved_since", "unknown_move": "move.undo.unknown"}.get(result.get("code"),
                                                                                              "common.failed")
        return {"ok": False, "result": result, "error": self._t(key)}

    @_call
    def flag_wrong(self, space_id: str, memory_id: str) -> dict:
        service = self._service
        before = service.scope
        try:
            self._use(self._space(space_id))
            service.flag_wrong(self._control, memory_id)
        finally:
            service.use_space(before)
        return {}

    @_call
    def clear_flag(self, space_id: str, memory_id: str, revision_id: str, flag_id: str) -> dict:
        if (type(flag_id) is not str or not 1 <= len(flag_id) <= 19
                or not flag_id.isascii() or not flag_id.isdecimal() or str(int(flag_id)) != flag_id
                or type(revision_id) is not str or not revision_id):
            raise SnapshotChangedError()
        service = self._service
        before = service.scope
        try:
            self._use(self._space(space_id))
            if not service.clear_flag(self._control, memory_id, displayed_revision=revision_id,
                                      displayed_flag=int(flag_id)):
                raise SnapshotChangedError()
        finally:
            service.use_space(before)
        return {}

    @_call
    def revert_to(self, space_id: str, memory_id: str, expected_revision_id: str, target_revision_id: str) -> dict:
        service = self._service
        before = service.scope
        try:
            self._use(self._space(space_id))
            revision = service.revert_to(memory_id, expected_revision_id=expected_revision_id,
                                         target_revision_id=target_revision_id)
        finally:
            service.use_space(before)
        return {"revision_id": revision.revision_id}

    @_call
    def restore(self, space_id: str, memory_id: str) -> dict:
        service = self._service
        before = service.scope
        try:
            self._use(self._space_any(space_id))
            service.restore_retracted(memory_id)
        finally:
            service.use_space(before)
        # Owner 2026-11-30 (dev7): bringing back a memory of an archived space brings the space back.
        unarchived = self._service.unarchive_spaces_for(self._control, [memory_id])
        return {"unarchived": len(unarchived)}

    @_call
    def forget(self, space_id: str, memory_id: str) -> dict:
        """Rule 4: only after the confirmation Windows shows (dialogs.confirm_native), never from the page alone."""
        service, control = self._service, self._control
        space = self._space_any(space_id)  # dev7: a deleted memory of an archived space can be forgotten too
        before = service.scope
        try:
            self._use(space)
            try:
                current = service.read(memory_id)
            except Exception:  # noqa: BLE001 - a deleted memory: its last revision
                current = self._deleted_last(memory_id)
                if current is None:
                    raise
            title = current.title
            message = self._t("forget.native.message", title=title)
            kept = service.kept_count(memory_id)  # what an older version kept for it goes too (V5, also when deleted)
            if kept:
                message += "\n" + self._t("forget.native.kept", count=kept)

            def impact():
                try:
                    active = self._current_only() if callable(self._current_only) else self._current_only
                    return service.forget_impact(control, current, active=active)
                except Exception:
                    raise SnapshotChangedError() from None

            before_delete = impact()
            if before_delete[1]:
                message += "\n\n" + self._t("forget.native.evidence")
            confirmed = self._ctx.dialogs.confirm_native(self._t("forget.native.title"), message)
            if not confirmed:
                return {"ok": False, "refused": True, "error": self._t("drawer.forget.refused")}
            if impact() != before_delete:
                raise SnapshotChangedError()
            result = service.forget(current, control=control, impact=before_delete)
        finally:
            service.use_space(before)
        return {"completed": bool(getattr(result, "completed", True)), "title": title}

    def _deleted_last(self, memory_id: str):
        """A deleted memory's last revision in the current space (the store lists 500 at a time)."""
        offset = 0
        while True:
            page = self._service.retracted(limit=500, offset=offset)
            for entry in page:
                if entry.last.memory_id == memory_id:
                    return entry.last
            if len(page) < 500:
                return None
            offset += 500

    @_call
    def bulk_preview(self, connection_id: str, period: str) -> dict:
        from bio_ce.webview.periods import period_bounds
        start, end = period_bounds(period)
        plan = self._service.bulk_revert_preview(self._control, connection_id, start, end)
        # Owner 2026-11-30 (dev6): what the connection moved in the period too, and its spaces left empty.
        moves = self._service.bulk_move_preview(self._control, connection_id, start, end, revisions=plan)
        token = secrets.token_hex(8)
        self._plans = {token: (plan, moves)}
        batches = [dict(batch) for batch in self._service.bulk_revert_batches(self._control)
                   if dict(batch).get("connection_id") == connection_id and not dict(batch).get("undoes")][:5]
        names = {(s.curated.project, s.curated.namespace): self._space_name(s)
                 for s in self._control.spaces(include_archived=True)}
        names.setdefault((PERSONAL_SPACE.curated.project, PERSONAL_SPACE.curated.namespace),
                         self._space_name(PERSONAL_SPACE))
        return {"token": token, "items": [{"title": item.title, "action": item.action} for item in plan.items],
                "skipped": [{"title": item.title, "reason": item.reason} for item in plan.skipped],
                "moves": [{"memory_id": item["memory_id"], "title": item["title"], "action": item["action"],
                           "reason": item.get("reason"), "from": names.get(tuple(item["from"]), item["from"][0]),
                           "to": names.get(tuple(item["to"]), item["to"][0])} for item in moves.items],
                "archive": list(moves.archive),
                "batches": [{"id": b["batch_id"], "at": b["created_at"], "count": b.get("changed", 0),
                             "undone": bool(b.get("undone_by"))} for b in batches]}

    @_call
    def bulk_apply(self, token: str) -> dict:
        pending = self._plans.pop(token, None)
        if pending is None:
            raise ValueError("Preview again first.")
        plan, moves = pending
        # Revisions first, where the preview found the memories; then the moves (bio_ce.bulk_moves).
        result = self._service.bulk_revert_apply(self._control, plan) if plan.items else None
        moved = self._service.bulk_move_apply(self._control, moves)
        return {"batch_id": result.batch_id if result else None, "done": len(result.done) if result else 0,
                "skipped": len(result.skipped) if result else 0, "moves_undone": moved["undone"],
                "moves_skipped": moved["skipped"], "archived": moved["archived"]}

    @_call
    def bulk_undo(self, batch_id: str) -> dict:
        result = self._service.bulk_revert_undo(self._control, batch_id)
        return {"batch_id": result.batch_id, "done": len(result.done), "skipped": len(result.skipped)}

    # Writes: connections -------------------------------------------------------------------------------------

    def _manager(self):
        if self._ctx.connections is None:
            raise RuntimeError("Connections are not available")
        return self._ctx.connections

    @_call
    def connect(self, host: str) -> dict:
        result = self._manager().connect_all(host, approved=True)
        if result.ok:
            return {}
        # D-155: host_setup.SetupResult keeps why in ``reason`` (the page showed only "Error: " when this read
        # ``detail``/``error``), in the screens' language like every other service message.
        return {"ok": False, "error": self._translated(RuntimeError(result.reason or result.failed_step or ""))}

    @_call
    def disconnect(self, host: str) -> dict:
        result = self._manager().disconnect_all(host, approved=True)
        # D-157 (owner 2026-12-04): the files another program changed meanwhile (only BIO CE's items were taken out
        # of them, the rest kept) reach the screen.
        return {"changed": [str(path) for path in (getattr(result, "changed_meanwhile", ()) or ())]}

    @_call
    def set_mode(self, host: str, mode: str) -> dict:
        if mode not in MODES:
            raise ValueError("unknown mode")
        self._manager().set_mode(host, mode)
        return {}

    @_call
    def set_hooks(self, host: str, on: bool) -> dict:
        manager = self._manager()
        (manager.install_hooks if on else manager.remove_hooks)(host, approved=True)
        return {}

    @_call
    def update_guidance(self, host: str, replace_edited: bool = False) -> dict:
        self._manager().install_memory_skill(host, approved=True, replace_modified=bool(replace_edited))
        return {}

    @_call
    def save_skill_zip(self, host: str = "claude_desktop") -> dict:
        """The memory skill as a ZIP for the person to upload in the Claude app (BIO CE never uploads it). A file of
        that name is never overwritten."""
        data = self._manager().skill_zip(host)
        path = self._ctx.dialogs.ask_save_file("bio-ce-memory.zip")
        if not path:
            return {"cancelled": True}
        try:
            with open(path, "xb") as handle:
                handle.write(data)
        except FileExistsError:
            return {"ok": False, "error": self._t("conn.zip.exists"), "exists": True}
        return {"path": str(path)}

    @_call
    def end_idle_servers(self) -> dict:
        """End the servers with no request for 12 hours; the page asks the person first. Nothing calls this on its
        own."""
        return {"ended": len(self._service.end_idle_mcp_servers(IDLE_SERVER_SECONDS))}

    @_call
    def apply_code_mode(self) -> dict:
        result = self._manager().apply_codex_code_mode(approved=True)
        return {"ok": result.state in ("applied", "already_applied"), "error": str(result.detail)}

    @_call
    def release_brake(self, host: str) -> dict:
        status = self._manager().status(host)
        if not status.connection_id:
            raise ValueError("not connected")
        released = self._control.release_brakes(status.connection_id, released_by="user_app")
        if self._control.write_cap_reached(status.connection_id, MAX_WRITES_PER_HOUR):
            self._control.release_write_cap(status.connection_id, released_by="user_app")
            released = [*released, "rate"]
        return {"released": released}

    @_call
    def set_personal_access(self, host: str, level: str) -> dict:
        read, write = level in ("read", "write"), level == "write"
        self._manager().set_personal_access(host, can_read=read, can_write=write)
        return {}

    @_call
    def set_all_projects(self, host: str, all_projects: bool) -> dict:
        self._manager().set_connection_settings(host, all_projects=bool(all_projects))
        return {}

    @_call
    def pause_all(self) -> dict:
        return {"paused": self._control.pause_all()}

    # Writes: "Other AI tool" connections (v1.2, owner 2026-12-07) ------------------------------------------------
    # BIO CE makes the connection and the text to paste; it never writes the other tool's files.

    @_call
    def create_other_connection(self, name: str) -> dict:
        """The snippets carry the token: this answer is the only time it is shown."""
        found, made = self._manager().create_other_connection(str(name or ""))
        return {"connection_id": found.connection_id, "name": found.name, "snippets": made.as_dict()}

    @_call
    def rename_other_connection(self, connection_id: str, name: str) -> dict:
        found = self._manager().rename_other_connection(str(connection_id or ""), str(name or ""))
        return {"name": found.name}

    @_call
    def set_other_mode(self, connection_id: str, mode: str) -> dict:
        if mode not in MODES:
            raise ValueError("unknown mode")
        self._manager().set_other_mode(str(connection_id or ""), mode)
        return {}

    @_call
    def reissue_other_token(self, connection_id: str) -> dict:
        """A new token on the same connection, in new snippets (shown once); the old token stops working."""
        found, made = self._manager().reissue_other_token(str(connection_id or ""))
        return {"connection_id": found.connection_id, "name": found.name, "snippets": made.as_dict()}

    @_call
    def disconnect_other(self, connection_id: str) -> dict:
        self._manager().disconnect_other(str(connection_id or ""))
        return {}

    @_call
    def delete_other_connection(self, connection_id: str) -> dict:
        self._manager().delete_other_connection(str(connection_id or ""))
        return {}

    @_call
    def release_other_brake(self, connection_id: str) -> dict:
        found = next((item for item in self._manager().other_connections()
                      if item.connection_id == connection_id), None)
        if found is None:
            raise ValueError("not connected")
        released = self._control.release_brakes(found.connection_id, released_by="user_app")
        if self._control.write_cap_reached(found.connection_id, MAX_WRITES_PER_HOUR):
            self._control.release_write_cap(found.connection_id, released_by="user_app")
            released = [*released, "rate"]
        return {"released": released}

    @_call
    def copy_text(self, text: str) -> dict:
        """Put a snippet on the clipboard (the Copy buttons); nothing is kept."""
        if self._ctx.clipboard is None:
            raise RuntimeError("The clipboard is not available")
        self._ctx.clipboard(str(text or ""))
        return {}

    # Writes: settings ----------------------------------------------------------------------------------------

    @_call
    def set_personal_enabled(self, on: bool) -> dict:
        self._control.set_personal_enabled(bool(on))
        return {}

    @_call
    def set_language(self, choice: str) -> dict:
        self._control.set_ui_language(choice)
        return {}

    @_call
    def set_backup_keep(self, keep: int) -> dict:
        return {"keep": self._control.set_auto_backup_keep(int(keep))}

    @_call
    def create_backup(self) -> dict:
        stamp = _now().astimezone().strftime("%Y%m%d-%H%M%S")
        path = self._ctx.dialogs.ask_save_file(f"BIO-CE-backup-{stamp}.sqlite3")
        if not path:
            return {"cancelled": True}
        made = self._service.create_backup(path)
        return {"path": str(made)}

    @_call
    def restore_backup(self) -> dict:
        from bio_ce.desktop import LeftoverSidecarsError  # the service's own error (the bridge stays above storage)
        path = self._ctx.dialogs.ask_open_file(("SQLite (*.sqlite3)", "*.sqlite3"))
        if not path:
            return {"cancelled": True}
        try:
            self._service.restore_backup(path, control=self._control)
        except LeftoverSidecarsError as exc:
            # The live file could not be opened again after the refusal (D-127): the app can't go on with it. Say
            # what the start screen says and show that screen from now on (the Tk app explained and closed).
            problem = {"kind": "refused", "name": exc.database.name,
                       "files": [f"{exc.database}-wal", f"{exc.database}-shm"], "detail": str(exc)}
            self._ctx.state, self._ctx.problem = "refused", problem
            return {"ok": False, "error": self._translated(exc), "refused": problem}
        return {}

    def _output_view(self):
        try:
            return self._service.output_view(self._control, self._desktop_view())
        except Exception:
            raise SnapshotChangedError() from None

    @_call
    def export_memories(self, space_ids: list) -> dict:
        from bio_ce.exporter import ExportOptions, write_export
        view = self._output_view()
        spaces = self._spaces()
        stamp = _now().astimezone().strftime("%Y%m%d")
        path = self._ctx.dialogs.ask_save_file(f"BIO-CE-memories-{stamp}.md")
        if not path:
            return {"cancelled": True}
        chosen = tuple(space_ids or [s.space_id for s in spaces if not s.is_personal])
        view.validate()
        if set(chosen) - {s.space_id for s in spaces}:
            raise ValueError("That space no longer exists.")
        result = self._service.export_text(spaces, ExportOptions(chosen), personal_allowed=True,
                                           aliases=self._control.space_aliases(), view=view)
        with view.publish():
            written = write_export(path, result.text)
        return {"path": str(written), "count": result.count}

    @_call
    def copy_context(self, space_ids: list, short: bool = False) -> dict:
        from bio_ce.context_copy import NORMAL, SHORT
        view = self._output_view()
        requested = set(space_ids or ["general"])
        spaces = [s for s in self._spaces() if s.space_id in requested]
        if requested != {s.space_id for s in spaces}:
            raise ValueError("That space no longer exists.")
        copied = self._service.copy_text(spaces, budget=SHORT if short else NORMAL, language=self._language(),
                                         view=view)
        text = str(getattr(copied, "text", copied))
        if self._ctx.clipboard is None:
            raise RuntimeError("The clipboard is not available")
        with view.publish():
            self._ctx.clipboard(text)
        return {"characters": len(text)}

    @_call
    def import_preview(self, source: str, space_id: str) -> dict:
        from bio_ce.importer import parse_text
        path = self._ctx.dialogs.ask_open_file(("Text (*.txt;*.md;*.json)", "*.txt;*.md;*.json"))
        if not path:
            return {"cancelled": True}
        raw = Path(path).read_bytes()
        text = raw.decode("utf-8-sig", errors="replace")
        spaces = self._spaces()
        planner = self._service.import_planner(spaces, size_limit=self._control.inbox_settings()["file_content_limit"])
        preview = planner.preview(parse_text(text), source=source, destination=space_id)
        token = secrets.token_hex(8)
        self._imports = {token: (preview, spaces)}
        states: dict[str, int] = {}
        for item in preview.items:
            states[item.state] = states.get(item.state, 0) + 1
        return {"token": token, "file": Path(path).name,
                "items": [{"content": item.content[:SUMMARY_CHARS], "state": item.state,
                           "sensitive": bool(item.sensitive)} for item in preview.items[:LIST_LIMIT]],
                "counts": states, "ready": preview.ready(),
                # Invisible control characters that became blanks (v0.4.5 item E; the Tk page said so too).
                "replaced": int(preview.summary().get("replaced", 0))}

    @_call
    def import_commit(self, token: str) -> dict:
        pending = self._imports.pop(token, None)
        if pending is None:
            raise ValueError("Preview again first.")
        preview, spaces = pending
        result = self._service.import_service(self._control, spaces).commit(preview)
        # Owner 2026-12-03 item 2 (the D-155 sweep): ImportResult keeps the count in ``stored`` (this read ``saved``
        # or ``count``, so every import said 0), and a partial import is not a success.
        if result.status == "partial":
            return {"ok": False, "count": result.stored,
                    "error": self._t("import.partial", count=result.stored, error=result.error or "")}
        return {"count": result.stored, "skipped": result.skipped}

    @_call
    def imports(self) -> dict:
        """The recent imports, newest first, with what "Undo import" would do (owner 2026-12-03, rc2)."""
        rows = []
        for batch in self._control.import_batches(limit=20):
            counts = batch.get("counts") or {}
            rows.append({"batch_id": batch["batch_id"], "created_at": batch["created_at"], "source": batch["source"],
                         "status": batch["status"], "memories": int(counts.get("memories", len(batch["memory_ids"]))),
                         "undone_at": batch.get("undone_at"), "can_undo": batch["status"] != "undone"})
        return {"rows": rows}

    @_call
    def import_undo(self, batch_id: str) -> dict:
        """Deletes (restorably) what one import brought in, except memories changed since (importer.undo)."""
        result = self._service.import_service(self._control, self._spaces()).undo(str(batch_id))
        return {"retracted": int(result["retracted"]), "kept": int(result["kept"]), "removed": int(result["removed"])}

    @_call
    def migrate(self, choice: str, folder: str) -> dict:
        service, control = self._service, self._control
        target = Path(folder or (Path(os.environ.get("USERPROFILE") or Path.home()) / "Documents"))
        if choice == "to_memories":
            outcome = service.migrate_to_memories(control, target)
        elif choice == "clear_all":
            outcome = service.migrate_clear_all(control, target)
        else:
            raise ValueError("unknown choice")
        return {"made": len(outcome.made), "skipped": len(outcome.not_applied), "file": str(outcome.export_path)}

    @_call
    def choose_folder(self) -> dict:
        folder = self._ctx.dialogs.ask_folder()
        return {"folder": str(folder) if folder else ""}

    @_call
    def undo_migration(self) -> dict:
        control = self._control
        state = control.migration_state() or {}
        if not state.get("batch_id"):
            raise ValueError("No migration to undo.")
        result = self._service.undo_migration(control, state["batch_id"])
        return {"undone": len(result.get("undone", ())), "skipped": len(result.get("skipped", ()))}

    @_call
    def acknowledge_privacy(self) -> dict:
        ctx = self._ctx
        if ctx.state != "privacy" or ctx.open_data is None:
            return {}
        ctx.open_data()
        return {"state": ctx.state}

    @_call
    def open_notices(self) -> dict:
        if getattr(sys, "frozen", False):
            path = Path(sys.executable).resolve().parent / "THIRD_PARTY_NOTICES"
        else:
            path = Path(__file__).resolve().parents[3] / "THIRD_PARTY_NOTICES.md"
        if self._ctx.open_file is not None:
            self._ctx.open_file(path)
        return {"path": str(path)}


__all__ = ["ALL_SPACES", "Bridge", "Context"]
