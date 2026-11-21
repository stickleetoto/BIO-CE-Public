# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Dashboard: status, counts, recent memories, and AI host overview."""

from __future__ import annotations

import tkinter as tk

from bio_ce.connections import HostStatus, auto_memory_support
from bio_ce.engine.contract import EngineUnavailable
from bio_ce.ui.format import HOSTS, body_without_title, host_name, preview, relative_time
from bio_ce.ui.hub.data import INBOX
from bio_ce.ui.i18n import t
from bio_ce.ui.pages import Page
from bio_ce.ui.theme import RECENT_TWO_COLUMNS_FROM, SPACE_L, SPACE_M, SPACE_S, SPACE_XL, SPACE_XS, SPACE_XXS
from bio_ce.ui.widgets import (
    Button,
    Card,
    ElideLabel,
    EmptyState,
    Pill,
    RowButton,
    ScrollFrame,
    WrapLabel,
    caption_label,
    section_label,
)


RECENT_LIMIT = 6


def host_pill(status: HostStatus | None) -> tuple[str, str]:
    if status is None:
        return t("dashboard.host.unavailable"), "danger"
    if not status.installed:
        return t("dashboard.host.not_installed"), "neutral"
    if status.configuration_conflict:
        return t("dashboard.needs_attention"), "warning"
    if status.connected and status.legacy:
        return t("dashboard.host.legacy"), "success"
    if status.connected and status.mode == "auto_memory":
        if auto_memory_support(status.host).level != "available":
            return t("dashboard.host.auto_limited"), "warning"
        return t("dashboard.host.auto"), "success"
    if status.connected and status.mode == "paused":
        return t("dashboard.host.paused"), "warning"
    if status.connected:
        return t("dashboard.host.read_only"), "success"
    return t("dashboard.host.not_connected"), "neutral"


