# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Connections: register BIO CE's MCP server with Codex (CLI and desktop app) or Claude Code."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from tkinter import ttk
import os
from pathlib import Path
import tkinter as tk

from bio_ce import codex_options, host_hooks, memory_skill
from bio_ce.connections import (
    CodeModeResult,
    DiagnosticCheck,
    HostStatus,
    MCPConnectionConflict,
    MCPConnectionError,
    SkillResult,
    auto_memory_support,
)
from bio_ce.control_store import (
    MODE_AUTO_MEMORY,
    MODE_PAUSED,
    MODE_READ_ONLY,
    AuditEntry,
)
from bio_ce.server_registry import ServerRecord, end_idle, running
from bio_ce.ui.dialogs import TextViewerDialog
from bio_ce.ui.format import HOST_COMMANDS, HOSTS, format_timestamp, host_name, preview, relative_time
from bio_ce.ui.hub.common import when
from bio_ce.ui.hub.data import REVIEWS
from bio_ce.ui.i18n import t
from bio_ce.ui.pages import Page
from bio_ce.ui.pages.dashboard import host_pill
from bio_ce.ui.service_text import say
from bio_ce.ui.theme import SPACE_L, SPACE_M, SPACE_S, SPACE_XL, SPACE_XS, SPACE_XXS
from bio_ce.ui.widgets import (
    Button,
    Card,
    ClampLabel,
    Disclosure,
    Pill,
    ScrollFrame,
    WrapLabel,
    caption_label,
    section_label,
)


# The cards that can find memory candidates in conversations, and the host name capture stores (R2 §11.1).
CAPTURE_HOSTS = {"claude": "claude-code", "codex": "codex"}


class _Texts(Mapping):
    """A table of texts built when it is read, so it follows the app's language (v0.4.4 U5)."""

    def __init__(self, build: Callable[[], dict]) -> None:
        self._build = build

    def __getitem__(self, key):
        return self._build()[key]

    def __iter__(self) -> Iterator:
        return iter(self._build())

    def __len__(self) -> int:
        return len(self._build())


HOST_DESCRIPTIONS = _Texts(lambda: {
    "codex": t("connections.host.codex"),
    "claude": t("connections.host.claude"),
    "claude_desktop": t("connections.host.claude_desktop"),
})
DESKTOP = "claude_desktop"


def desktop_restart() -> str:
    return t("connections.desktop.restart")


def desktop_skill_note() -> str:
    return t("connections.skill.desktop_note")


def app_closed_note() -> str:
    return t("connections.app_closed_note")


SKILL_LABELS = _Texts(lambda: {
    memory_skill.ABSENT: t("connections.skill.absent"),
    memory_skill.CURRENT: t("connections.skill.current"),
    memory_skill.OUTDATED: t("connections.skill.outdated"),
    memory_skill.MODIFIED: t("connections.skill.modified"),
})
SKILL_ACTIONS = _Texts(lambda: {
    memory_skill.ABSENT: t("connections.action.install"),
    memory_skill.CURRENT: t("connections.action.remove"),
    memory_skill.OUTDATED: t("connections.action.update"),
    memory_skill.MODIFIED: t("connections.action.replace"),
})
CODE_MODE_LABELS = _Texts(lambda: {
    codex_options.APPLIED: t("connections.code_mode.applied"),
    codex_options.MISSING: t("connections.off"),
    codex_options.USER_SET: t("connections.code_mode.user_set"),
})
PROVIDER_EXAMPLES = _Texts(lambda: {
    "codex": t("connections.provider.codex"),
    "claude": t("connections.provider.claude"),
    "claude_desktop": t("connections.provider.claude_desktop"),
})
# The access modes as this screen shows them (control_store.MODE_LABELS keeps the English names for the service).
MODE_TEXTS = _Texts(lambda: {
    MODE_READ_ONLY: t("connections.mode.read_only"),
    MODE_AUTO_MEMORY: t("connections.mode.auto_memory"),
    MODE_PAUSED: t("connections.mode.paused"),
})
# v0.4.4 §9.2: "End idle servers…" ends only servers with no request for this long. It runs only when the user
# asks: whether a host starts a new server after one is ended (spike S-MCP) is not known yet, so nothing ends
# servers on its own.
IDLE_SERVER_SECONDS = 12 * 3600
# Recent AI activity shows this many lines until the user asks for all (POLISH §3.1).
ACTIVITY_LINES = 5
_OUTCOME_STYLE = {
    "pass": ("success", "success"),
    "fail": ("error", "danger"),
    "info": ("info", "info"),
    "skip": ("dot", "text_muted"),
}


def settings_summary(settings: dict | None) -> str:
    """The space and saving settings a connection uses, for the Connect message ("Use all project spaces: on")."""
    settings = settings or {"all_projects": True, "save_mode": "curated"}
    projects = t("connections.summary.all") if settings.get("all_projects", True) \
        else t("connections.summary.general_only")
    saving = t("connections.summary.collect") if settings.get("save_mode") == "collect" \
        else t("connections.summary.curated")
    return t("connections.summary", projects=projects, saving=saving)


def host_message(host: str, status: HostStatus | None) -> str:
    name = host_name(host)
    command = HOST_COMMANDS[host]
    if status is None:
        return t("connections.status.unchecked", name=name)
    if not status.installed and host == DESKTOP:
        return t("connections.status.desktop_missing")
    if not status.installed:
        return t("connections.status.missing", command=command, name=name)
    if status.configuration_conflict:
        return t("connections.status.conflict", name=name)
    if status.connected and status.legacy:
        return t("connections.status.legacy", name=name)
    if status.connected and status.mode == MODE_AUTO_MEMORY:
        return t("connections.status.auto_memory", name=name)
    if status.connected and status.mode == MODE_PAUSED:
        return t("connections.status.paused", name=name)
    if status.connected:
        return t("connections.status.read_only", name=name)
    return t("connections.status.installed", name=name)


# What an AI tool asked for, by the stored action, in the review cards' words (one name for one thing, rc3).
ACTIVITY_ACTIONS = {"create": "hub.review.kind_create", "write": "hub.review.kind_create",
                    "update": "hub.review.kind_update", "retract": "hub.review.kind_retract"}

ACTIVITY_LABELS = _Texts(lambda: {
    "created": (t("connections.activity.created"), "success"),
    "updated": (t("connections.activity.updated"), "success"),
    "queued": (t("connections.activity.queued"), "info"),
    "duplicate": (t("connections.activity.duplicate"), "neutral"),
    "rejected": (t("connections.activity.rejected"), "warning"),
    "denied": (t("connections.activity.denied"), "warning"),
    "rate-limited": (t("connections.activity.rate_limited"), "warning"),
    "conflict": (t("connections.activity.conflict"), "warning"),
    "approved": (t("connections.activity.approved"), "success"),
    "rejected-by-user": (t("connections.activity.rejected_by_user"), "neutral"),
    "failed": (t("connections.activity.failed"), "danger"),
})


