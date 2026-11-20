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

from datetime import datetime, timezone
import math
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


def days_left(expires_at: str | None, now: datetime | None = None) -> int | None:
    """Whole days, rounded up, until a candidate is erased (at least 1 while it still waits); None: no date."""
    if not expires_at:
        return None
    try:
        when = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    seconds = (when - (now or datetime.now(timezone.utc))).total_seconds()
    return max(1, math.ceil(seconds / 86_400))


def _days_note(expires_at: str | None) -> str:
    days = days_left(expires_at)
    return "" if days is None else t("capture.card.expires_in", count=days)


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
        self.space_name = space_name
        self.chosen = candidate  # the one the buttons decide (a grouped card: the user may choose another)
        head = tk.Frame(self.body, background=c.surface)
        head.pack(fill="x")
        Pill(head, theme, t("capture.card.found"), "info").pack(side="left")
        self.head_line = tk.Label(head, text="", font=theme.font("caption"),
                                  background=c.surface, foreground=c.text_muted)
        self.head_line.pack(side="left", padx=(theme.px(SPACE_S), 0))
        # A candidate is erased 14 days after it was found (D6): the card says how long is left (owner 2026-11-21).
        self.expires_note = tk.Label(self.body, text="", font=theme.font("caption"), background=c.surface,
                                     foreground=c.text_muted, anchor="w")
        self.expires_note.pack(fill="x")
        # A sentence found in a conversation has no title: say what happens to an empty one (self check 2026-11-21).
        self.title_hint = tk.Label(self.body, text=t("capture.card.title_hint"), font=theme.font("caption"),
                                   background=c.surface, foreground=c.text_muted, anchor="w")
        if not candidate.title:
            self.title_hint.pack(fill="x", pady=(theme.px(SPACE_S), 0))
        self.title_var = tk.StringVar(master=self, value=candidate.title)
        self.title_entry = tk.Entry(self.body, textvariable=self.title_var, font=theme.font("body_strong"),
                                    background=c.surface_alt, foreground=c.text, insertbackground=c.text, relief="flat")
        self.title_entry.pack(fill="x", pady=(theme.px(SPACE_S), 0))
        self.text = TextArea(self.body, theme, font="body")
        self.text.text.configure(height=3)
        self.text.set(candidate.content)
        self.text.pack(fill="x", pady=(theme.px(SPACE_XS), 0))
        self.quote = WrapLabel(self.body, "", font=theme.font("caption"), foreground=c.text_muted)
        # R2 §7.3: the same topic found more than once is this one card. Every one of them is shown in full and the
        # user chooses the text to save; the others are not closed and wait for the next card (owner 2026-11-21).
        members = (candidate, *others)
        self.members = {getattr(member, "candidate_id", 0): member for member in members}
        self.pick = tk.IntVar(master=self, value=getattr(candidate, "candidate_id", 0))
        self.member_rows: dict[int, tk.Frame] = {}
        self.group_note = WrapLabel(self.body, t("capture.card.grouped", count=len(members)) if others else "",
                                    font=theme.font("caption"), foreground=c.text_muted)
        if others:
            self.group_note.pack(fill="x", pady=(theme.px(SPACE_XS), 0))
            for member in members:
                self._member(member)
        self._show_chosen()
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

    def _member(self, member) -> None:
        theme, c = self.theme, self.theme.colors
        row = tk.Frame(self.body, background=c.surface)
        row.pack(fill="x", pady=(theme.px(SPACE_XXS), 0))
        tk.Radiobutton(row, variable=self.pick, value=member.candidate_id, command=self.choose_picked,
                       background=c.surface, activebackground=c.surface, selectcolor=c.surface_alt,
                       highlightthickness=0, borderwidth=0).pack(side="left", anchor="n")
        text = tk.Frame(row, background=c.surface)
        text.pack(side="left", fill="x", expand=True)
        WrapLabel(text, member.content, font=theme.font("caption"), foreground=c.text_secondary).pack(fill="x")
        when = [format_timestamp(member.said_at, empty=""), _days_note(member.expires_at)]
        tk.Label(text, text=" · ".join(part for part in when if part), font=theme.font("caption"),
                 background=c.surface, foreground=c.text_muted, anchor="w").pack(fill="x")
        self.member_rows[member.candidate_id] = row

    def choose_picked(self) -> None:
        self.choose(self.pick.get())

    def choose(self, candidate_id: int) -> None:
        """Put one of the card's candidates in the title and text boxes: the buttons now decide that one."""
        member = self.members.get(candidate_id)
        if member is None:
            return
        self.pick.set(candidate_id)
        self.chosen = member
        self.title_var.set(member.title)
        self.text.set(member.content)
        self._show_chosen()

    def _show_chosen(self) -> None:
        chosen, theme = self.chosen, self.theme
        # The rule that found it (R1 … R9) is an internal value: not shown (leak scan 2026-11-21).
        where = [_host(chosen.host), format_timestamp(chosen.said_at, empty=""), self.space_name]
        self.head_line.configure(text=" · ".join(part for part in where if part))
        self.expires_note.configure(text=_days_note(getattr(chosen, "expires_at", None)))
        if not self.expires_note.cget("text"):
            self.expires_note.pack_forget()
        if chosen.title:
            self.title_hint.pack_forget()
        elif not self.title_hint.winfo_manager():
            self.title_hint.pack(fill="x", pady=(theme.px(SPACE_S), 0), before=self.title_entry)
        self.quote.configure(text=t("capture.card.quote", quote=short(chosen.quote, 200)) if chosen.quote else "")
        if chosen.quote and not self.quote.winfo_manager():
            self.quote.pack(fill="x", pady=(theme.px(SPACE_XS), 0), after=self.text)
        elif not chosen.quote:
            self.quote.pack_forget()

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


__all__ = ["BUTTON_KEYS", "CaptureCard", "days_left"]