class DashboardPage(Page):
    key = "dashboard"
    nav_key = "dashboard"

    @property
    def title(self) -> str:  # type: ignore[override]
        return t("nav.dashboard")

    @property
    def subtitle(self) -> str:  # type: ignore[override]
        return t("dashboard.subtitle")

    def __init__(self, app, master) -> None:
        super().__init__(app, master)
        theme, c = self.theme, self.colors
        Button(self.actions, theme, t("hub.add"), icon="add", variant="primary",
               command=app.start_new_memory, tooltip=t("hub.add_tip")).pack(side="right")
        self.import_button = Button(self.actions, theme, t("hub.import"), variant="subtle",
                                    command=lambda: app.show_page("import"), tooltip=t("hub.import_tip"))
        self.import_button.pack(side="right", padx=(0, theme.px(SPACE_S)))
        app.gate(self.import_button, "create")
        self.copy_context_button = Button(self.actions, theme, t("hub.copy_context"), variant="subtle",
                                          command=app.copy_context, tooltip=t("hub.copy_context_tip"))
        self.copy_context_button.pack(side="right", padx=(0, theme.px(SPACE_S)))
        app.gate(self.copy_context_button, "browse")

        self.scroll = ScrollFrame(self, theme)
        self.scroll.pack(fill="both", expand=True)
        body = self.scroll.body

        stats = tk.Frame(body, background=c.bg)
        stats.pack(fill="x")
        self.stats = stats
        self.status_card = Card(stats, theme, padding=SPACE_L)
        self.count_card = Card(stats, theme, padding=SPACE_L)
        self.hosts_card = Card(stats, theme, padding=SPACE_L)
        self.review_card = Card(stats, theme, padding=SPACE_L)
        self._stat_cards = (self.status_card, self.count_card, self.hosts_card, self.review_card)

        caption_label(self.status_card.body, theme, t("dashboard.status")).pack(fill="x")
        self.status_pill = Pill(self.status_card.body, theme, t("dashboard.ready"), "success")
        self.status_pill.pack(anchor="w", pady=(theme.px(SPACE_M), theme.px(SPACE_S)))
        self.status_detail = caption_label(self.status_card.body, theme, "", muted=True)
        self.status_detail.pack(fill="x")

        caption_label(self.count_card.body, theme, t("dashboard.stored")).pack(fill="x")
        self.count_value = tk.Label(self.count_card.body, text="0", font=theme.font("stat"), background=c.surface,
                                    foreground=c.text, anchor="w")
        self.count_value.pack(fill="x")
        self.count_detail = caption_label(self.count_card.body, theme, t("dashboard.stored_detail"), muted=True)
        self.count_detail.pack(fill="x")

        caption_label(self.hosts_card.body, theme, t("dashboard.connections")).pack(fill="x")
        self.hosts_value = tk.Label(self.hosts_card.body, text="0", font=theme.font("stat"), background=c.surface,
                                    foreground=c.text, anchor="w")
        self.hosts_value.pack(fill="x")
        self.hosts_detail = caption_label(self.hosts_card.body, theme,
                                          t("dashboard.connected_of", count=len(HOSTS)), muted=True)
        self.hosts_detail.pack(fill="x")

        # One number: everything on the memory screen's "To check" tab except the folded inbox, whose number stands
        # small beside it (owner 2026-11-21; it was the review queue only, v0.4.4 §2.4). Both open the tab.
        caption_label(self.review_card.body, theme, t("dashboard.check")).pack(fill="x")
        number_row = tk.Frame(self.review_card.body, background=c.surface)
        number_row.pack(fill="x")
        self.review_value = tk.Label(number_row, text="0", font=theme.font("stat"), background=c.surface,
                                     foreground=c.text, anchor="w", cursor="hand2")
        self.review_value.pack(side="left")
        self.inbox_value = tk.Label(number_row, text="", font=theme.font("caption"), background=c.surface,
                                    foreground=c.text_muted, anchor="w", cursor="hand2")
        self.inbox_value.pack(side="left", anchor="s", padx=(theme.px(SPACE_S), 0), pady=(0, theme.px(SPACE_XS)))
        self.inbox_value.bind("<ButtonRelease-1>", lambda _e: app.open_check(INBOX))
        self.review_detail = Button(self.review_card.body, theme, t("dashboard.check_open"), variant="link",
                                    command=lambda: app.open_check("all"))
        self.review_detail.pack(anchor="w")
        self.review_value.bind("<ButtonRelease-1>", lambda _e: app.open_check("all"))
        # v0.4.5 R2 §7.2: candidates found in conversations (not in the sidebar badge) and this week's expired ones.
        self.capture_line = Button(self.review_card.body, theme, "", variant="link",
                                   command=lambda: app.open_check("capture"))
        self.expired_line = Button(self.review_card.body, theme, "", variant="link",
                                   command=lambda: app.open_capture_settings())

        lower = tk.Frame(body, background=c.bg)
        lower.pack(fill="both", expand=True, pady=(theme.px(SPACE_L), 0))
        self.lower = lower
        self.recent_card = Card(lower, theme, padding=SPACE_L)
        header = tk.Frame(self.recent_card.body, background=c.surface)
        header.pack(fill="x", pady=(0, theme.px(SPACE_S)))
        section_label(header, theme, t("dashboard.recent")).pack(side="left")
        Button(header, theme, t("dashboard.view_all"), variant="link",
               command=lambda: app.show_page("memories")).pack(side="right")
        self.recent_list = tk.Frame(self.recent_card.body, background=c.surface)
        self.recent_list.pack(fill="both", expand=True)
        self.recent_empty = EmptyState(
            self.recent_card.body, theme, icon="memories", title=t("dashboard.empty_title"),
            message=t("dashboard.empty_message"),
            actions=((t("dashboard.empty_add"), app.start_new_memory, "primary"),),
        )
        self.recent_empty.configure(height=theme.px(240))

        self.connections_card = Card(lower, theme, padding=SPACE_L)
        header = tk.Frame(self.connections_card.body, background=c.surface)
        header.pack(fill="x", pady=(0, theme.px(SPACE_S)))
        section_label(header, theme, t("dashboard.hosts")).pack(side="left")
        Button(header, theme, t("dashboard.manage"), variant="link",
               command=lambda: app.show_page("connections")).pack(side="right")
        self.host_rows: dict[str, Pill] = {}
        for host in HOSTS:
            row = RowButton(self.connections_card.body, theme, lambda: app.show_page("connections"))
            row.pack(fill="x", pady=theme.px(1))
            glyph = row.track(tk.Label(row.body, text=theme.icon("terminal"), font=theme.icon_font("normal"),
                                       background=c.surface, foreground=c.text_secondary, width=2))
            glyph.pack(side="left", anchor="n", padx=(theme.px(SPACE_XS), theme.px(SPACE_S)),
                       pady=theme.px(SPACE_M))
            # Name and status on separate lines: a long host name and a long status never clip each other.
            column = row.track(tk.Frame(row.body, background=c.surface))
            column.pack(side="left", fill="x", expand=True, pady=theme.px(SPACE_S))
            row.track(tk.Label(column, text=host_name(host), font=theme.font("body"), background=c.surface,
                               foreground=c.text, anchor="w")).pack(fill="x")
            pill = Pill(column, theme)
            pill.pack(anchor="w", pady=(theme.px(SPACE_XXS), 0))
            row.track(pill, paint=False)
            self.host_rows[host] = pill
        # The explanation paragraph that stood here is on the Connections screen (POLISH §3.5).

        footer = tk.Frame(body, background=c.bg)
        footer.pack(fill="x", pady=(theme.px(SPACE_XL), theme.px(SPACE_S)))
        tk.Label(footer, text=theme.icon("lock"), font=theme.icon_font("small"), background=c.bg,
                 foreground=c.text_muted).pack(side="left", anchor="n", padx=(0, theme.px(SPACE_S)), pady=theme.px(SPACE_XXS))
        WrapLabel(footer, t("dashboard.privacy"), font=theme.font("caption"),
                  foreground=c.text_muted).pack(side="left", fill="x", expand=True)

        self._layout_mode: str | None = None
        self._recent_rows: list = []
        self.recent_columns = 1
        self.bind("<Configure>", self._relayout, add="+")
        self._apply_layout("wide", 4)

    def focus_default(self) -> None:
        self.app.header_search.focus_set()  # the search above every page (v0.4.4 F1)

    def _card_need(self) -> int:
        """The width a status card needs: its widest button or badge, which can't wrap, plus the card's padding."""
        need = 0
        for card in self._stat_cards:
            pending = list(card.body.winfo_children())
            while pending:
                widget = pending.pop()
                if isinstance(widget, (Button, Pill)):
                    need = max(need, widget.winfo_reqwidth())
                else:
                    pending.extend(widget.winfo_children())
        return need + 2 * self.theme.px(SPACE_L) + self.theme.px(SPACE_S)

    def _relayout(self, event=None) -> None:
        try:
            width = int(event.width) if event is not None else self.winfo_width()
        except tk.TclError:
            return
        if width <= 1:
            return
        gap = self.theme.px(SPACE_M)
        need = self._card_need()
        columns = 4 if width >= 4 * need + 3 * gap else 2 if width >= 2 * need + gap else 1
        mode = "wide" if width >= self.theme.px(820) else "narrow"
        if (mode, columns) != self._layout_mode:
            self._apply_layout(mode, columns)
        recent = 2 if self.app.root.winfo_width() >= self.theme.px(RECENT_TWO_COLUMNS_FROM) else 1
        if recent != self.recent_columns:
            self.recent_columns = recent
            self._place_recent()

    def _place_recent(self) -> None:
        """Recent memories in one column, or two on a big window (§3.3), filled row by row."""
        gap = self.theme.px(SPACE_S)
        for index in range(2):
            self.recent_list.columnconfigure(index, weight=0, uniform="")
        for index, row in enumerate(self._recent_rows):
            line, column = divmod(index, self.recent_columns)
            row.grid(row=line, column=column, sticky="ew", pady=self.theme.px(1),
                     padx=(0 if column == 0 else gap, 0))
        for column in range(self.recent_columns):
            self.recent_list.columnconfigure(column, weight=1, uniform="recent")

    def _apply_layout(self, mode: str, columns: int) -> None:
        self._layout_mode = (mode, columns)
        gap = self.theme.px(SPACE_M)
        for card in self._stat_cards:
            card.grid_forget()
        for index in range(len(self._stat_cards)):
            self.stats.columnconfigure(index, weight=0, uniform="")
        for index, card in enumerate(self._stat_cards):
            row, column = divmod(index, columns)
            card.grid(row=row, column=column, sticky="nsew", padx=(0 if column == 0 else gap, 0),
                      pady=(0 if row == 0 else gap, 0))
        for column in range(columns):
            self.stats.columnconfigure(column, weight=1, uniform="stat")
        self.recent_card.grid_forget()
        self.connections_card.grid_forget()
        for index in range(2):
            self.lower.columnconfigure(index, weight=0, uniform="")
        if mode == "wide":
            self.recent_card.grid(row=0, column=0, sticky="nsew")
            self.connections_card.grid(row=0, column=1, sticky="nsew", padx=(gap, 0))
            self.lower.columnconfigure(0, weight=3, uniform="lower")
            self.lower.columnconfigure(1, weight=2, uniform="lower")
        else:
            self.recent_card.grid(row=0, column=0, sticky="nsew")
            self.connections_card.grid(row=1, column=0, sticky="nsew", pady=(gap, 0))
            self.lower.columnconfigure(0, weight=1)

    def refresh(self) -> None:
        super().refresh()
        theme, c = self.theme, self.colors
        try:
            engine = self.app.memory_engine()
            count = engine.count()
            recent = engine.list(limit=RECENT_LIMIT)
        except EngineUnavailable:
            self.status_pill.set(t("dashboard.engine_down"), "danger")
            self.status_detail.configure(text=t("dashboard.engine_down_detail"))
            count, recent = None, ()
        except Exception:
            self.status_pill.set(t("dashboard.needs_attention"), "danger")
            self.status_detail.configure(text=t("dashboard.read_failed"))
            count, recent = None, ()
        else:
            self.status_pill.set(t("dashboard.ready"), "success")
            self.status_detail.configure(text=t("dashboard.ready_detail"))
        self.count_value.configure(text="—" if count is None else f"{count:,}")
        self.count_detail.configure(text=t("dashboard.stored_detail", count=count))
        self.show_capture()

        for child in self.recent_list.winfo_children():
            child.destroy()
        self._recent_rows = []
        if recent:
            self.recent_empty.pack_forget()
            self.recent_list.pack(fill="both", expand=True)
            for record in recent:
                row = RowButton(self.recent_list, theme, lambda memory_id=record.memory_id: self.app.open_memory(memory_id))
                self._recent_rows.append(row)
                row.track(tk.Label(row.body, text=relative_time(record.recorded_at), font=theme.font("caption"),
                                   background=c.surface, foreground=c.text_muted)).pack(
                    side="right", anchor="n", padx=theme.px(SPACE_S), pady=theme.px(SPACE_S))
                text_column = row.track(tk.Frame(row.body, background=c.surface))
                text_column.pack(side="left", fill="x", expand=True, padx=theme.px(SPACE_S), pady=theme.px(SPACE_S))
                row.track(ElideLabel(text_column, text=preview(record.title, 80), font=theme.font("body_strong"),
                                     background=c.surface, foreground=c.text, width=1)).pack(fill="x")
                # The title once (rc3): only the rest of a body that repeats it, or no second line.
                rest = body_without_title(record.title, record.content)
                snippet = preview(rest, 110) or ("" if (record.content or "").strip() else t("hub.card.no_text"))
                if snippet:
                    row.track(ElideLabel(text_column, text=snippet, font=theme.font("caption"), background=c.surface,
                                         foreground=c.text_secondary, width=1)).pack(fill="x")
            self._place_recent()
        else:
            self.recent_list.pack_forget()
            if count is not None:
                self.recent_empty.pack(fill="both", expand=True)

        statuses = self.app.host_statuses(refresh=False)
        connected = 0
        for host, pill in self.host_rows.items():
            status = statuses.get(host)
            text, kind = host_pill(status)
            pill.set(text, kind)
            if status is not None and status.connected:
                connected += 1
        self.hosts_value.configure(text=str(connected))
        self.hosts_detail.configure(text=t("dashboard.connected_of", count=len(self.host_rows)))
        self.show_check_counts(self.app.pending_check_counts())
        try:
            inbox = int(self.app.inbox_count_all())
            control = getattr(self.app.connection_manager, "control", None)
            suggestions = int(control.pending_proposal_count()) if control is not None else 0
        except Exception:  # noqa: BLE001 - a count must never break the dashboard
            inbox = suggestions = 0
        if count is not None and (inbox or suggestions):
            self.count_detail.configure(text=t("dashboard.inbox_and_suggestions", inbox=inbox,
                                               suggestions=suggestions))

    def show_capture(self) -> tuple[int, int]:
        """R2 §7.2: "n candidates found in conversations" (while any waits or capture is on) and "n candidates
        expired this week" (the week starts on Monday; hidden at 0). Returns (waiting, expired)."""
        from datetime import datetime, time as day_time, timedelta, timezone

        control = getattr(self.app.connection_manager, "control", None)
        waiting = expired = 0
        on = bool(self.app.capture_hosts_on())
        if control is not None:
            try:
                waiting = control.capture_count("pending")
                local = datetime.now().astimezone()
                monday = datetime.combine((local - timedelta(days=local.weekday())).date(), day_time(0),
                                          tzinfo=local.tzinfo).astimezone(timezone.utc)
                expired = control.capture_count("expired", decided_since=monday.isoformat().replace("+00:00", "Z"))
            except Exception:  # noqa: BLE001 - an older control file: no lines
                waiting = expired = 0
        for line, count, key, shown in ((self.capture_line, waiting, "dashboard.capture_waiting", waiting or on),
                                        (self.expired_line, expired, "dashboard.capture_expired", expired)):
            if shown:
                line.set_text(t(key, count=count))
                line.pack(anchor="w")
            else:
                line.pack_forget()
        # The number of cards in a row follows their widest line (_card_need), and that is only measured on a resize:
        # a line that appears or grows after the page was drawn would be cut off (self check, 2026-11-21).
        self.update_idletasks()
        self._relayout()
        return waiting, expired

    def show_check_counts(self, counts: dict | None) -> None:
        """"To check": reviews, conversation candidates, and cleanup suggestions; the inbox small beside it. The
        number is in the warning colour while a review waits (a memory change)."""
        c = self.colors
        total = None if counts is None else counts["total"]
        self.review_value.configure(text="—" if total is None else str(total),
                                    foreground=c.warning if counts and counts["reviews"] else c.text)
        inbox = counts["inbox"] if counts else 0
        self.inbox_value.configure(text=t("dashboard.check_inbox", count=inbox) if inbox else "")
        self.review_detail.set_text(t("dashboard.check_open") if total else t("dashboard.nothing_waiting"))
        self.after_idle(self._relayout)  # a longer button text may need fewer cards per row


__all__ = ["DashboardPage", "host_pill"]
