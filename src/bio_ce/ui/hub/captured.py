# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The card of a candidate found in a conversation (design R2 §7.3a B, owner Q1-Q5 of 2026-11-20).

The user judges here (``judged_by`` = ``user``): **Already there · Update this memory · Save as new**. The card
carries the similar memories ``capture.judge.card_view`` found (at most five, same space, memories and inbox): the
top one open with "A similar memory exists" when it reaches the related line, the others folded behind "n more".
The radio beside each says which memory "Already there" and "Update this memory" mean; the top one is chosen at
first. Title and text can be edited before saving. The card writes nothing: it hands a ``Judgement`` to
``on_judge`` (stage C4 saves it, with its ``judged_by``, and records the candidate's status).

A candidate the quick check found already there (``CardView.needs_card`` false) gets no card.

The "Found in conversations" section of the Suggestions tab lists these cards once stage C4 keeps candidates.
"""

from __future__ import annotations

from typing import Callable
import tkinter as tk

from bio_ce.capture.judge import NEW, USER, CardView, Judgement
from bio_ce.capture.match import EXISTS, UPDATE
from bio_ce.ui.format import format_timestamp, host_name, preview as short
from bio_ce.ui.i18n import t
from bio_ce.ui.theme import SPACE_L, SPACE_M, SPACE_S, SPACE_XS, SPACE_XXS
from bio_ce.ui.widgets import Button, Card, Pill, TextArea, WrapLabel

BUTTON_KEYS = {EXISTS: "capture.card.exists", UPDATE: "capture.card.update", NEW: "capture.card.new"}
# The hosts a candidate is stored with (R2 §11.1) and the names every screen uses for them.
_HOSTS = {"claude-code": "claude", "claude": "claude", "codex": "codex"}


def _host(stored: str) -> str:
    """The host as screens name it; a pasted conversation by its label; anything else is not shown."""
    if stored == "web-paste":
        return t("capture.card.web_paste")
    known = _HOSTS.get(stored)
    if known is None:
        return ""
    name = host_name(known)
    return name if name != known else ""


class CaptureCard(Card):
    def __init__(self, master: tk.Misc, theme, candidate, view: CardView, *, space_name: str,
                 on_judge: Callable[[Judgement], None], others=()) -> None:
        super().__init__(master, theme, padding=SPACE_L)
        c = theme.colors
        self.theme = theme
        self.candidate = candidate
        self.view = view
        self.on_judge = on_judge
        self.rows: dict[str, tk.Frame] = {}
        head = tk.Frame(self.body, background=c.surface)
        head.pack(fill="x")
        Pill(head, theme, t("capture.card.found"), "info").pack(side="left")
        # The rule that found it (R1 … R9) is an internal value: not shown (leak scan 2026-11-21).
        where = [_host(candidate.host), format_timestamp(candidate.said_at, empty=""), space_name]
        self.head_line = tk.Label(head, text=" · ".join(part for part in where if part), font=theme.font("caption"),
                                  background=c.surface, foreground=c.text_muted)
        self.head_line.pack(side="left", padx=(theme.px(SPACE_S), 0))
        # A sentence found in a conversation has no title: say what happens to an empty one (self check 2026-11-21).
        self.title_hint = tk.Label(self.body, text=t("capture.card.title_hint"), font=theme.font("caption"),
                                   background=c.surface, foreground=c.text_muted, anchor="w")
        if not candidate.title:
            self.title_hint.pack(fill="x", pady=(theme.px(SPACE_S), 0))
        self.title_var = tk.StringVar(master=self, value=candidate.title)
        tk.Entry(self.body, textvariable=self.title_var, font=theme.font("body_strong"), background=c.surface_alt,
                 foreground=c.text, insertbackground=c.text, relief="flat").pack(fill="x", pady=(theme.px(SPACE_S), 0))
        self.text = TextArea(self.body, theme, font="body")
        self.text.text.configure(height=3)
        self.text.set(candidate.content)
        self.text.pack(fill="x", pady=(theme.px(SPACE_XS), 0))
        if candidate.quote:
            WrapLabel(self.body, t("capture.card.quote", quote=short(candidate.quote, 200)), font=theme.font("caption"),
                      foreground=c.text_muted).pack(fill="x", pady=(theme.px(SPACE_XS), 0))
        # R2 §7.3: the same topic found more than once is this one card; deciding it decides them all.
        self.group_note = WrapLabel(self.body, t("capture.card.grouped", count=len(others)) if others else "",
                                    font=theme.font("caption"), foreground=c.text_muted)
        if others:
            self.group_note.pack(fill="x", pady=(theme.px(SPACE_XS), 0))
            for other in others:
                WrapLabel(self.body, "· " + short(other.content, 120), font=theme.font("caption"),
                          foreground=c.text_muted).pack(fill="x")
        self.target = tk.StringVar(master=self, value=view.similar[0].memory_id if view.similar else "")
        self._similar(view)
        buttons = tk.Frame(self.body, background=c.surface)
        buttons.pack(fill="x", pady=(theme.px(SPACE_M), 0))
        self.buttons: dict[str, Button] = {}
        for kind in (EXISTS, UPDATE, NEW):
            main = kind == view.main or (kind == NEW and view.main not in (UPDATE, NEW))
            button = Button(buttons, theme, t(BUTTON_KEYS[kind]), variant="primary" if main else "secondary",
                            command=lambda k=kind: self.judge(k))
            button.pack(side="left", padx=(0 if kind == EXISTS else theme.px(SPACE_S), 0))
            self.buttons[kind] = button
        if not view.similar:
            self.buttons[EXISTS].set_enabled(False)
            self.buttons[UPDATE].set_enabled(False)

    def _similar(self, view: CardView) -> None:
        theme, c = self.theme, self.theme.colors
        if not view.similar:
            WrapLabel(self.body, t("capture.card.no_similar"), font=theme.font("caption"),
                      foreground=c.text_muted).pack(fill="x", pady=(theme.px(SPACE_S), 0))
            self.band = None
            self.folded = tk.Frame(self.body, background=c.surface)
            self.more = None
            return
        box = tk.Frame(self.body, background=c.surface)
        box.pack(fill="x", pady=(theme.px(SPACE_S), 0))
        open_part = view.similar[:1] if view.expanded else ()
        rest = view.similar[1:] if view.expanded else view.similar
        self.band = None
        if open_part:
            fill = c.warning_bg if view.maybe_different else c.info_bg
            self.band = tk.Frame(box, background=fill)
            self.band.pack(fill="x")
            tk.Label(self.band, text=t("capture.card.similar_exists"), font=theme.font("caption_strong"),
                     background=fill, foreground=c.text, anchor="w").pack(
                fill="x", padx=theme.px(SPACE_S), pady=(theme.px(SPACE_XS), 0))
            if view.maybe_different:
                WrapLabel(self.band, t("capture.card.maybe_different"), font=theme.font("caption"),
                          foreground=c.warning, background=fill).pack(fill="x", padx=theme.px(SPACE_S))
            self._row(self.band, open_part[0], fill)
        self.folded = tk.Frame(box, background=c.surface)
        for item in rest:
            self._row(self.folded, item, c.surface)
        self.more = None
        if rest:
            key = "capture.card.more_similar" if open_part else "capture.card.show_similar"
            self.more = Button(box, theme, t(key, count=len(rest)), icon="chevron_right", variant="link",
                               command=self.toggle_more)
            self.more.pack(anchor="w", pady=(theme.px(SPACE_XXS), 0))

    def _row(self, master: tk.Misc, item, fill: str) -> None:
        theme, c = self.theme, self.theme.colors
        row = tk.Frame(master, background=fill)
        row.pack(fill="x", padx=theme.px(SPACE_S), pady=(theme.px(SPACE_XXS), theme.px(SPACE_XS)))
        tk.Radiobutton(row, variable=self.target, value=item.memory_id, background=fill, activebackground=fill,
                       selectcolor=c.surface_alt, highlightthickness=0, borderwidth=0).pack(side="left", anchor="n")
        text = tk.Frame(row, background=fill)
        text.pack(side="left", fill="x", expand=True)
        tk.Label(text, text=short(item.title, 60), font=theme.font("body_strong"), background=fill,
                 foreground=c.text, anchor="w").pack(fill="x")
        WrapLabel(text, short(item.content, 200), font=theme.font("caption"), foreground=c.text_secondary,
                  background=fill).pack(fill="x")
        note = t("capture.card.overlap", percent=round(item.overlap * 100))
        if item.inbox:
            note += " · " + t("capture.card.in_inbox")
        tk.Label(text, text=note, font=theme.font("caption"), background=fill, foreground=c.text_muted,
                 anchor="w").pack(fill="x")
        self.rows[item.memory_id] = row

    def toggle_more(self) -> bool:
        """Show or fold the other similar memories; returns whether they are shown now."""
        shown = bool(self.folded.winfo_manager())
        if shown:
            self.folded.pack_forget()
        else:
            self.folded.pack(fill="x", before=self.more)
        if self.more is not None and self.more.icon_label is not None:
            self.more.icon_label.configure(text=self.theme.icon("chevron_right" if shown else "chevron_down"))
        return not shown

    def judge(self, kind: str) -> Judgement | None:
        target = next((item for item in self.view.similar if item.memory_id == self.target.get()), None)
        if kind != NEW and target is None:
            return None
        if kind == EXISTS:
            judgement = Judgement(EXISTS, USER, target.memory_id, target.revision_id, target.inbox)
        else:
            on = target if kind == UPDATE else None
            judgement = Judgement(kind, USER, on.memory_id if on else None, on.revision_id if on else None,
                                  bool(on and on.inbox), title=self.title_var.get().strip(),
                                  content=self.text.get().strip())
        self.on_judge(judgement)
        return judgement


__all__ = ["BUTTON_KEYS", "CaptureCard"]
