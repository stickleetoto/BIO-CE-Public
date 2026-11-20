# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The comparison preview window for the owner's evaluation (design R2 §5.7; engine: ``capture/preview.py``).

    python -m bio_ce.capture.preview --since 2026-12-02

One conversation at a time (chosen by its number and dates), three columns: A (rules), A9 (short replies to the
AI), C (what the Stop hook spike saved). Each item has "Useful" and "Noise". Save writes the counts only to
``<BIO CE data>/runtime/capture-eval.json``. Nothing else is written; the conversations are read, never changed.
"""

from __future__ import annotations

from pathlib import Path
import tkinter as tk
from tkinter import ttk

from bio_ce.capture.preview import A, A9, C, LISTS, Conversation, tally, write_tally
from bio_ce.ui.i18n import t
from bio_ce.ui.theme import SPACE_M, SPACE_S, SPACE_XS, Theme
from bio_ce.ui.widgets import Button, ScrollFrame, WrapLabel

HEADINGS = {A: "capture.preview.list_a", A9: "capture.preview.list_a9", C: "capture.preview.list_c"}


class CapturePreview(tk.Frame):
    def __init__(self, master: tk.Misc, theme: Theme, conversations: list[Conversation], *, save_to: Path) -> None:
        c = theme.colors
        super().__init__(master, background=c.bg)
        self.theme = theme
        self.conversations = conversations
        self.save_to = save_to
        self.marks: dict[tuple[str, str, int], str] = {}
        self.buttons: dict[tuple[str, str, int, str], Button] = {}
        top = tk.Frame(self, background=c.bg)
        top.pack(fill="x", padx=theme.px(SPACE_M), pady=theme.px(SPACE_S))
        self.choice = tk.StringVar(master=self)
        labels = [self._label(conversation) for conversation in conversations]
        self.picker = ttk.Combobox(top, textvariable=self.choice, values=labels, state="readonly", width=48)
        self.picker.pack(side="left")
        self.picker.bind("<<ComboboxSelected>>", lambda _e: self.show(self.picker.current()))
        self.summary = tk.Label(top, text="", background=c.bg, foreground=c.text_secondary, font=theme.font("caption"))
        self.summary.pack(side="left", padx=theme.px(SPACE_M))
        Button(top, theme, t("capture.preview.save"), variant="primary", command=self.save).pack(side="right")
        self.columns = tk.Frame(self, background=c.bg)
        self.columns.pack(fill="both", expand=True, padx=theme.px(SPACE_M))
        if conversations:
            self.picker.current(0)
            self.show(0)
        else:
            WrapLabel(self.columns, t("capture.preview.empty"), foreground=c.text_secondary).pack(fill="x")
        self._update_summary()

    @staticmethod
    def _label(conversation: Conversation) -> str:
        return t("capture.preview.conversation", number=conversation.label, first=conversation.first[:16],
                 count=len(conversation.items))

    def show(self, index: int) -> None:
        theme, c = self.theme, self.theme.colors
        for child in self.columns.winfo_children():
            child.destroy()
        conversation = self.conversations[index]
        for column, name in enumerate(LISTS):
            frame = tk.Frame(self.columns, background=c.bg)
            frame.grid(row=0, column=column, sticky="nsew", padx=(0, theme.px(SPACE_S)))
            self.columns.columnconfigure(column, weight=1, uniform="lists")
            items = [item for item in conversation.items if item.list_name == name]
            tk.Label(frame, text=f"{t(HEADINGS[name])} · {len(items)}", font=theme.font("body_strong"),
                     background=c.bg, foreground=c.text, anchor="w").pack(fill="x")
            scroll = ScrollFrame(frame, theme)
            scroll.pack(fill="both", expand=True)
            for position, item in enumerate(items):
                row = tk.Frame(scroll.body, background=c.surface, highlightthickness=1, highlightbackground=c.border)
                row.pack(fill="x", pady=(0, theme.px(SPACE_XS)))
                WrapLabel(row, f"[{item.rule_id}] {item.text}", font=theme.font("caption"), foreground=c.text,
                          background=c.surface).pack(fill="x", padx=theme.px(SPACE_S), pady=theme.px(SPACE_XS))
                buttons = tk.Frame(row, background=c.surface)
                buttons.pack(fill="x", padx=theme.px(SPACE_S), pady=(0, theme.px(SPACE_XS)))
                key = (conversation.label, name, position)
                for mark in ("useful", "noise"):
                    button = Button(buttons, theme, t(f"capture.preview.{mark}"), variant="chip", size="compact",
                                    command=lambda k=key, m=mark: self.mark(k, m))
                    button.pack(side="left", padx=(0, theme.px(SPACE_XS)))
                    self.buttons[(*key, mark)] = button
                self._paint(key)

    def mark(self, key: tuple[str, str, int], mark: str) -> None:
        if self.marks.get(key) == mark:
            del self.marks[key]  # a second press takes the mark back
        else:
            self.marks[key] = mark
        self._paint(key)
        self._update_summary()

    def _paint(self, key) -> None:
        for mark in ("useful", "noise"):
            button = self.buttons.get((*key, mark))
            if button is not None:
                button.set_variant("primary" if self.marks.get(key) == mark else "chip")

    def _update_summary(self) -> None:
        total = sum(len(conversation.items) for conversation in self.conversations)
        self.summary.configure(text=t("capture.preview.marked", marked=len(self.marks), total=total))

    def save(self) -> Path:
        return write_tally(self.save_to, tally(self.marks, self.conversations))


__all__ = ["CapturePreview"]