class HostCard(Card):
    """One AI tool. The summary (POLISH §3.1): name and status, the access segment, one settings line, a "Needs
    attention" line when there is something to act on (R2), and Connect or Reconnect. Everything else, including
    Disconnect and Diagnose (R3), is under "Details ▸", which starts closed and is never remembered (R5)."""

    def __init__(self, page: ConnectionsPage, master: tk.Misc, host: str) -> None:
        theme = page.theme
        super().__init__(master, theme, padding=SPACE_L)
        c = theme.colors
        self.page = page
        self.host = host
        self.status: HostStatus | None = None
        self.busy = False
        self.checks: tuple[DiagnosticCheck, ...] = ()
        body = self.body

        # Summary ------------------------------------------------------------
        header = tk.Frame(body, background=c.surface)
        header.pack(fill="x")
        self.header = header
        tile = tk.Frame(header, background=c.surface_alt, width=theme.px(40), height=theme.px(40))
        tile.pack(side="left", anchor="n")
        tile.pack_propagate(False)
        tk.Label(tile, text=theme.icon("terminal") or ">_", font=theme.icon_font("large") or theme.font("body_strong"),
                 background=c.surface_alt, foreground=c.text_secondary).place(relx=0.5, rely=0.5, anchor="center")
        names = tk.Frame(header, background=c.surface)
        names.pack(side="left", fill="x", expand=True, padx=(theme.px(SPACE_L), 0))
        section_label(names, theme, host_name(host)).pack(fill="x")
        # What the tool is, in one line, only while it is not connected; the whole paragraph is in the details.
        self.desc_line = ClampLabel(names, theme, HOST_DESCRIPTIONS[host], max_lines=1, font=theme.font("caption"),
                                    foreground=c.text_muted)
        self.pill = Pill(header, theme, t("connections.checking"), "info")
        self.pill.pack(side="right", anchor="n")
        # Design R2 D22-3 (owner 2026-11-21): the summary is the tool, one status line and one button (Connect or
        # Disconnect); every setting is under "Advanced ▸". The summary never says hook, skill, or MCP.
        self.status_line = WrapLabel(body, font=theme.font("body"), foreground=c.text_secondary)
        self.status_line.pack(fill="x", pady=(theme.px(SPACE_S), 0))
        # v0.5 V1 (owner 2026-11-24): what BIO CE refused for this connection in the last 7 days, by reason; shown
        # only when there is something. A brake goes into "Needs attention" with its release button below.
        self.refusal_line = WrapLabel(body, font=theme.font("caption"), foreground=c.text_muted)
        self.brake_kinds: list[str] = []
        self.setup_result = None  # the last Connect's result, when it failed (shown in the status line)
        self.server_records: list[ServerRecord] = []
        self.details = Disclosure(body, theme, t("connections.details"), hint=t("connections.details.hint_new"))
        details = self.details.body

        self.access = tk.Frame(details, background=c.surface)
        modes = tk.Frame(self.access, background=c.surface)
        modes.pack(fill="x")
        tk.Label(modes, text=t("connections.row.access"), font=theme.font("body_strong"), background=c.surface,
                 foreground=c.text, width=12, anchor="w").pack(side="left")
        self.mode_buttons: dict[str, Button] = {}
        tips = {
            MODE_READ_ONLY: t("connections.mode.read_only_tip"),
            MODE_AUTO_MEMORY: t("connections.mode.auto_memory_tip"),
            MODE_PAUSED: t("connections.mode.paused_tip"),
        }
        for mode in (MODE_READ_ONLY, MODE_AUTO_MEMORY, MODE_PAUSED):
            button = Button(modes, theme, MODE_TEXTS[mode], tooltip=tips[mode],
                            command=lambda m=mode: page.set_mode(host, m))
            button.pack(side="left")  # one joined control, not three separate buttons (POLISH §2.2)
            self.mode_buttons[mode] = button
        # Spaces, Personal, and the saving mode in one line; the rows that change them are in the details.
        self.settings_line = WrapLabel(self.access, font=theme.font("body"), foreground=c.text_secondary)
        self.settings_line.pack(fill="x", pady=(theme.px(SPACE_S), 0))

        # Something to act on (R2): one line, decided only from the status values below; selecting it opens the
        # details where the fix is.
        self.attention = tk.Frame(body, background=c.surface, cursor="hand2")
        attention_icon = tk.Label(self.attention, text=theme.icon("warning") or "!", font=theme.icon_font("small"),
                                  background=c.surface, foreground=c.warning, cursor="hand2")
        attention_icon.pack(side="left", anchor="n", pady=(theme.px(SPACE_XXS), 0))
        self.attention_label = WrapLabel(self.attention, font=theme.font("body_strong"), foreground=c.text,
                                         cursor="hand2")
        self.attention_label.pack(side="left", fill="x", expand=True, padx=(theme.px(SPACE_S), 0))
        for part in (self.attention, attention_icon, self.attention_label):
            part.bind("<ButtonRelease-1>", lambda _e: self.open_details(), add="+")

        self.progress = ttk.Progressbar(body, mode="indeterminate", style="BIO.Horizontal.TProgressbar")
        self.summary_actions = tk.Frame(body, background=c.surface)
        self.connect_button = Button(self.summary_actions, theme, t("connections.action.connect"), icon="connections",
                                     variant="primary", command=lambda: page.connect_host(host))
        self.connect_button.pack(side="left")
        self.disconnect_button = Button(self.summary_actions, theme, t("connections.action.disconnect"),
                                        command=lambda: page.disconnect_host(host))
        self.release_button = Button(self.summary_actions, theme, t("connections.action.release_brake"),
                                     command=lambda: page.release_brakes(host))

        self.details.pack(fill="x", pady=(theme.px(SPACE_M), 0))

        # Advanced -----------------------------------------------------------
        self.description = WrapLabel(details, HOST_DESCRIPTIONS[host], font=theme.font("caption"),
                                     foreground=c.text_muted)
        self.description.pack(fill="x", pady=(theme.px(SPACE_XS), 0))
        # What needs a look but not the summary's words (an outdated or edited skill, Codex's option, limited Auto
        # memory): said here.
        self.advanced_note = WrapLabel(details, "", font=theme.font("body_strong"), foreground=c.warning)
        self.message = WrapLabel(details, font=theme.font("body"), foreground=c.text_secondary)
        self.message.pack(fill="x", pady=(theme.px(SPACE_S), 0))

        # Being connected and the host's model being able to use Auto memory are shown separately.
        support = auto_memory_support(host)
        self.support = support
        capability = tk.Frame(details, background=c.surface)
        capability.pack(fill="x", pady=(theme.px(SPACE_M), 0))
        self.capability = capability
        tk.Label(capability, text=t("connections.auto_support"), font=theme.font("caption_strong"),
                 background=c.surface, foreground=c.text_muted, anchor="w").pack(side="left")
        self.support_pill = Pill(capability, theme, say(support.summary),
                                 {"available": "success", "limited": "warning"}.get(support.level, "neutral"))
        self.support_pill.pack(side="left", padx=(theme.px(SPACE_S), 0))
        self.support_detail = WrapLabel(details, say(support.detail), font=theme.font("caption"),
                                        foreground=c.text_muted)
        self.support_detail.pack(fill="x", pady=(theme.px(SPACE_XS), 0))

        self.rows = tk.Frame(details, background=c.surface)
        spaces = tk.Frame(self.rows, background=c.surface)
        spaces.pack(fill="x", pady=(theme.px(SPACE_S), 0))
        tk.Label(spaces, text=t("connections.row.spaces"), font=theme.font("body_strong"), background=c.surface,
                 foreground=c.text, width=12, anchor="w").pack(side="left")
        self.spaces_label = tk.Label(spaces, text="", font=theme.font("body"), background=c.surface,
                                     foreground=c.text_secondary, anchor="w")
        self.spaces_label.pack(side="left")
        self.spaces_button = Button(spaces, theme, t("connections.spaces.use_general_only"), variant="link",
                                    command=lambda: page.toggle_projects(host))
        self.spaces_button.pack(side="left", padx=(theme.px(SPACE_S), 0))
        self.personal_row = tk.Frame(self.rows, background=c.surface)
        tk.Label(self.personal_row, text=t("space.personal"), font=theme.font("body_strong"), background=c.surface,
                 foreground=c.text, width=12, anchor="w").pack(side="left")
        self.personal_label = tk.Label(self.personal_row, text="", font=theme.font("body"), background=c.surface,
                                       foreground=c.text_secondary, anchor="w")
        self.personal_label.pack(side="left")
        self.personal_button = Button(self.personal_row, theme, t("connections.personal.allow"), variant="link",
                                      command=lambda: page.change_personal(host))
        self.personal_button.pack(side="left", padx=(theme.px(SPACE_S), 0))
        saving = tk.Frame(self.rows, background=c.surface)
        saving.pack(fill="x", pady=(theme.px(SPACE_S), 0))
        self.saving_row = saving
        tk.Label(saving, text=t("connections.row.saving"), font=theme.font("body_strong"), background=c.surface,
                 foreground=c.text, width=12, anchor="w").pack(side="left")
        self.saving_label = tk.Label(saving, text="", font=theme.font("body"), background=c.surface,
                                     foreground=c.text_secondary, anchor="w")
        self.saving_label.pack(side="left")
        self.saving_button = Button(saving, theme, t("connections.saving.to_collect"), variant="link",
                                    command=lambda: page.toggle_save_mode(host))
        self.saving_button.pack(side="left", padx=(theme.px(SPACE_S), 0))
        hooks = tk.Frame(self.rows, background=c.surface)
        if host != DESKTOP:
            hooks.pack(fill="x", pady=(theme.px(SPACE_S), 0))
        tk.Label(hooks, text=t("connections.row.hooks"), font=theme.font("body_strong"), background=c.surface,
                 foreground=c.text, width=12, anchor="w").pack(side="left")
        self.hooks_label = tk.Label(hooks, text="", font=theme.font("body"), background=c.surface,
                                    foreground=c.text_secondary, anchor="w")
        self.hooks_label.pack(side="left")
        self.hooks_button = Button(hooks, theme, t("connections.action.install"), variant="link",
                                   command=lambda: page.toggle_hooks(host))
        self.hooks_button.pack(side="left", padx=(theme.px(SPACE_S), 0))
        # v0.4.5 design R2 §9.2: finding memory candidates in this tool's conversations (off by default).
        self.capture_label: tk.Label | None = None
        self.capture_buttons: dict[str, Button] = {}
        if host in CAPTURE_HOSTS:
            capture = tk.Frame(self.rows, background=c.surface)
            capture.pack(fill="x", pady=(theme.px(SPACE_S), 0))
            tk.Label(capture, text=t("capture.row"), font=theme.font("body_strong"), background=c.surface,
                     foreground=c.text, width=12, anchor="w").pack(side="left")
            self.capture_label = tk.Label(capture, text="", font=theme.font("body"), background=c.surface,
                                          foreground=c.text_secondary, anchor="w")
            self.capture_label.pack(side="left")
            for key, command in (("on", lambda: page.toggle_capture(host)), ("now", lambda: page.capture_now(host)),
                                 ("pause", page.pause_capture), ("clear", lambda: page.clear_capture(host))):
                button = Button(capture, theme, t(f"capture.action.{key}"), variant="link", command=command)
                button.pack(side="left", padx=(theme.px(SPACE_S), 0))
                self.capture_buttons[key] = button
        self.code_mode_label: tk.Label | None = None
        self.code_mode_button: Button | None = None
        if host == "codex":
            code_mode = tk.Frame(self.rows, background=c.surface)
            code_mode.pack(fill="x", pady=(theme.px(SPACE_S), 0))
            tk.Label(code_mode, text=t("connections.row.code_mode"), font=theme.font("body_strong"),
                     background=c.surface, foreground=c.text, width=12, anchor="w").pack(side="left")
            self.code_mode_label = tk.Label(code_mode, text="", font=theme.font("body"), background=c.surface,
                                            foreground=c.text_secondary, anchor="w")
            self.code_mode_label.pack(side="left")
            self.code_mode_button = Button(code_mode, theme, t("connections.action.apply"), variant="link",
                                           command=lambda: page.apply_code_mode(host))
        skill = tk.Frame(self.rows, background=c.surface)
        skill.pack(fill="x", pady=(theme.px(SPACE_S), 0))
        tk.Label(skill, text=t("connections.row.skill"), font=theme.font("body_strong"), background=c.surface,
                 foreground=c.text, width=12, anchor="w").pack(side="left")
        self.skill_label = tk.Label(skill, text="", font=theme.font("body"), background=c.surface,
                                    foreground=c.text_secondary, anchor="w")
        self.skill_label.pack(side="left")
        self.skill_button = Button(skill, theme, t("connections.action.install"), variant="link",
                                   command=lambda: page.toggle_skill(host))
        if host == DESKTOP:
            self.skill_button.set_text(t("connections.skill.save_zip"))
            self.skill_button.set_command(lambda: page.save_skill_zip(host))
        self.skill_button.pack(side="left", padx=(theme.px(SPACE_S), 0))
        Button(skill, theme, t("connections.skill.preview"), variant="link",
               command=lambda: page.preview_skill(host)).pack(
            side="left", padx=(theme.px(SPACE_XS), 0))
        # LLM-only stage 2 (owner approval 2026-11-24, item F): undo what this tool wrote in a period.
        undo_row = tk.Frame(self.rows, background=c.surface)
        undo_row.pack(fill="x", pady=(theme.px(SPACE_S), 0))
        tk.Label(undo_row, text=t("connections.row.undo"), font=theme.font("body_strong"), background=c.surface,
                 foreground=c.text, width=12, anchor="w").pack(side="left")
        self.bulk_button = Button(undo_row, theme, t("connections.bulk.open"), variant="link",
                                  command=lambda: page.bulk_revert(host))
        self.bulk_button.pack(side="left")
        # v0.4.4 §9.2: the BIO CE MCP servers this connection's host keeps running (one per conversation or session).
        self.servers_row = tk.Frame(self.rows, background=c.surface)
        tk.Label(self.servers_row, text=t("connections.servers.label"), font=theme.font("body_strong"),
                 background=c.surface, foreground=c.text, width=12, anchor="w").pack(side="left")
        self.servers_label = tk.Label(self.servers_row, text="", font=theme.font("body"), background=c.surface,
                                      foreground=c.text_secondary, anchor="w")
        self.servers_label.pack(side="left")

        actions = tk.Frame(details, background=c.surface)
        actions.pack(fill="x", pady=(theme.px(SPACE_L), 0))
        self.actions = actions
        self.diagnose_button = Button(actions, theme, t("connections.action.diagnose"), icon="diagnostics",
                                      command=lambda: page.diagnose_host(host),
                                      tooltip=t("connections.action.diagnose_tip"))
        self.diagnose_button.pack(side="left")
        self.results = tk.Frame(details, background=c.surface)

    def show_capture(self, state: dict) -> None:
        """The capture row: off, paused, or on with when it last read and how many candidates wait."""
        if self.capture_label is None:
            return
        on, paused = state.get("on"), state.get("paused")
        if not on:
            text = t("capture.state.off")
        elif paused:
            text = t("capture.state.paused_forever") if paused == "forever" else t("capture.state.paused", until=paused)
        elif state.get("read"):
            text = t("capture.state.on_read", when=state["read"], count=state.get("waiting", 0))
        else:
            text = t("capture.state.on", count=state.get("waiting", 0))
        self.capture_label.configure(text=text)
        self.capture_buttons["on"].set_text(t("capture.action.off") if on else t("capture.action.on"))
        self.capture_buttons["pause"].set_text(t("capture.action.resume") if paused else t("capture.action.pause"))
        for key in ("now", "pause", "clear"):
            self.capture_buttons[key].set_enabled(bool(on))

    @property
    def primary(self) -> Button:
        """The card's one button for its state (D22-3): Disconnect for a connected tool, otherwise Connect or
        Reconnect."""
        status = self.status
        if status is not None and status.connected and not status.legacy:
            return self.disconnect_button
        return self.connect_button

    def open_details(self) -> None:
        self.details.set_open(True)

    def attention_reasons(self) -> list[str]:
        """What the user should act on in the summary, from the status values the card already shows (POLISH
        §3.1): a settings conflict, a legacy connection, failed diagnostics. Nothing new is worked out here."""
        status = self.status
        reasons: list[str] = []
        if status is None:
            return reasons
        if status.configuration_conflict:
            reasons.append(t("connections.attention.conflict"))
        if status.connected and status.legacy:
            reasons.append(t("connections.attention.legacy"))
        failed = sum(1 for check in self.checks if check.outcome == "fail")
        if failed:
            reasons.append(t("connections.attention.diagnostics", count=failed))
        if self.brake_kinds:
            reasons.append(t("connections.attention.brake", kinds=", ".join(
                t(f"connections.brake.{kind}") for kind in self.brake_kinds)))
        return reasons

    def show_refusals(self) -> None:
        """The refusal line and the brake state (v0.5 V1), read from the control file; never fails the card."""
        status, control = self.status, self.page.control
        counts: dict[str, int] = {}
        self.brake_kinds = []
        if control is not None and status is not None and status.connected and status.connection_id:
            try:
                counts = control.refusals(status.connection_id)
                self.brake_kinds = sorted(control.brakes(status.connection_id))
            except Exception:  # noqa: BLE001 - numbers only; shown again on the next refresh
                counts, self.brake_kinds = {}, []
        total = sum(counts.values())
        if total:
            order = ("brake", "marked_wrong", "policy", "rate_limited", "other")
            parts = [f"{t('connections.refusal.' + code)} {counts[code]}" for code in order if counts.get(code)]
            parts += [f"{t('connections.refusal.other')} {n}" for code, n in counts.items() if code not in order]
            self.refusal_line.configure(text=t("connections.refusals", count=total, reasons=" · ".join(parts)))
            self.refusal_line.pack(fill="x", pady=(self.page.theme.px(SPACE_XS), 0), after=self.status_line)
        else:
            self.refusal_line.configure(text="")
            self.refusal_line.pack_forget()
        if self.brake_kinds:
            self.release_button.pack(side="left", padx=(self.page.theme.px(SPACE_S), 0))
        else:
            self.release_button.pack_forget()

    def advanced_reasons(self) -> list[str]:
        """What needs a look under "Advanced" (D22-3: these name parts the summary doesn't): limited Auto memory,
        Codex's code-mode option off, an outdated or edited skill."""
        status = self.status
        reasons: list[str] = []
        if status is None or not status.connected or status.legacy or not status.connection_id:
            return reasons
        if self.support.level != "available":
            reasons.append(t("connections.attention.limited") if self.support.level == "limited"
                           else t("connections.attention.unverified"))
        if self.host == "codex" and status.code_mode == codex_options.MISSING:
            reasons.append(t("connections.attention.code_mode"))
        if self.host != DESKTOP and status.skill == memory_skill.OUTDATED:
            reasons.append(t("connections.attention.skill_outdated"))
        if self.host != DESKTOP and status.skill == memory_skill.MODIFIED:
            reasons.append(t("connections.attention.skill_modified"))
        return reasons

    def _show_attention(self) -> None:
        reasons = self.attention_reasons()
        if reasons:
            self.attention_label.configure(text=t("connections.attention", reasons=" · ".join(reasons)))
        else:
            self.attention_label.configure(text="")
        more = self.advanced_reasons()
        self.advanced_note.configure(text=t("connections.attention", reasons=" · ".join(more)) if more else "")
        if more:
            self.advanced_note.pack(fill="x", pady=(self.page.theme.px(SPACE_S), 0), after=self.description)
        else:
            self.advanced_note.pack_forget()
        self._layout()

    def show_status_line(self) -> str:
        """The summary's one line (D22-3), said exactly for this tool; returns it."""
        text = self.page.status_text(self.host, self.status, self.server_records, self.setup_result)
        self.status_line.configure(text=text)
        return text

    def _layout(self) -> None:
        """Pack the summary's parts that come and go, in order, above the details row."""
        theme, status = self.page.theme, self.status
        managed = status is not None and status.connected and not status.legacy and bool(status.connection_id)
        connected = status is not None and status.connected
        if managed:
            self.access.pack(fill="x", pady=(theme.px(SPACE_S), 0), before=self.description)
        else:
            self.access.pack_forget()
        parts = (
            (self.attention, bool(self.attention_label.cget("text")), SPACE_M),
            (self.progress, self.busy, SPACE_M),
            (self.summary_actions, status is not None and (status.installed or connected), SPACE_M),
        )
        for part, wanted, space in parts:
            if wanted:
                part.pack(fill="x", pady=(theme.px(space), 0), before=self.details)
            else:
                part.pack_forget()
        if connected:
            self.desc_line.pack_forget()
        else:
            self.desc_line.pack(fill="x")

    def apply(self, status: HostStatus | None) -> None:
        self.status = status
        self.support = auto_memory_support(self.host, status.code_mode if status is not None else None)
        self.support_detail.configure(text=say(self.support.detail))
        text, kind = host_pill(status)
        self.pill.set(text, kind)
        self.message.configure(text=host_message(self.host, status))
        managed = status is not None and status.connected and not status.legacy and status.connection_id
        if managed:
            self.rows.pack(fill="x", pady=(self.page.theme.px(SPACE_XS), 0), after=self.support_detail)
            self.details.set_hint(t("connections.details.hint_connected"))
            for mode, button in self.mode_buttons.items():
                button.set_variant("primary" if status.mode == mode else "secondary")
            settings = self.page.connection_settings(self.host) or {}
            all_projects = bool(settings.get("all_projects", True))
            line = [t("connections.spaces.all") if all_projects else t("connections.spaces.general_only")]
            self.spaces_label.configure(text=t("connections.spaces.all") if all_projects
                                        else t("connections.spaces.general_only"))
            self.spaces_button.set_text(t("connections.spaces.use_general_only") if all_projects
                                        else t("connections.spaces.use_all"))
            personal = self.page.personal_access(self.host)
            if personal is None:
                self.personal_row.pack_forget()
            else:
                self.personal_row.pack(fill="x", pady=(self.page.theme.px(SPACE_S), 0), before=self.saving_row)
                read, write = personal
                access = t("connections.personal.read_write") if write \
                    else t("connections.personal.read") if read else t("connections.off")
                self.personal_label.configure(text=access)
                self.personal_button.set_text(t("connections.personal.change") if read
                                              else t("connections.personal.allow"))
                line.append(t("connections.line.personal", access=access))
            collect = settings.get("save_mode") == "collect"
            line.append(t("connections.summary.collect") if collect else t("connections.summary.curated"))
            self.settings_line.configure(text=" · ".join(line))
            self.saving_label.configure(text=t("connections.saving.collect") if collect
                                        else t("connections.saving.curated"))
            self.saving_button.set_text(t("connections.saving.to_curated") if collect
                                        else t("connections.saving.to_collect"))
            self.hooks_label.configure(text=t("connections.hooks.on") if status.hooks_installed
                                       else t("connections.off"))
            self.hooks_button.set_text(t("connections.action.remove") if status.hooks_installed
                                       else t("connections.action.install"))
            if self.code_mode_label is not None and self.code_mode_button is not None:
                self.code_mode_label.configure(text=CODE_MODE_LABELS.get(status.code_mode or "",
                                                                         t("connections.unknown")))
                if status.code_mode == codex_options.MISSING:
                    self.code_mode_button.pack(side="left", padx=(self.page.theme.px(SPACE_S), 0))
                else:
                    self.code_mode_button.pack_forget()
            skill = status.skill or memory_skill.ABSENT
            if self.host == DESKTOP:
                self.skill_label.configure(text=t("connections.skill.desktop"))
            else:
                self.skill_label.configure(text=SKILL_LABELS.get(skill, t("connections.unknown")))
                self.skill_button.set_text(SKILL_ACTIONS.get(skill, t("connections.action.install")))
        else:
            self.rows.pack_forget()
            self.details.set_hint(t("connections.details.hint_new"))
        connected = status is not None and status.connected
        if connected and status.legacy:
            self.connect_button.set_text(t("connections.action.reconnect"))
            self.connect_button.set_enabled(True)
        else:
            self.connect_button.set_text(t("connections.action.connect"))
            self.connect_button.set_enabled(status is not None and status.installed
                                            and not status.configuration_conflict)
        # One button (D22-3): Disconnect for a connected tool, Connect or Reconnect otherwise.
        if connected and not status.legacy:
            self.connect_button.pack_forget()
            self.disconnect_button.pack(side="left")
            self.disconnect_button.set_enabled(True)
        else:
            self.disconnect_button.pack_forget()
            self.connect_button.pack(side="left")
        self.diagnose_button.set_enabled(True)
        self.show_status_line()
        self.show_refusals()
        self._show_attention()

    def show_servers(self, records: list[ServerRecord]) -> None:
        """How many BIO CE servers run for this card's connection, and when the latest request came (the status
        line says it too: "Connected · last used n min ago", D22-3)."""
        self.server_records = list(records)
        self.show_status_line()
        status = self.status
        if status is None or not status.connected or status.legacy or not status.connection_id:
            self.servers_row.pack_forget()
            return
        if records:
            servers = t("connections.servers.count", count=len(records))
            latest = max(record.last_request_at for record in records)
            text = t("connections.servers.last_request", servers=servers, when=when(latest)) if when(latest) \
                else servers
        else:
            text = t("connections.servers.none")
        self.servers_label.configure(text=text)
        self.servers_row.pack(fill="x", pady=(self.page.theme.px(SPACE_S), 0))

    def set_busy(self, label: str | None) -> None:
        self.busy = label is not None
        if label is not None:
            self.pill.set(label, "info")
            for button in (self.connect_button, self.disconnect_button, self.diagnose_button):
                button.set_enabled(False)
            self._layout()
            self.progress.start(12)
        else:
            self.progress.stop()
            self._layout()

    def show_checks(self, checks: tuple[DiagnosticCheck, ...]) -> None:
        theme, c = self.page.theme, self.page.colors
        self.checks = checks
        for child in self.results.winfo_children():
            child.destroy()
        self._show_attention()
        if not checks:
            self.results.pack_forget()
            return
        self.results.pack(fill="x", pady=(theme.px(SPACE_L), 0))
        tk.Frame(self.results, height=1, background=c.border).pack(fill="x", pady=(0, theme.px(SPACE_M)))
        tk.Label(self.results, text=t("connections.diagnostics"), font=theme.font("caption_strong"),
                 background=c.surface,
                 foreground=c.text_muted, anchor="w").pack(fill="x", pady=(0, theme.px(SPACE_XS)))
        for check in checks:
            icon, color_name = _OUTCOME_STYLE.get(check.outcome, ("info", "info"))
            row = tk.Frame(self.results, background=c.surface)
            row.pack(fill="x", pady=theme.px(SPACE_XS))
            tk.Label(row, text=theme.icon(icon) or check.outcome.upper(), font=theme.icon_font("small"),
                     background=c.surface, foreground=getattr(c, color_name), width=2).pack(
                side="left", anchor="n", pady=(theme.px(SPACE_XXS), 0))
            column = tk.Frame(row, background=c.surface)
            column.pack(side="left", fill="x", expand=True, padx=(theme.px(SPACE_S), 0))
            tk.Label(column, text=check.name, font=theme.font("body_strong"), background=c.surface,
                     foreground=c.text, anchor="w").pack(fill="x")
            WrapLabel(column, check.detail, font=theme.font("caption"), foreground=c.text_secondary).pack(fill="x")


