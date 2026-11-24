# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Undo what one AI tool wrote in a period (LLM-only stage 2; owner approval 2026-11-24, item F; design §3 d).

A period, a preview (each memory and what happens to it; what is skipped and why), one confirmation, the result
with "Undo this batch", and earlier batches with their own undo. Nothing changes before the confirmation.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import tkinter as tk

from bio_ce.ui.authors import who
from bio_ce.ui.dialogs import Dialog
from bio_ce.ui.format import format_timestamp
from bio_ce.ui.i18n import t
from bio_ce.ui.theme import SPACE_L, SPACE_M, SPACE_S, SPACE_XS, Theme
from bio_ce.ui.widgets import Button, ScrollFrame, WrapLabel

PERIODS = ("hour", "today", "week", "month")


def period_bounds(key: str, now: datetime | None = None) -> tuple[datetime, datetime]:
    """[start, end) in UTC for a period choice; "today" starts at local midnight."""
    now = now or datetime.now(timezone.utc)
    if key == "hour":
        return now - timedelta(hours=1), now + timedelta(seconds=1)
    if key == "today":
        local = now.astimezone()
        return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc), \
            now + timedelta(seconds=1)
    days = 7 if key == "week" else 30
    return now - timedelta(days=days), now + timedelta(seconds=1)


def reason_text(skipped) -> str:
    if skipped.reason == "changed_later":
        return t("bulk.reason.changed_later", who=who(skipped.changed_by or {}))
    return t(f"bulk.reason.{skipped.reason}")


