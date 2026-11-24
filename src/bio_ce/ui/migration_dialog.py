# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The one-time v0.5 migration question (owner 2026-11-24; BIO_CE_V05_MODEL.md §5, M15).

How many items wait outside the memories, where the file with all of them goes, and three choices: the inbox and
waiting requests to memories, clear everything, or later. Made in stage V3; shown to users only from the build
with stage V4 (``SHOW_MIGRATION``), and then only while old items are left: the app's start asks
``BIOCEDesktop.offer_migration``.
"""

from __future__ import annotations

from pathlib import Path
import tkinter as tk

from bio_ce import migration
from bio_ce.ui.dialogs import Dialog
from bio_ce.ui.i18n import t
from bio_ce.ui.service_text import say
from bio_ce.ui.theme import SPACE_M, SPACE_S, Theme
from bio_ce.ui.widgets import Button, WrapLabel

SHOW_MIGRATION = True  # stage V3 built it; stage V4 turns it on (owner, M15): BIOCEDesktop.offer_migration


class MigrationDialog(Dialog):
    def __init__(self, app, theme: Theme, *, control, service) -> None:
        super().__init__(app.root, theme, t("migration.title"), resizable=False)
        self.app = app
        self.control = control
        self.service = service
        self.folder = migration.default_export_folder()
        self.outcome = None
        c = theme.colors
        counts = service.migration_counts(control)
        self.counts = counts
        tk.Label(self.content, text=t("migration.title"), font=theme.font("title"), background=c.surface,
                 foreground=c.text, anchor="w").pack(fill="x")
        self.summary = WrapLabel(self.content, t("migration.counts", inbox=counts["inbox"], reviews=counts["reviews"],
                                                 proposals=counts["proposals"], candidates=counts["candidates"]),
                                 font=theme.font("body_strong"), foreground=c.text)
        self.summary.pack(fill="x", pady=(theme.px(SPACE_S), 0))
        for key in ("migration.point_memories", "migration.point_not", "migration.point_file", "migration.point_undo"):
            WrapLabel(self.content, "• " + t(key), font=theme.font("body"),
                      foreground=c.text_secondary).pack(fill="x", pady=(theme.px(SPACE_S), 0))
        row = tk.Frame(self.content, background=c.surface)
        row.pack(fill="x", pady=(theme.px(SPACE_M), 0))
        self.folder_label = WrapLabel(row, t("migration.folder", folder=str(self.folder)), font=theme.font("caption"),
                                      foreground=c.text_muted)
        self.folder_label.pack(side="left", fill="x", expand=True)
        Button(row, theme, t("migration.choose_folder"), variant="link", command=self.choose_folder).pack(side="right")
        self.result_label = WrapLabel(self.content, "", font=theme.font("body_strong"), foreground=c.text)
        self.result_label.pack(fill="x", pady=(theme.px(SPACE_S), 0))
        self.later_button = self.add_button(t("migration.later"), self.cancel)
        self.clear_button = self.add_button(t("migration.clear_all"), self.clear_all)
        self.memories_button = self.add_button(t("migration.to_memories"), self.to_memories, variant="primary")

    def choose_folder(self) -> None:
        chosen = self.app.ask_folder(title=t("migration.choose_folder"), initialdir=str(self.folder))
        if chosen:
            self.folder = Path(chosen)
            self.folder_label.configure(text=t("migration.folder", folder=str(self.folder)))

    def to_memories(self) -> None:
        self._run(self.service.migrate_to_memories)

    def clear_all(self) -> None:
        if not self.app.confirm(title=t("migration.clear_title"), message=t("migration.clear_message"),
                                points=(t("migration.point_file"), t("migration.clear_point_restore"))):
            return
        self._run(self.service.migrate_clear_all)

    def _run(self, action) -> None:
        try:
            self.outcome = action(self.control, self.folder)
        except Exception as error:  # noqa: BLE001 - said, not raised; nothing after the failing step ran
            self.result_label.configure(text=say(error) or str(error))
            return
        self.result_label.configure(text=t("migration.done", made=len(self.outcome.made),
                                           skipped=len(self.outcome.not_applied),
                                           file=str(self.outcome.export_path)))
        for button in (self.memories_button, self.clear_button):
            button.set_enabled(False)
        self.later_button.set_text(t("common.close"))