class ConnectionsPage(Page):
    key = "connections"
    nav_key = "connections"
    @property
    def title(self) -> str:  # type: ignore[override]
        return t("connections.title")

    @property
    def subtitle(self) -> str:  # type: ignore[override]
        return t("connections.subtitle")

    def __init__(self, app, master) -> None:
        super().__init__(app, master)
        theme, c = self.theme, self.colors
        Button(self.actions, theme, t("connections.refresh"), icon="refresh", command=self.refresh,
               tooltip=t("connections.refresh_tip")).pack(side="right")
        Button(self.actions, theme, t("connections.pause_all"), variant="danger_subtle", command=self.pause_all,
               tooltip=t("connections.pause_all_tip")).pack(
            side="right", padx=(0, theme.px(SPACE_S)))

        self.scroll = ScrollFrame(self, theme, max_width=960)
        self.scroll.pack(fill="both", expand=True)
        body = self.scroll.body

        callout = Card(body, theme, padding=SPACE_L, background=c.info_bg)
        callout.configure(highlightbackground=c.selection, highlightcolor=c.selection)
        callout.pack(fill="x")
        tk.Label(callout.body, text=theme.icon("lock"), font=theme.icon_font("normal"), background=c.info_bg,
                 foreground=c.info).pack(side="left", anchor="n", padx=(0, theme.px(SPACE_M)), pady=theme.px(SPACE_XXS))
        column = tk.Frame(callout.body, background=c.info_bg)
        column.pack(side="left", fill="x", expand=True)
        # One line and "More ▸" (POLISH §3.1); the paragraphs are inside. It starts open only when no AI tool is
        # connected (see refresh); whether it is open is never remembered (R5).
        self.callout_more = Disclosure(column, theme, t("connections.callout.more"))
        self.callout_more.pack(fill="x")
        self.callout_title = tk.Label(self.callout_more.head, text=t("connections.callout.title"),
                                      font=theme.font("body_strong"), background=c.info_bg, foreground=c.text,
                                      anchor="w", cursor="hand2")
        self.callout_title.pack(side="left", padx=(0, theme.px(SPACE_S)), before=self.callout_more.toggle)
        self.callout_title.bind("<ButtonRelease-1>", lambda _e: self.callout_more.flip(), add="+")
        self.callout_body = WrapLabel(self.callout_more.body, t("connections.callout.body"), font=theme.font("body"),
                                      foreground=c.text_secondary, background=c.info_bg)
        self.callout_body.pack(fill="x", pady=(theme.px(SPACE_XXS), 0))
        WrapLabel(self.callout_more.body, app_closed_note(), font=theme.font("body_strong"), foreground=c.text,
                  background=c.info_bg).pack(fill="x", pady=(theme.px(SPACE_S), 0))
        self._callout_decided = False

        # R2 D22-4 (owner 2026-11-21): a tool connected before keeps its settings; while one is not automatic, one
        # button sets up the rest for all of them.
        self.switch_card = Card(body, theme, padding=SPACE_L, background=c.info_bg)
        switch_row = tk.Frame(self.switch_card.body, background=c.info_bg)
        switch_row.pack(fill="x")
        self.switch_text = WrapLabel(switch_row, "", font=theme.font("body"), foreground=c.text, background=c.info_bg)
        self.switch_text.pack(side="left", fill="x", expand=True)
        self.switch_button = Button(switch_row, theme, t("connections.switch.button"), variant="primary",
                                    command=self.switch_to_automatic)
        self.switch_button.pack(side="right", anchor="n", padx=(theme.px(SPACE_M), 0))
        self.switch_hosts: tuple[str, ...] = ()

        self.cards: dict[str, HostCard] = {}
        for host in HOSTS:
            card = HostCard(self, body, host)
            card.pack(fill="x", pady=(theme.px(SPACE_L), 0))  # page cards 16 apart (POLISH §2.4)
            self.cards[host] = card

        # v0.4.4: what hosts ask to change is reviewed on the memory screen (Memories → Reviews), not here.
        self.activity_card = Card(body, theme, padding=SPACE_L)
        self.activity_card.pack(fill="x", pady=(theme.px(SPACE_L), 0))
        activity_head = tk.Frame(self.activity_card.body, background=c.surface)
        activity_head.pack(fill="x")
        self.reviews_link = Button(activity_head, theme, t("connections.open_reviews"), variant="link",
                                   command=lambda: app.open_state(REVIEWS))
        self.reviews_link.pack(side="right")
        section_label(activity_head, theme, t("connections.activity.title")).pack(side="left")
        caption_label(self.activity_card.body, theme, t("connections.activity.note"), muted=True).pack(
            fill="x", pady=(theme.px(SPACE_XS), theme.px(SPACE_S)))
        self.activity_list = tk.Frame(self.activity_card.body, background=c.surface)
        self.activity_list.pack(fill="x")
        # The latest few lines; the rest on request, for as long as the screen is shown (POLISH §3.1).
        self.activity_all = False
        self.activity_more = Button(self.activity_card.body, theme, t("connections.activity.all", count=0),
                                    variant="link", command=self.toggle_activity)

        # Servers and settings backups: one "Advanced ▸" line at the bottom (POLISH §3.1, §5).
        self.advanced = Disclosure(body, theme, t("connections.advanced"),
                                   hint=t("connections.advanced.hint", servers=t("connections.servers.none")))
        self.advanced.pack(fill="x", pady=(theme.px(SPACE_L), theme.px(SPACE_S)))
        advanced = self.advanced.body

        # v0.4.4 §9.2: the running BIO CE MCP servers of all connections, and ending the long-idle ones on request.
        servers = Card(advanced, theme, padding=SPACE_L)
        servers.pack(fill="x", pady=(theme.px(SPACE_S), 0))
        servers_row = tk.Frame(servers.body, background=c.surface)
        servers_row.pack(fill="x")
        servers_column = tk.Frame(servers_row, background=c.surface)
        servers_column.pack(side="left", fill="x", expand=True)
        section_label(servers_column, theme, t("connections.servers.title")).pack(fill="x")
        WrapLabel(servers_column, t("connections.servers.note"), font=theme.font("body"),
                  foreground=c.text_secondary).pack(fill="x", pady=(theme.px(SPACE_XS), 0))
        self.servers_total = tk.Label(servers_column, text="", font=theme.font("body_strong"), background=c.surface,
                                      foreground=c.text, anchor="w")
        self.servers_total.pack(fill="x", pady=(theme.px(SPACE_S), 0))
        self.end_idle_button = Button(servers_row, theme, t("connections.servers.end_idle"),
                                      command=self.end_idle_servers)
        self.end_idle_button.pack(side="right", anchor="n", padx=(theme.px(SPACE_L), 0))

        backups = Card(advanced, theme, padding=SPACE_L)
        backups.pack(fill="x", pady=(theme.px(SPACE_L), 0))
        row = tk.Frame(backups.body, background=c.surface)
        row.pack(fill="x")
        column = tk.Frame(row, background=c.surface)
        column.pack(side="left", fill="x", expand=True)
        section_label(column, theme, t("connections.backups.title")).pack(fill="x")
        WrapLabel(column, t("connections.backups.note"), font=theme.font("body"),
                  foreground=c.text_secondary).pack(fill="x", pady=(theme.px(SPACE_XS), 0))
        self.backups_button = Button(row, theme, t("connections.backups.open"), icon="folder",
                                     command=app.open_connection_backups)
        self.backups_button.pack(side="right", anchor="n", padx=(theme.px(SPACE_L), 0))

    def refresh(self) -> None:
        super().refresh()
        statuses = self.app.host_statuses(refresh=True)
        for host, card in self.cards.items():
            if not card.busy:
                card.apply(statuses.get(host))
        if not self._callout_decided and statuses:
            # Opened once, when the screen first knows the tools: with nothing connected the explanation is what
            # the user needs first. After that only the user opens or closes it.
            self._callout_decided = True
            if not any(status is not None and status.connected for status in statuses.values()):
                self.callout_more.set_open(True)
        self.show_switch(statuses)
        self.refresh_activity()
        self.refresh_servers()
        self.refresh_capture()

    def automatic(self, host: str, status: HostStatus | None) -> bool:
        manager = self.app.connection_manager
        try:
            return bool(manager.is_automatic(host, status)) if hasattr(manager, "is_automatic") else True
        except Exception:  # noqa: BLE001 - a status read must never break the page
            return True

    def show_switch(self, statuses) -> tuple[str, ...]:
        """R2 D22-4: the connected tools (made before) that are not automatic, and one button for them all. Their
        settings are never changed until the user presses it. Returns the hosts it names."""
        hosts = tuple(host for host in HOSTS
                      if (status := statuses.get(host)) is not None and status.connected and not status.legacy
                      and status.connection_id and not self.automatic(host, status))
        self.switch_hosts = hosts
        if not hosts:
            self.switch_card.pack_forget()
            return ()
        self.switch_text.configure(text=t("connections.switch.text",
                                          names=", ".join(host_name(host) for host in hosts)))
        self.switch_card.pack(fill="x", pady=(self.theme.px(SPACE_L), 0), before=self.cards[HOSTS[0]])
        return hosts

    def status_text(self, host: str, status: HostStatus | None, records, failure=None) -> str:
        """The card's one status line (D22-3), exact for each tool."""
        from bio_ce.host_setup import RECALL, SUPPORTED

        name = host_name(host)
        if failure is not None and not failure.ok:
            return t("connections.line.failed", step=t(f"connections.step.{failure.failed_step}"),
                     reason=say(failure.reason) or failure.reason)
        if status is None:
            return t("connections.line.unchecked")
        if status.configuration_conflict:
            return t("connections.line.conflict")
        if not status.installed:
            return t("connections.line.not_installed", name=name)
        if not status.connected:
            return t("connections.line.not_connected")
        if status.legacy:
            return t("connections.line.legacy")
        parts = []
        if records:
            latest = max(record.last_request_at for record in records)
            parts.append(t("connections.line.used", when=when(latest)) if when(latest) else t("connections.line.on"))
        else:
            parts.append(t("connections.line.restart", name=name))
        if status.mode == MODE_PAUSED:
            parts.append(t("connections.line.paused"))
        elif not self.automatic(host, status):
            parts.append(t("connections.line.not_automatic"))
        if RECALL not in SUPPORTED.get(host, ()):
            parts.append(t("connections.line.no_recall"))
        missed = self.missed_recalls(status)
        if missed:  # D-111 (owner 2026-11-22): recalls a hook gave up because another program held a file
            parts.append(t("connections.line.missed", count=missed))
        return " · ".join(parts)

    def missed_recalls(self, status: HostStatus | None) -> int:
        """This connection's recalls given up on a lock in the last 7 days (0 when unknown)."""
        if status is None or not status.connection_id:
            return 0
        from bio_ce import recalls

        paths = getattr(self.app, "paths", None)
        if paths is None:
            return 0
        control = getattr(self.app.connection_manager, "control", None)
        return recalls.missed_recalls(Path(paths.user_database).parent, control, status.connection_id)

    # Capture: finding memory candidates in conversations (design R2 §9.2-§9.3) ---------------------------------

    def capture_roots(self) -> dict[str, Path]:
        """Each capture host's conversation folder (CLAUDE_CONFIG_DIR or ~/.claude; CODEX_HOME or ~/.codex)."""
        env = getattr(self.app.connection_manager, "env", None) or os.environ
        home = Path(env.get("USERPROFILE") or Path.home())
        return {"claude-code": Path(env.get("CLAUDE_CONFIG_DIR") or home / ".claude"),
                "codex": Path(env.get("CODEX_HOME") or home / ".codex")}

    def capture_state(self, host: str) -> dict:
        control = self.control
        if control is None:
            return {}
        name = CAPTURE_HOSTS[host]
        try:
            on = control.capture_setting(f"capture.enabled.{name}") == "1"
            until = control.capture_setting("capture.paused_until")
            waiting = len([c for c in control.capture_candidates(status="pending", limit=500) if c.host == name])
            rows = control.capture_files_of(name)
        except Exception:  # noqa: BLE001 - an older control file: shown as off
            return {}
        paused = None
        if until:
            from datetime import datetime, timezone
            moment = datetime.fromisoformat(until)
            if moment > datetime.now(timezone.utc):
                paused = "forever" if moment.year >= 9000 else format_timestamp(until)
        read = max((row.get("updated_at") or "" for row in rows), default="")
        return {"on": on, "paused": paused, "waiting": waiting, "read": relative_time(read) if read else ""}

    def refresh_capture(self) -> None:
        for host in CAPTURE_HOSTS:
            card = self.cards.get(host)
            if card is not None:
                card.show_capture(self.capture_state(host))

    def toggle_capture(self, host: str) -> bool:
        """Turn on (after the consent dialog) or off. Turning on is the user's own choice each time (R2 §9.2)."""
        from bio_ce.capture import collector

        control = self.control
        if control is None or not self.app.require_action("review"):
            return False
        name = CAPTURE_HOSTS[host]
        root = self.capture_roots()[name]
        if self.capture_state(host).get("on"):
            collector.turn_off(control, name)
        else:
            days = self.ask_capture_consent(host, root)
            if days is None:
                return False
            collector.turn_on(control, name, root, backfill_days=days)
            self.capture_now(host)
        self.refresh_capture()
        return True

    def ask_capture_consent(self, host: str, root: Path) -> int | None:
        from bio_ce.ui.dialogs import CaptureConsentDialog

        return CaptureConsentDialog(self.app.root, self.app.theme, name=host_name(host),
                                    folder=str(root / ("projects" if host == "claude" else "sessions"))).ask()

    def capture_now(self, host: str | None = None) -> None:
        """Read now (the host card's button; the app also runs this 5 seconds after start and every 10 minutes)."""
        self.app.run_capture(only=CAPTURE_HOSTS.get(host) if host else None, quiet=host is None)

    def pause_capture(self) -> bool:
        from datetime import datetime, timedelta, timezone

        from bio_ce.capture import collector
        from bio_ce.ui.dialogs import ChoiceDialog

        control = self.control
        if control is None:
            return False
        if any(self.capture_state(host).get("paused") for host in CAPTURE_HOSTS):
            collector.resume(control, self.capture_roots())
            self.refresh_capture()
            return True
        choice = ChoiceDialog(self.app.root, self.app.theme, title=t("capture.pause.title"),
                              message=t("capture.pause.message"), confirm_text=t("capture.pause.confirm"),
                              choices=[(key, t(f"capture.pause.{key}"), "") for key in ("hour", "today", "forever")]).ask()
        if choice is None:
            return False
        now = datetime.now(timezone.utc)
        if choice == "hour":
            until = now + timedelta(hours=1)
        elif choice == "today":
            local = datetime.now().astimezone()
            until = local.replace(hour=23, minute=59, second=59, microsecond=0)
        else:
            until = datetime(9999, 12, 31, tzinfo=timezone.utc)
        collector.pause(control, until)
        self.refresh_capture()
        return True

    def clear_capture(self, host: str) -> bool:
        from bio_ce.capture import collector

        control = self.control
        if control is None or not self.app.require_action("review"):
            return False
        name = host_name(host)
        if not self.app.confirm(title=t("capture.clear.title", name=name), message=t("capture.clear.message"),
                                confirm_text=t("capture.clear.confirm"), danger=True):
            return False
        removed, _files = collector.turn_off_and_clear(control, CAPTURE_HOSTS[host])
        self.app.notify("info", t("capture.cleared", count=removed), title=t("capture.row"))
        self.app.data_changed()
        self.refresh_capture()
        return True

    def on_show(self) -> None:
        was_stale = self.stale
        super().on_show()
        if not was_stale:
            self.refresh_servers()  # the count changes without the page knowing; reading it doesn't ask the hosts

    @property
    def control(self):
        return getattr(self.app.connection_manager, "control", None)

    def release_brakes(self, host: str) -> None:
        """The person releases this connection's brakes (v0.5 V1: only a person can)."""
        card = self.cards.get(host)
        control = self.control
        status = card.status if card is not None else None
        if card is None or control is None or status is None or not status.connection_id:
            return
        try:
            control.release_brakes(status.connection_id, released_by="user_app")
        except Exception as error:  # noqa: BLE001 - said, not raised
            self.app.notify("error", str(error))
            return
        card.show_refusals()
        card._show_attention()

    # BIO CE servers (v0.4.4 §9.2) -----------------------------------------

    def data_folder(self) -> Path:
        """Where the servers keep their records: the folder of the user database, as the MCP server sees it."""
        return Path(self.app.paths.user_database).parent

    def _servers(self) -> list[ServerRecord]:
        try:
            return running(self.data_folder())
        except OSError:
            return []

    def server_counts(self) -> tuple[dict[str | None, int], int]:
        """Running BIO CE servers per connection ID, and in total."""
        counts: dict[str | None, int] = {}
        records = self._servers()
        for record in records:
            counts[record.connection_id] = counts.get(record.connection_id, 0) + 1
        return counts, len(records)

    def refresh_servers(self) -> None:
        records = self._servers()
        for card in self.cards.values():
            connection = card.status.connection_id if card.status is not None else None
            card.show_servers([record for record in records if connection and record.connection_id == connection])
        self.servers_total.configure(text=t("connections.servers.total", count=len(records)) if records
                                     else t("connections.servers.none"))
        self.advanced.set_hint(t("connections.advanced.hint",
                                 servers=t("connections.advanced.servers", count=len(records)) if records
                                 else t("connections.servers.none")))

    def end_idle_servers(self) -> list[int]:
        """End the BIO CE servers with no request for IDLE_SERVER_SECONDS, after the user confirms. Returns their
        process IDs. Only on the user's request: nothing calls this on its own (v0.4.4)."""
        hours = IDLE_SERVER_SECONDS // 3600
        idle = [record for record in self._servers()
                if record.pid != os.getpid() and record.idle_seconds() >= IDLE_SERVER_SECONDS]
        if not idle:
            self.refresh_servers()
            self.app.notify("info", t("connections.servers.none_idle", hours=hours))
            return []
        if not self.app.confirm(
            title=t("connections.servers.end_title", count=len(idle)),
            message=t("connections.servers.end_message", hours=hours),
            points=(t("connections.servers.end_point_fail"), t("connections.servers.end_point_keep", hours=hours)),
            confirm_text=t("connections.servers.end_confirm"),
            danger=True,
        ):
            return []
        try:
            ended = end_idle(self.data_folder(), IDLE_SERVER_SECONDS)
        except OSError:
            self.refresh_servers()
            self.app.notify("error", t("connections.servers.end_failed"), title=t("connections.servers.ended_title"))
            return []
        self.refresh_servers()
        self.app.notify("success", t("connections.servers.ended", count=len(ended)),
                        title=t("connections.servers.ended_title"))
        return ended

    def refresh_activity(self) -> None:
        theme, c = self.theme, self.colors
        for child in self.activity_list.winfo_children():
            child.destroy()
        control = self.control
        activity: tuple[AuditEntry, ...] = control.recent_activity(limit=15) if control is not None else ()
        try:
            waiting = int(control.pending_review_count()) if control is not None else 0
        except Exception:  # noqa: BLE001
            waiting = 0
        self.reviews_link.set_text(t("connections.open_reviews_count", count=waiting) if waiting
                                   else t("connections.open_reviews"))
        refresh_badges = getattr(self.app, "refresh_badges", None)
        if refresh_badges is not None:
            refresh_badges()
        if not activity:
            caption_label(self.activity_list, theme, t("connections.activity.none"), muted=True).pack(fill="x")
        if len(activity) > ACTIVITY_LINES:
            self.activity_more.set_text(t("connections.activity.fewer") if self.activity_all
                                        else t("connections.activity.all", count=len(activity)))
            self.activity_more.pack(anchor="w", pady=(theme.px(SPACE_XS), 0))
        else:
            self.activity_more.pack_forget()
        for entry in activity if self.activity_all else activity[:ACTIVITY_LINES]:
            label, kind = ACTIVITY_LABELS.get(entry.outcome, (entry.outcome, "neutral"))
            row = tk.Frame(self.activity_list, background=c.surface)
            row.pack(fill="x", pady=theme.px(SPACE_XXS))
            Pill(row, theme, label, kind).pack(side="left", anchor="n")
            # What the tool asked for, in words (rc3: the stored action "create" showed as it is on Korean screens).
            action = ACTIVITY_ACTIONS.get(entry.action, "connections.activity.action.other")
            text = f"{host_name(entry.host)} · {t(action)}"
            if entry.title:
                text += f" · “{preview(entry.title, 60)}”"
            reason = entry.detail.get("decision") or entry.detail.get("reason") or ""
            link = entry.memory_id if entry.outcome in ("created", "updated", "approved", "duplicate") else None
            widget = Button(row, theme, text, variant="link" if link else "subtle",
                            command=(lambda m=link: self.app.open_memory(m)) if link else None)
            widget.pack(side="left", padx=(theme.px(SPACE_S), 0))
            if reason:
                tk.Label(row, text=preview(reason, 70), font=theme.font("caption"), background=c.surface,
                         foreground=c.text_muted).pack(side="left", padx=(theme.px(SPACE_S), 0))
            tk.Label(row, text=relative_time(entry.recorded_at), font=theme.font("caption"), background=c.surface,
                     foreground=c.text_muted).pack(side="right")

    def toggle_activity(self) -> None:
        self.activity_all = not self.activity_all
        self.refresh_activity()

    def focus_default(self) -> None:
        self.focus_set()

    # Actions --------------------------------------------------------------

    def connect_desktop(self) -> None:
        host, name = DESKTOP, host_name(DESKTOP)
        manager = self.app.connection_manager
        path = manager.desktop_config_path() if hasattr(manager, "desktop_config_path") else None
        if not self.app.confirm(
            title=t("connections.desktop.title", name=name),
            message=t("connections.desktop.message"),
            points=(
                t("connections.desktop.settings_file", path=path) if path
                else t("connections.desktop.settings_file_found"),
                t("connections.desktop.point_backup"),
                t("connections.desktop.point_read", provider=PROVIDER_EXAMPLES[host]),
                t("connections.connect.point_auto_on", name=name),  # R2 D22: Auto memory from the start
                t("connections.setup.point_desktop_parts"),
                t("connections.setup.point_undo"),
                t("connections.desktop.point_check"),
                desktop_restart(),
            ),
            confirm_text=t("connections.action.connect"),
        ):
            return
        self.setup_hosts([host])

    def save_skill_zip(self, host: str = DESKTOP) -> Path | None:
        """Save the memory skill as a ZIP for the user to upload in Claude (BIO CE never uploads it)."""
        manager = self.app.connection_manager
        if not self.app.confirm(title=t("connections.skill.zip_title"), message=desktop_skill_note(),
                                points=(t("connections.skill.zip_point"),),
                                confirm_text=t("connections.skill.zip_confirm")):
            return None
        target = self.app.ask_save_path(title=t("connections.skill.zip_save_title"), defaultextension=".zip",
                                        initialfile="bio-ce-memory.zip", filetypes=(("ZIP", "*.zip"),))
        if not target:
            return None
        try:
            with open(target, "xb") as handle:
                handle.write(manager.skill_zip(host))
        except FileExistsError:
            self.app.notify("warning", t("connections.skill.zip_exists"), title=t("connections.skill.not_saved"))
            return None
        except (OSError, MCPConnectionError):
            self.app.notify("error", t("connections.skill.zip_failed"), title=t("connections.skill.not_saved"))
            return None
        self.app.notify("success", t("connections.skill.zip_saved"), title=t("connections.skill.zip_saved_title"),
                        action=(t("connections.skill.show_in_folder"), lambda: self.app.reveal_file(Path(target))))
        return Path(target)

    def connect_host(self, host: str) -> None:
        if host == DESKTOP:
            self.connect_desktop()
            return
        name = host_name(host)
        code_mode_point = (t("connections.code_mode.connect_point"),) if host == "codex" else ()
        if not self.app.confirm(
            title=t("connections.connect.title", name=name),
            message=t("connections.setup.message"),
            points=(
                t("connections.connect.point_read", name=name),
                t("connections.connect.point_provider", name=name, provider=PROVIDER_EXAMPLES[host]),
                # R2 D22 (owner 2026-11-21): connecting sets up everything; what each part does is said here.
                *((t("connections.auto.point_support", name=name, detail=say(auto_memory_support(host).detail)),)
                  if auto_memory_support(host).level != "available" else ()),
                t("connections.connect.point_auto_on", name=name),
                t("connections.setup.point_recall", name=name),
                t("connections.auto.point_approval", name=name),
                t("connections.setup.point_undo"),
                t("connections.connect.point_backup"),
                t("connections.connect.point_check"),
                *code_mode_point,
            ),
            confirm_text=t("connections.action.connect"),
            links=((t("connections.skill.preview_link"), lambda dialog: self._show_skill(host, dialog)),),
        ):
            return
        self.setup_hosts([host])

    def setup_hosts(self, hosts: list[str]) -> None:
        """Connect each tool with everything it supports, all or nothing (R2 D22-1, D22-2), one after another on a
        worker thread. Also used by "Connect all" on first start and by "Switch to automatic"."""
        manager = self.app.connection_manager
        for host in hosts:
            card = self.cards[host]
            card.setup_result = None
            card.set_busy(t("connections.connecting"))
            card.show_checks(())

        def work():
            results = []
            for host in hosts:
                try:
                    results.append(manager.connect_all(host, approved=True))
                except Exception as exc:  # noqa: BLE001 - reported on the card; the others still run
                    from bio_ce.host_setup import REGISTER, SetupResult

                    results.append(SetupResult(host, False, (), REGISTER, str(exc)))
            return results

        self.app.run_task(work, self._set_up, lambda error: [self._failed(host, error, "connect") for host in hosts])

    def _set_up(self, results) -> None:
        for result in results:
            self._finish(result.host)
            card = self.cards[result.host]
            name = host_name(result.host)
            if result.ok:
                card.setup_result = None
                message = (t("connections.setup.done", name=name) + " "
                           + settings_summary(self.connection_settings(result.host)) + " "
                           + (desktop_restart() + " " + desktop_skill_note() if result.host == DESKTOP
                              else t("connections.line.restart", name=name)) + " " + app_closed_note())
                self.app.notify("success", message, title=t("connections.connected.title", name=name))
            else:
                card.setup_result = result
                self.app.notify("error", self.status_text(result.host, card.status, (), result),
                                title=t("connections.setup.failed_title", name=name))
        self.app.hosts_changed()
        for result in results:
            self.cards[result.host].show_status_line()

    def switch_to_automatic(self) -> None:
        """R2 D22-4: set up the rest for the tools connected before, after the user confirms."""
        hosts = list(self.switch_hosts)
        if not hosts:
            return
        names = ", ".join(host_name(host) for host in hosts)
        if not self.app.confirm(title=t("connections.switch.title"), message=t("connections.switch.message"),
                                points=(t("connections.switch.point_what", names=names),
                                        t("connections.setup.point_undo"), t("connections.connect.point_backup")),
                                confirm_text=t("connections.switch.button")):
            return
        self.setup_hosts(hosts)

    def disconnect_host(self, host: str) -> None:
        name = host_name(host)
        if not self.app.confirm(
            title=t("connections.disconnect.title", name=name),
            message=t("connections.disconnect.message", name=name),
            points=(t("connections.disconnect.point_all"),
                    t("connections.disconnect.point_backup"),
                    t("connections.disconnect.point_memories")),
            confirm_text=t("connections.action.disconnect"),
        ):
            return
        card = self.cards[host]
        card.setup_result = None
        card.set_busy(t("connections.disconnecting"))
        card.show_checks(())
        self.app.run_task(
            lambda: self.app.connection_manager.disconnect_all(host, approved=True),
            lambda result: self._disconnected(host, result),
            lambda error: self._failed(host, error, "disconnect"),
        )

    def set_mode(self, host: str, mode: str) -> None:
        name = host_name(host)
        status = self.cards[host].status
        if status is not None and status.mode == mode:
            return
        if mode == MODE_AUTO_MEMORY and not self.app.confirm(
            title=t("connections.auto.title", name=name),
            message=t("connections.auto.message", name=name),
            points=(
                *((t("connections.auto.point_support", name=name, detail=say(auto_memory_support(host).detail)),)
                  if auto_memory_support(host).level != "available" else ()),
                t("connections.auto.point_what"),
                t("connections.auto.point_refused"),
                t("connections.auto.point_approval", name=name),
                t("connections.auto.point_provider", name=name),
                t("connections.auto.point_back"),
            ),
            confirm_text=t("connections.auto.confirm"),
        ):
            return
        try:
            self.app.connection_manager.set_mode(host, mode)
        except MCPConnectionError as exc:
            self.app.notify("error", say(exc), title=t("connections.auto.failed_title", name=name))
            return
        self.app.hosts_changed()
        self.app.notify("success", host_message(host, self.app.host_statuses(refresh=False).get(host)),
                        title=t("connections.mode.changed_title", name=name, mode=MODE_TEXTS[mode]))

    def bulk_revert(self, host: str):
        """Open "Undo what this tool wrote" for a connected tool (LLM-only stage 2)."""
        from bio_ce.ui.bulk_revert_dialog import BulkRevertDialog

        status = self.cards[host].status
        if status is None or not status.connection_id:
            self.app.notify("info", t("connections.bulk.not_connected", name=host_name(host)))
            return None
        return BulkRevertDialog(self.app, self.theme, connection_id=status.connection_id,
                                name=host_name(host)).show()

    def connection_settings(self, host: str) -> dict | None:
        manager = self.app.connection_manager
        if not hasattr(manager, "connection_settings"):
            return None
        try:
            return manager.connection_settings(host)
        except Exception:  # noqa: BLE001 - a settings read must never break the page
            return None

    def personal_access(self, host: str) -> tuple[bool, bool] | None:
        """This host's Personal access, or None when Personal is off or the host is not connected."""
        manager = self.app.connection_manager
        if not hasattr(manager, "personal_access") or not self.app.personal_enabled():
            return None
        try:
            return manager.personal_access(host)
        except Exception:  # noqa: BLE001 - a settings read must never break the page
            return None

    def change_personal(self, host: str) -> None:
        """Allow, narrow, or remove one host's Personal access. Allowing needs the transfer consent."""
        name = host_name(host)
        current = self.personal_access(host)
        if current is None:
            self.app.notify("info", t("connections.personal.off_message"), title=t("connections.personal.off_title"))
            return
        choice = self.app.ask_choice(
            title=t("connections.personal.title", name=name),
            message=t("connections.personal.message", name=name),
            choices=[("read", t("connections.personal.read"), t("connections.personal.read_detail", name=name)),
                     ("write", t("connections.personal.read_write"),
                      t("connections.personal.write_detail", name=name)),
                     ("off", t("connections.off"), t("connections.personal.off_detail", name=name))],
            confirm_text=t("connections.personal.continue"))
        if choice is None:
            return
        read, write = choice in ("read", "write"), choice == "write"
        if read and not current[0]:
            choices: dict[str, bool] = {}
            accepted = self.app.confirm(
                title=t("connections.personal.allow_title", name=name),
                message=t("connections.personal.allow_message", name=name, provider=PROVIDER_EXAMPLES[host]),
                points=(t("connections.personal.point_hooks"),
                        t("connections.personal.point_off")),
                options=(("consent", t("connections.personal.consent"), False),),
                choices=choices, confirm_text=t("connections.personal.allow_confirm"))
            if not accepted or not choices.get("consent"):
                if accepted:
                    self.app.notify("info", t("connections.personal.not_ticked"),
                                    title=t("connections.personal.title", name=name))
                return
        try:
            self.app.connection_manager.set_personal_access(host, can_read=read, can_write=write)
        except Exception as exc:  # noqa: BLE001 - shown to the user
            self.app.notify("error", say(exc) or t("connections.setting_failed"),
                            title=t("connections.personal.title", name=name))
            return
        self.app.notify("success", {"read": t("connections.personal.now_read", name=name),
                                    "write": t("connections.personal.now_write", name=name),
                                    "off": t("connections.personal.now_off", name=name)}[choice],
                        title=t("connections.personal.title", name=name))
        self.app.hosts_changed()

    def toggle_projects(self, host: str) -> None:
        """All project spaces on or off for one host. General access always follows the Access mode."""
        current = self.connection_settings(host) or {"all_projects": True}
        wanted = not current.get("all_projects", True)
        name = host_name(host)
        try:
            self.app.connection_manager.set_connection_settings(host, all_projects=wanted)
        except Exception as exc:  # noqa: BLE001 - shown to the user
            self.app.notify("error", say(exc) or t("connections.setting_failed"),
                            title=t("connections.spaces.title", name=name))
            return
        self.app.notify("success", t("connections.spaces.now_all", name=name) if wanted else
                        t("connections.spaces.now_general", name=name), title=t("connections.spaces.title", name=name))
        self.app.hosts_changed()

    def toggle_save_mode(self, host: str) -> None:
        """Curated (default) or Collect for one host, after the user confirms what changes."""
        current = (self.connection_settings(host) or {}).get("save_mode", "curated")
        wanted = "curated" if current == "collect" else "collect"
        name = host_name(host)
        if wanted == "collect":
            points = (
                t("connections.saving.collect_point_what", name=name),
                t("connections.saving.collect_point_use"),
                t("connections.saving.collect_point_cleanup"),
                t("connections.saving.collect_point_review"),
                t("connections.saving.collect_point_skill"),
            )
            title = t("connections.saving.collect_title", name=name)
            message, confirm = t("connections.saving.collect_message"), t("connections.saving.to_collect")
            done = t("connections.saving.now_collect", name=name)
        else:
            points = (t("connections.saving.curated_point_what"), t("connections.saving.curated_point_inbox"),
                      t("connections.saving.curated_point_skill"))
            title = t("connections.saving.curated_title", name=name)
            message, confirm = t("connections.saving.curated_message"), t("connections.saving.to_curated")
            done = t("connections.saving.now_curated", name=name)
        if not self.app.confirm(title=title, message=message, points=points, confirm_text=confirm):
            return
        try:
            self.app.connection_manager.set_connection_settings(host, save_mode=wanted)
        except Exception as exc:  # noqa: BLE001 - shown to the user
            self.app.notify("error", say(exc) or t("connections.setting_failed"),
                            title=t("connections.saving.title", name=name))
            return
        self.app.notify("success", done, title=t("connections.saving.title", name=name))
        self._rewrite_skill_for_mode(host)
        self.app.hosts_changed()

    def _rewrite_skill_for_mode(self, host: str) -> None:
        """The managed skill follows the saving mode. An edited skill is replaced only if the user says so."""
        status = self.cards[host].status
        state = (status.skill if status is not None else None) or memory_skill.ABSENT
        if state == memory_skill.ABSENT:
            return
        name = host_name(host)
        replacing = state == memory_skill.MODIFIED
        if replacing and not self.app.confirm(
            title=t("connections.skill.replace_title", name=name),
            message=t("connections.skill.rewrite_message"),
            points=(t("connections.skill.point_edited_backup"),
                    t("connections.skill.point_keep")),
            confirm_text=t("connections.action.replace"), cancel_text=t("connections.skill.keep_mine"), danger=True,
        ):
            return
        agents = status is not None and status.agents_block not in (None, memory_skill.ABSENT)
        manager = self.app.connection_manager
        self.cards[host].set_busy(t("connections.skill.updating"))
        self.app.run_task(lambda: manager.install_memory_skill(host, approved=True, replace_modified=replacing,
                                                               agents_md=agents),
                          lambda results: self._skill_done(host, results),
                          lambda error: self._failed(host, error, "skill"))

    def toggle_hooks(self, host: str) -> None:
        name = host_name(host)
        status = self.cards[host].status
        installing = not (status is not None and status.hooks_installed)
        if installing:
            backup = t("connections.hooks.point_backup_codex") if host == "codex" \
                else t("connections.hooks.point_backup")
            # The R2 §5.6 spike adds a third hook that asks the AI to save: the consent must say so.
            env = getattr(self.app.connection_manager, "env", None) or {}
            spike = (t("connections.hooks.point_stop_spike"),) \
                if host == "claude" and env.get(host_hooks.STOP_EXTRACT_ENV) == "1" else ()
            if not self.app.confirm(
                title=t("connections.hooks.add_title", name=name),
                message=t("connections.hooks.add_message", name=name),
                points=(
                    t("connections.hooks.point_start"),
                    t("connections.hooks.point_prompt"),
                    t("connections.hooks.point_silent"),
                    *spike,
                    backup,
                ),
                confirm_text=t("connections.hooks.add_confirm"),
            ):
                return
        card = self.cards[host]
        card.set_busy(t("connections.hooks.updating"))
        manager = self.app.connection_manager
        self.app.run_task(
            (lambda: manager.install_hooks(host, approved=True)) if installing
            else (lambda: manager.remove_hooks(host, approved=True)),
            lambda _result: self._hooks_done(host, installing),
            lambda error: self._failed(host, error, "hooks"),
        )

    def apply_code_mode(self, host: str) -> None:
        if not self.app.confirm(
            title=t("connections.code_mode.title"),
            message=t("connections.code_mode.message"),
            points=(
                t("connections.code_mode.point_version"),
                t("connections.code_mode.point_backup"),
                t("connections.code_mode.point_other"),
            ),
            confirm_text=t("connections.action.apply"),
        ):
            return
        card = self.cards[host]
        card.set_busy(t("connections.code_mode.updating"))
        self.app.run_task(
            lambda: self.app.connection_manager.apply_codex_code_mode(approved=True),
            lambda result: self._code_mode_done(host, result),
            lambda error: self._failed(host, error, "code_mode"),
        )

    def _code_mode_done(self, host: str, result: CodeModeResult) -> None:
        self._finish(host)
        kind = "success" if result.state in ("applied", "already_applied") else "warning"
        self.app.notify(kind, say(result.detail), title=t("connections.code_mode.done_title"))

    def _show_skill(self, host: str, parent: tk.Misc | None = None) -> None:
        path = self.app.connection_manager.memory_skill_path(host)
        mode = (self.connection_settings(host) or {}).get("save_mode", memory_skill.CURATED)
        body = t("connections.skill.location", path=path) + "\n\n" + memory_skill.render(mode=mode)
        TextViewerDialog(parent or self, self.theme, t("connections.skill.viewer_title"), body).show(
            modal=parent is not None)

    def preview_skill(self, host: str) -> None:
        self._show_skill(host)

    def toggle_skill(self, host: str) -> None:
        name = host_name(host)
        status = self.cards[host].status
        state = (status.skill if status is not None else None) or memory_skill.ABSENT
        manager = self.app.connection_manager
        path = manager.memory_skill_path(host)
        if state == memory_skill.CURRENT:
            if not self.app.confirm(
                title=t("connections.skill.remove_title", name=name),
                message=t("connections.skill.remove_message", path=path),
                points=(t("connections.skill.point_backup_kept"), t("connections.skill.point_stays")),
                confirm_text=t("connections.action.remove"),
            ):
                return
            work = lambda: manager.remove_memory_skill(host, approved=True)
        else:
            replacing = state == memory_skill.MODIFIED
            if replacing:
                title = t("connections.skill.replace_title", name=name)
            elif state == memory_skill.OUTDATED:
                title = t("connections.skill.update_title", name=name)
            else:
                title = t("connections.skill.install_title", name=name)
            if not self.app.confirm(
                title=title,
                message=t("connections.skill.install_message", name=name, path=path),
                points=((t("connections.skill.point_edited_backup"),) if replacing else ())
                + (t("connections.skill.point_server"),),
                confirm_text=t("connections.action.replace") if replacing else t("connections.action.install"),
                danger=replacing,
                links=((t("connections.skill.preview_link"), lambda dialog: self._show_skill(host, dialog)),),
            ):
                return
            work = lambda: manager.install_memory_skill(host, approved=True, replace_modified=replacing)
        card = self.cards[host]
        card.set_busy(t("connections.skill.updating"))
        self.app.run_task(work, lambda results: self._skill_done(host, results),
                          lambda error: self._failed(host, error, "skill"))

    def _skill_done(self, host: str, results) -> None:
        self._finish(host)
        self.app.notify("success", _skill_message(host_name(host), results[0]), title=t("connections.row.skill"))

    def _hooks_done(self, host: str, installed: bool) -> None:
        self._finish(host)
        name = host_name(host)
        if installed:
            message = t("connections.hooks.added_codex", name=name) if host == "codex" \
                else t("connections.hooks.added", name=name)
        else:
            message = t("connections.hooks.removed", name=name)
        self.app.notify("success", message, title=t("connections.hooks.updated_title"))

    def pause_all(self) -> None:
        control = self.control
        if control is None or not self.app.confirm(
            title=t("connections.pause.title"),
            message=t("connections.pause.message"),
            points=(t("connections.pause.point_sessions"), t("connections.pause.point_nothing")),
            confirm_text=t("connections.pause.confirm"),
            danger=True,
        ):
            return
        count = control.pause_all()
        self.app.hosts_changed()
        self.app.notify("success", t("connections.pause.done", count=count), title=t("connections.pause.done_title"))

    def diagnose_host(self, host: str) -> None:
        card = self.cards[host]
        card.set_busy(t("connections.checking"))
        self.app.run_task(
            lambda: self.app.connection_manager.diagnose(host),
            lambda checks: self._diagnosed(host, checks),
            lambda error: self._failed(host, error, "diagnose"),
        )

    def _finish(self, host: str) -> None:
        self.cards[host].set_busy(None)
        self.app.hosts_changed()


    def _disconnected(self, host: str, result) -> None:
        """After "Disconnect" took everything away (R2 D22-6): say so, and which files only lost our items because
        another program changed them meanwhile."""
        self._finish(host)
        if host in CAPTURE_HOSTS and self.control is not None:  # R2 §9.2: disconnecting turns its capture off
            from bio_ce.capture.collector import turn_off

            turn_off(self.control, CAPTURE_HOSTS[host])
        name = host_name(host)
        message = t("connections.disconnected.all", name=name)
        changed = getattr(result, "changed_meanwhile", ())
        if changed:
            message += " " + t("connections.disconnected.changed", count=len(changed))
        if host == DESKTOP:
            message += " " + desktop_restart()
        self.app.notify("success", message, title=t("connections.disconnected.title", name=name))

    def _diagnosed(self, host: str, checks: tuple[DiagnosticCheck, ...]) -> None:
        self._finish(host)
        card = self.cards[host]
        card.show_checks(checks)
        card.open_details()  # the results are in the details: they stay open on them (POLISH §3.1)
        self.update_idletasks()
        self.scroll.scroll_to_widget(card.results)
        failures = [check for check in checks if check.outcome == "fail"]
        name = host_name(host)
        if failures:
            self.app.notify("warning", t("connections.diagnose.attention", count=len(failures)),
                            title=t("connections.diagnose.title", name=name))
        else:
            self.app.notify("success", t("connections.diagnose.passed"),
                            title=t("connections.diagnose.passed_title", name=name))

    def _failed(self, host: str, error: BaseException, action: str) -> None:
        self._finish(host)
        name = host_name(host)
        titles = {"connect": t("connections.failed.connect", name=name),
                  "disconnect": t("connections.failed.disconnect", name=name),
                  "diagnose": t("connections.failed.diagnose", name=name),
                  "hooks": t("connections.failed.hooks", name=name),
                  "code_mode": t("connections.failed.code_mode"), "skill": t("connections.failed.skill")}
        if isinstance(error, MCPConnectionConflict):
            message = t("connections.failed.conflict", error=say(error))
            kind = "warning"
        elif isinstance(error, MCPConnectionError):
            message = say(error)
            kind = "error"
        else:
            message = t("connections.failed.other", name=name)
            kind = "error"
        self.app.notify(kind, message, title=titles[action])


def _skill_message(name: str, result: SkillResult) -> str:
    return {
        "installed": t("connections.skill.result.installed", name=name),
        "updated": t("connections.skill.result.updated", name=name),
        "unchanged": t("connections.skill.result.unchanged", name=name),
        "kept_modified": t("connections.skill.result.kept_modified", name=name),
        "removed": t("connections.skill.result.removed", name=name),
        "absent": t("connections.skill.result.absent", name=name),
    }.get(result.state, t("connections.skill.result.other", state=result.state))


__all__ = ["ConnectionsPage", "HostCard", "app_closed_note", "host_message", "settings_summary"]
