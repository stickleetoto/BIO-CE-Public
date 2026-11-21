# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The "To check" tab: reviews, candidates found in conversations, cleanup suggestions, and the inbox in one place
(design ``BIO_CE_V045_REVIEW_TAB_DESIGN.md``, plan A approved by the owner on 2026-11-21).

One scrolling list in sections, most urgent first:

1. **Memory changes**: what an AI tool asks to change or retract in an existing memory (review queue);
2. **New memories to check**: what an AI tool guessed (review queue, kind ``create``);
3. **Found in conversations**: capture candidate cards (R2 §7.3a);
4. **Cleanup suggestions**: merge, promote, and update suggestions;
5. **Inbox**: memories not sorted yet, folded (the least urgent), with "Show the whole inbox" for the card view.

Chips above filter by section. Every card keeps its own buttons and meaning; nothing here decides anything new.
Memory changes, retractions, and capture candidates have no "all at once" (R2 §7.4, D19, D20). The tab's number is
everything here except the folded inbox, whose number stands apart (owner 2026-11-21).
"""

from __future__ import annotations

import tkinter as tk

from bio_ce.ui.format import preview
from bio_ce.ui.hub.data import INBOX, REVIEWS, SUGGESTIONS, HubItem
from bio_ce.ui.hub.reviews import ReviewsView
from bio_ce.ui.hub.suggestions import SuggestionsView
from bio_ce.ui.i18n import t
from bio_ce.ui.theme import SPACE_M, SPACE_S, SPACE_XS, SPACE_XXS
from bio_ce.ui.widgets import Button, Disclosure, EmptyState, FlowFrame, ScrollFrame, WrapLabel

ALL, CHANGE, NEW, CAPTURE, SUGGEST = "all", "change", "new", "capture", "suggest"
FILTERS = (ALL, CHANGE, NEW, CAPTURE, SUGGEST)  # the inbox chip shows the inbox's own card view (state INBOX)
INBOX_ROWS = 10  # the folded inbox lists this many; the rest in the inbox's card view


def is_new(item: HubItem) -> bool:
    """A review that adds a memory (an AI tool's guess) rather than changing or retracting one."""
    return getattr(item.record, "kind", "") == "create"


def check_counts(data, space_filter: str) -> dict[str, int]:
    """How many of each section wait; ``total`` is everything but the inbox (the tab's and the dashboard's number)."""
    reviews = data.items(REVIEWS, space_filter)
    suggestions = data.items(SUGGESTIONS, space_filter)
    counts = {
        CHANGE: sum(1 for item in reviews if not is_new(item)),
        NEW: sum(1 for item in reviews if is_new(item)),
        CAPTURE: sum(1 for item in suggestions if item.key.startswith("capture:")),
        SUGGEST: sum(1 for item in suggestions if not item.key.startswith("capture:")),
        INBOX: len(data.items(INBOX, space_filter)),
    }
    counts[ALL] = counts[CHANGE] + counts[NEW] + counts[CAPTURE] + counts[SUGGEST]
    return counts


class CheckView(tk.Frame):
    def __init__(self, master: tk.Misc, hub) -> None:
        theme, c = hub.theme, hub.colors
        super().__init__(master, background=c.bg)
        self.hub = hub
        self.app = hub.app
        self.theme = theme
        self.colors = c
        self.filter = ALL
        self.counts: dict[str, int] = {key: 0 for key in (*FILTERS, INBOX)}
        self.scroll = ScrollFrame(self, theme)
        body = self.scroll.body
        self.reviews = ReviewsView(body, hub)
        self.suggestions = SuggestionsView(body, hub)
        self.inbox = Disclosure(body, theme, t("hub.check.inbox_section", count=0), hint=t("hub.check.inbox_hint"))
        self.inbox_rows = tk.Frame(self.inbox.body, background=c.bg)
        self.inbox_rows.pack(fill="x")
        self.inbox_all = Button(self.inbox.body, theme, t("hub.check.inbox_all"), variant="link",
                                command=lambda: hub.show_state(INBOX))
        self.inbox_all.pack(anchor="w", pady=(theme.px(SPACE_XS), 0))
        self.inbox_items: list[HubItem] = []
        self.empty = EmptyState(self, theme, icon="check", title=t("hub.check.empty_title"),
                                message=t("hub.check.empty_message"))

    def refresh(self, counts: dict[str, int], query: str = "") -> None:
        self.counts = counts
        wanted = self.filter
        for part in (self.reviews, self.suggestions, self.inbox):
            part.pack_forget()
        show_reviews = wanted in (ALL, CHANGE, NEW)
        show_capture = wanted in (ALL, CAPTURE)
        show_suggest = wanted in (ALL, SUGGEST)
        reviews = self.hub.data.items(REVIEWS, self.hub.space_filter, query) if show_reviews else []
        reviews = [item for item in reviews if wanted == ALL or (wanted == NEW) == is_new(item)]
        self.reviews.refresh(reviews)
        if reviews:
            self.reviews.pack(fill="x")
        shown = self.suggestions.refresh(capture=show_capture, suggest=show_suggest,
                                         keep_tools=wanted == SUGGEST)
        if shown:
            self.suggestions.pack(fill="x")
        inbox = self._inbox(query) if wanted == ALL else []
        if inbox:
            self.inbox.pack(fill="x", pady=(self.theme.px(SPACE_M), 0))
        if reviews or shown or inbox:
            self.empty.pack_forget()
            self.scroll.pack(fill="both", expand=True)
        else:
            self.scroll.pack_forget()
            self.empty.pack(fill="both", expand=True)

    def _inbox(self, query: str) -> list[HubItem]:
        """The folded inbox: its first rows, each with Keep (to memories), Discard, and Open."""
        theme, c = self.theme, self.colors
        for child in self.inbox_rows.winfo_children():
            child.destroy()
        try:
            items = self.hub.data.items(INBOX, self.hub.space_filter, query)
        except Exception:  # noqa: BLE001 - a read must never break the tab
            items = []
        self.inbox_items = items
        self.inbox.set_label(t("hub.check.inbox_section", count=len(items)))
        allowed = self.app.allowed("review").enabled
        for item in items[:INBOX_ROWS]:
            row = tk.Frame(self.inbox_rows, background=c.surface, highlightthickness=1,
                           highlightbackground=c.border)
            row.pack(fill="x", pady=(theme.px(SPACE_XXS), 0))
            text = tk.Frame(row, background=c.surface)
            text.pack(side="left", fill="x", expand=True, padx=theme.px(SPACE_M), pady=theme.px(SPACE_S))
            tk.Label(text, text=preview(item.title, 80), font=theme.font("body_strong"), background=c.surface,
                     foreground=c.text, anchor="w").pack(fill="x")
            WrapLabel(text, preview(item.text, 160), font=theme.font("caption"), foreground=c.text_secondary,
                      background=c.surface).pack(fill="x")
            buttons = tk.Frame(row, background=c.surface)
            buttons.pack(side="right", padx=(0, theme.px(SPACE_M)))
            for label, command in ((t("hub.check.inbox_open"), lambda i=item: self.open_inbox_item(i)),
                                   (t("hub.card.discard"), lambda i=item: self.hub.do.discard([i])),
                                   (t("hub.check.inbox_keep"), lambda i=item: self.hub.do.to_memories(i))):
                button = Button(buttons, theme, label, variant="link", command=command)
                button.pack(side="right", padx=(theme.px(SPACE_S), 0))
                if label != t("hub.check.inbox_open"):
                    button.set_enabled(allowed)
        self.inbox_all.set_text(t("hub.check.inbox_all_count", count=len(items)))
        return items

    def open_inbox_item(self, item: HubItem) -> None:
        self.hub.show_state(INBOX)
        self.hub.open_item(item, force=True)


class CheckChips(FlowFrame):
    """The section chips of the tab, with their numbers; the inbox chip opens the inbox's card view."""

    def __init__(self, master: tk.Misc, hub) -> None:
        theme = hub.theme
        super().__init__(master, gap=theme.px(SPACE_XS), background=hub.colors.bg)
        self.hub = hub
        self.chips: dict[str, Button] = {}
        for key in (*FILTERS, INBOX):
            self.chips[key] = self.add(Button(self, theme, t(f"hub.check.chip.{key}"), variant="chip",
                                              size="compact", command=lambda k=key: hub.show_check(k)))

    def show(self, counts: dict[str, int], selected: str) -> None:
        for key, chip in self.chips.items():
            chip.set_text(f"{t(f'hub.check.chip.{key}')} {counts.get(key, 0):,}")
            chip.set_variant("chip_selected" if key == selected else "chip")
        self.relayout()


__all__ = ["ALL", "CAPTURE", "CHANGE", "CheckChips", "CheckView", "FILTERS", "NEW", "SUGGEST", "check_counts",
           "is_new"]