class BulkRevertDialog(Dialog):
    def __init__(self, app, theme: Theme, *, connection_id: str, name: str) -> None:
        super().__init__(app.root, theme, t("bulk.title", name=name), resizable=True)
        self.app = app
        self.connection_id = connection_id
        self.name = name
        self.plan = None
        self.last_batch = None  # the latest apply or undo (Dialog.result is the base class's own)
        self.period = tk.StringVar(value="today")
        c = theme.colors
        tk.Label(self.content, text=t("bulk.title", name=name), font=theme.font("title"), background=c.surface,
                 foreground=c.text, anchor="w").pack(fill="x")
        WrapLabel(self.content, t("bulk.intro", name=name), font=theme.font("body"),
                  foreground=c.text_secondary).pack(fill="x", pady=(theme.px(SPACE_S), 0))
        row = tk.Frame(self.content, background=c.surface)
        row.pack(fill="x", pady=(theme.px(SPACE_M), 0))
        tk.Label(row, text=t("bulk.period"), font=theme.font("body_strong"), background=c.surface,
                 foreground=c.text).pack(side="left")
        self.period_buttons: dict[str, Button] = {}
        for key in PERIODS:
            button = Button(row, theme, t(f"bulk.period.{key}"), variant="chip",
                            command=lambda k=key: self.choose(k))
            button.pack(side="left", padx=(theme.px(SPACE_S), 0))
            self.period_buttons[key] = button
        self.preview_button = Button(row, theme, t("bulk.preview"), command=self.preview)
        self.preview_button.pack(side="right")
        self.scroll = ScrollFrame(self.content, theme)
        self.scroll.pack(fill="both", expand=True, pady=(theme.px(SPACE_M), 0))
        self.list = self.scroll.body
        self.status = WrapLabel(self.content, "", font=theme.font("body_strong"), foreground=c.text)
        self.status.pack(fill="x", pady=(theme.px(SPACE_S), 0))
        self.undo_button = self.add_button(t("bulk.undo_batch"), self.undo_last)
        self.undo_button.set_enabled(False)
        self.apply_button = self.add_button(t("bulk.apply", count=0), self.apply, variant="primary")
        self.apply_button.set_enabled(False)
        self.close_button = self.add_button(t("common.close"), self.cancel)
        self.choose("today")
        self.show_history()

    # Steps --------------------------------------------------------------------------------------------------

    def choose(self, key: str) -> None:
        self.period.set(key)
        for name, button in self.period_buttons.items():
            button.set_variant("chip_selected" if name == key else "chip")
        self.plan = None
        self.apply_button.set_enabled(False)

    def control(self):
        return getattr(self.app.connection_manager, "control", None)

    def preview(self) -> None:
        start, end = period_bounds(self.period.get())
        self.plan = self.app.service.bulk_revert_preview(self.control(), self.connection_id, start, end)
        self.render_plan()

    def apply(self) -> None:
        if self.plan is None or not self.plan.items:
            return
        if not self.app.confirm(title=t("bulk.confirm.title", name=self.name),
                                message=t("bulk.confirm.message", count=len(self.plan.items),
                                          skipped=len(self.plan.skipped)),
                                confirm_text=t("bulk.confirm.button")):
            return
        self.last_batch = self.app.service.bulk_revert_apply(self.control(), self.plan)
        self.plan = None
        self.apply_button.set_enabled(False)
        self.undo_button.set_enabled(bool(self.last_batch.done))
        self.render_result(t("bulk.done", count=len(self.last_batch.done)), self.last_batch.skipped)
        self.app.data_changed()

    def undo_last(self) -> None:
        if self.last_batch is not None:
            self.undo(self.last_batch.batch_id)

    def undo(self, batch_id: str) -> None:
        undone = self.app.service.bulk_revert_undo(self.control(), batch_id)
        self.last_batch = undone
        self.undo_button.set_enabled(bool(undone.done))
        self.render_result(t("bulk.undone", count=len(undone.done)), undone.skipped)
        self.app.data_changed()

    # Drawing ------------------------------------------------------------------------------------------------

    def clear(self) -> None:
        for child in self.list.winfo_children():
            child.destroy()

    def line(self, text: str, *, strong: bool = False, muted: bool = False, indent: bool = False) -> WrapLabel:
        c = self.theme.colors
        label = WrapLabel(self.list, text, font=self.theme.font("body_strong" if strong else "body"),
                          foreground=c.text_muted if muted else c.text)
        label.pack(fill="x", pady=(self.theme.px(SPACE_XS), 0), padx=(self.theme.px(SPACE_L) if indent else 0, 0))
        return label

    def render_plan(self) -> None:
        self.clear()
        plan = self.plan
        if not plan.items and not plan.skipped:
            self.status.configure(text=t("bulk.none", name=self.name))
            self.apply_button.set_enabled(False)
            return
        self.status.configure(text="")
        self.line(t("bulk.will", count=len(plan.items)), strong=True)
        for item in plan.items:
            self.line(f"{item.title} — {t(f'bulk.action.{item.action}')}", indent=True)
        if plan.skipped:
            self.line(t("bulk.skipped", count=len(plan.skipped)), strong=True)
            for skipped in plan.skipped:
                self.line(f"{skipped.title} — {reason_text(skipped)}", muted=True, indent=True)
        self.apply_button.set_text(t("bulk.apply", count=len(plan.items)))
        self.apply_button.set_enabled(bool(plan.items))

    def render_result(self, headline: str, skipped) -> None:
        self.clear()
        self.status.configure(text=headline)
        if skipped:
            self.line(t("bulk.skipped", count=len(skipped)), strong=True)
            for item in skipped:
                self.line(f"{item.title} — {reason_text(item)}", muted=True, indent=True)
        self.show_history()

    def show_history(self) -> None:
        batches = [batch for batch in self.app.service.bulk_revert_batches(self.control())
                   if batch.get("connection_id") == self.connection_id]
        self.line(t("bulk.history"), strong=True)
        if not batches:
            self.line(t("bulk.history.none"), muted=True, indent=True)
            return
        for batch in batches[:10]:
            state = t("bulk.history.undone") if batch.get("undone_by") else (
                t("bulk.history.undo_of") if batch.get("undoes") else "")
            row = tk.Frame(self.list, background=self.theme.colors.surface)
            row.pack(fill="x", pady=(self.theme.px(SPACE_XS), 0), padx=(self.theme.px(SPACE_L), 0))
            tk.Label(row, text=t("bulk.history.line", when=format_timestamp(batch["created_at"]),
                                 count=int(batch.get("changed") or 0), state=state),
                     font=self.theme.font("body"), background=self.theme.colors.surface,
                     foreground=self.theme.colors.text_secondary, anchor="w").pack(side="left")
            if not batch.get("undone_by") and int(batch.get("changed") or 0):
                Button(row, self.theme, t("bulk.undo_batch"), variant="link",
                       command=lambda b=batch["batch_id"]: self.undo(b)).pack(side="left",
                                                                            padx=(self.theme.px(SPACE_S), 0))

    def show(self, *, modal: bool = False) -> "BulkRevertDialog":
        self.present(focus=self.preview_button, modal=modal, size=(self.theme.px(760), self.theme.px(620)))
        return self
