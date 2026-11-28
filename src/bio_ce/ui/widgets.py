# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Reusable widgets built on plain Tk so every state can follow the theme.

All interactive widgets are keyboard accessible: they take focus with Tab,
show a visible focus ring, and activate with Enter or Space.
"""

from __future__ import annotations

from typing import Callable, Iterable
import re
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

from bio_ce.ui.i18n import t
from bio_ce.ui.theme import (
    ACCENT_BAR,
    BUTTON_SIZES,
    READING_MAX_WIDTH,
    SPACE_L,
    SPACE_M,
    SPACE_S,
    SPACE_XL,
    SPACE_XS,
    SPACE_XXL,
    SPACE_XXS,
    Theme,
)


Command = Callable[[], object] | None


def later(widget: tk.Misc, callback: Callable[[], object], ms: int | None = None) -> str:
    """``widget.after(ms, callback)``, or ``widget.after_idle(callback)`` without ``ms``, that never outlives the widget.

    tkinter deletes a widget's callback commands when the widget is destroyed, but Tcl keeps the timer. It then fails
    with 'invalid command name "…"' in the background, and Tcl writes that to its stderr (D-114, 2026-11-25: under
    pytest that handle had become a test database). Whatever is still pending when the widget goes is cancelled."""
    pending: set[str] = widget.__dict__.setdefault("_later_pending", set())
    if "_later_bound" not in widget.__dict__:
        widget._later_bound = widget.bind("<Destroy>", lambda event: _cancel_later(widget, event), add="+")
    ident = ""

    def run() -> None:
        pending.discard(ident)
        callback()

    ident = widget.after_idle(run) if ms is None else widget.after(ms, run)
    pending.add(ident)
    return ident


def _cancel_later(widget: tk.Misc, event) -> None:
    if event.widget is not widget:
        return  # a window's own bindings also get the <Destroy> of everything inside it
    pending: set[str] = widget.__dict__.get("_later_pending", set())
    for ident in list(pending):
        try:
            widget.tk.call("after", "cancel", ident)
        except tk.TclError:
            pass
    pending.clear()


def pointer_inside(widget: tk.Misc) -> bool:
    try:
        x, y = widget.winfo_pointerxy()
        current = widget.winfo_containing(x, y)
    except (KeyError, tk.TclError):
        return False
    while current is not None:
        if current is widget:
            return True
        current = current.master
    return False


def surface_of(widget: tk.Misc) -> str:
    try:
        return str(widget.cget("background"))
    except tk.TclError:
        return "#000000"


def copy_to_clipboard(widget: tk.Misc, text: str) -> None:
    widget.clipboard_clear()
    widget.clipboard_append(text)


class Tooltip:
    """Small delayed hint shown when the pointer rests on a widget."""

    def __init__(self, widget: tk.Misc, theme: Theme, text: str) -> None:
        self.widget = widget
        self.theme = theme
        self.text = text
        self._after: str | None = None
        self._window: tk.Toplevel | None = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")
        widget.bind("<Destroy>", self._hide, add="+")

    def _schedule(self, _event=None) -> None:
        self._cancel()
        if self.text:
            self._after = later(self.widget, self._show, 550)

    def _cancel(self) -> None:
        if self._after is not None:
            try:
                self.widget.after_cancel(self._after)
            except tk.TclError:
                pass
            self._after = None

    def _show(self) -> None:
        self._after = None
        if self._window is not None or not self.widget.winfo_ismapped():
            return
        c = self.theme.colors
        window = tk.Toplevel(self.widget)
        window.wm_overrideredirect(True)
        window.configure(background=c.border_strong)
        tk.Label(
            window,
            text=self.text,
            background=c.surface_alt,
            foreground=c.text,
            font=self.theme.font("caption"),
            padx=self.theme.px(SPACE_S),
            pady=self.theme.px(SPACE_XS),
        ).pack(padx=1, pady=1)
        x = self.widget.winfo_rootx()
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + self.theme.px(SPACE_XS)
        window.wm_geometry(f"+{x}+{y}")
        self._window = window

    def _hide(self, _event=None) -> None:
        self._cancel()
        if self._window is not None:
            try:
                self._window.destroy()
            except tk.TclError:
                pass
            self._window = None


class Button(tk.Frame):
    """Flat button with hover, pressed, disabled, and keyboard focus states.

    Variants: ``primary``, ``secondary``, ``subtle``, ``danger``,
    ``danger_subtle``, ``link``, and the roles of POLISH §2.2: ``tab`` / ``tab_selected`` (words, underlined when
    chosen) and ``chip`` / ``chip_selected`` (a light pill).
    """

    def __init__(
        self,
        master: tk.Misc,
        theme: Theme,
        text: str = "",
        *,
        command: Command = None,
        icon: str | None = None,
        variant: str = "secondary",
        tooltip: str | None = None,
        size: str = "regular",
        anchor: str = "center",
    ) -> None:
        padx, pady, font = BUTTON_SIZES[size]  # the token table only (rc3): no size written per screen
        self.theme = theme
        self._surface = surface_of(master)
        super().__init__(
            master,
            background=self._surface,
            highlightthickness=theme.px(SPACE_XXS),
            highlightbackground=self._surface,
            highlightcolor=theme.colors.focus,
            takefocus=1,
            cursor="hand2" if variant == "link" else "",
        )
        self.command = command
        self.variant = variant
        self._font = font
        self._underline: tk.Frame | None = None
        self._state = "normal"
        self._hover = False
        self._pressed = False
        self.body = tk.Frame(self, background=self._surface)
        self.body.pack(fill="both", expand=True, padx=1, pady=1)
        inner = tk.Frame(self.body, background=self._surface)
        inner.pack(expand=True, anchor=anchor, padx=theme.px(padx if variant != "link" else SPACE_XXS),
                   pady=theme.px(pady))
        self._inner = inner
        self.icon_label: tk.Label | None = None
        glyph = theme.icon(icon) if icon else ""
        if glyph:
            self.icon_label = tk.Label(inner, text=glyph, font=theme.icon_font("small"), borderwidth=0)
            self.icon_label.pack(side="left", padx=(0, theme.px(SPACE_S) if text else 0))
        self.label = tk.Label(inner, text=text, font=theme.font(font), borderwidth=0)
        if text:
            self.label.pack(side="left")
        parts = [self, self.body, inner, self.label] + ([self.icon_label] if self.icon_label else [])
        for part in parts:
            part.bind("<Enter>", self._on_enter, add="+")
            part.bind("<Leave>", self._on_leave, add="+")
            part.bind("<ButtonPress-1>", self._on_press, add="+")
            part.bind("<ButtonRelease-1>", self._on_release, add="+")
        for key in ("<Return>", "<KP_Enter>", "<space>"):
            self.bind(key, self._on_key)
        if tooltip:
            Tooltip(self, theme, tooltip)
        self._paint()

    @property
    def text(self) -> str:
        return str(self.label.cget("text"))

    def set_text(self, text: str) -> None:
        self.label.configure(text=text)
        if text and not self.label.winfo_manager():
            self.label.pack(side="left")

    def set_command(self, command: Command) -> None:
        self.command = command

    def set_variant(self, variant: str) -> None:
        self.variant = variant
        self._paint()

    def set_enabled(self, enabled: bool) -> None:
        self._state = "normal" if enabled else "disabled"
        self.configure(takefocus=1 if enabled else 0)
        self._hover = self._hover and enabled
        self._paint()

    @property
    def enabled(self) -> bool:
        return self._state == "normal"

    def invoke(self) -> object:
        if self._state != "normal" or self.command is None:
            return None
        return self.command()

    def _palette(self) -> tuple[str, str, str]:
        """Return (fill, foreground, border) for the current state."""
        c = self.theme.colors
        surface = self._surface
        if self._state == "disabled":
            if self.variant in {"subtle", "link"}:
                return surface, c.text_disabled, surface
            return c.surface_alt, c.text_disabled, c.border
        hot = self._pressed or self._hover
        if self.variant == "primary":
            fill = c.accent_pressed if self._pressed else c.accent_hover if self._hover else c.accent
            return fill, c.on_accent, fill
        if self.variant == "danger":
            fill = c.danger_solid_pressed if self._pressed else c.danger_solid_hover if self._hover else c.danger_solid
            return fill, c.on_accent, fill
        if self.variant == "danger_subtle":
            fill = c.danger_bg if hot else c.surface_alt
            return fill, c.danger, c.danger if hot else c.border_strong
        if self.variant == "subtle":
            fill = c.surface_active if self._pressed else c.surface_hover if self._hover else surface
            return fill, c.text, fill
        if self.variant == "link":
            return surface, c.text if hot else c.accent_text, surface
        # Roles that looked like buttons in rc1 (POLISH §2.2): a tab is words with an underline when chosen, a chip a
        # light pill. Only the main action of an area stays a filled blue button.
        if self.variant in ("tab", "tab_selected"):
            return surface, c.text if (hot or self.variant == "tab_selected") else c.text_secondary, surface
        if self.variant == "chip":
            fill = c.surface_hover if hot else surface
            return fill, c.text if hot else c.text_secondary, fill
        if self.variant == "chip_selected":
            return c.selection, c.accent_text, c.chip_border
        fill = c.surface_active if self._pressed else c.surface_hover if self._hover else c.surface_alt
        return fill, c.text, c.border_strong

    def _paint(self) -> None:
        fill, foreground, border = self._palette()
        self.body.configure(background=fill)
        self._inner.configure(background=fill)
        self.configure(background=border)
        self.label.configure(background=fill, foreground=foreground)
        if self.icon_label is not None:
            self.icon_label.configure(background=fill, foreground=foreground)
        tab = self.variant in ("tab", "tab_selected")
        if tab and self._underline is None:
            self._underline = tk.Frame(self.body, height=self.theme.px(SPACE_XXS))
            self._underline.pack(side="bottom", fill="x", before=self._inner)
        if self._underline is not None:
            chosen = self.variant == "tab_selected"
            self._underline.configure(background=self.theme.colors.accent if chosen else fill)
            if not tab:
                self._underline.pack_forget()
                self._underline = None
            self.label.configure(font=self.theme.font("body_strong" if chosen else self._font))

    def _on_enter(self, _event=None) -> None:
        if self._state == "normal" and not self._hover:
            self._hover = True
            self._paint()

    def _on_leave(self, _event=None) -> None:
        if self._hover and not pointer_inside(self):
            self._hover = False
            self._pressed = False
            self._paint()

    def _on_press(self, _event=None) -> None:
        if self._state == "normal":
            self._pressed = True
            self._paint()

    def _on_release(self, _event=None) -> None:
        was_pressed = self._pressed
        self._pressed = False
        self._paint()
        if was_pressed and pointer_inside(self):
            self.invoke()

    def _on_key(self, _event=None) -> str:
        self.invoke()
        return "break"


class IconButton(Button):
    """Square, icon-only subtle button; always carries a tooltip label."""

    def __init__(self, master: tk.Misc, theme: Theme, icon: str, tooltip: str, *, command: Command = None) -> None:
        super().__init__(master, theme, "" if theme.has_icons else tooltip, icon=icon, variant="subtle",
                         command=command, tooltip=tooltip, size="icon")


class NavItem(tk.Frame):
    """Sidebar navigation entry with a selection indicator."""

    def __init__(self, master: tk.Misc, theme: Theme, text: str, icon: str, command: Command, *, shortcut: str = "") -> None:
        c = theme.colors
        self.theme = theme
        self._surface = surface_of(master)
        super().__init__(master, background=self._surface, highlightthickness=theme.px(SPACE_XXS),
                         highlightbackground=self._surface, highlightcolor=c.focus, takefocus=1)
        self.text = text
        self.command = command
        self.selected = False
        self._hover = False
        self.row = tk.Frame(self, background=self._surface)
        self.row.pack(fill="x")
        self.indicator = tk.Frame(self.row, width=theme.px(ACCENT_BAR), background=self._surface)
        self.indicator.pack(side="left", fill="y", pady=theme.px(SPACE_S))
        self.icon_label = tk.Label(self.row, text=theme.icon(icon), font=theme.icon_font("normal"),
                                   width=2, borderwidth=0)
        self.icon_label.pack(side="left", padx=(theme.px(SPACE_S), theme.px(SPACE_XS)), pady=theme.px(SPACE_S))
        self.label = tk.Label(self.row, text=text, font=theme.font("body"), anchor="w", borderwidth=0)
        self.label.pack(side="left", fill="x", expand=True, padx=(theme.px(SPACE_S), theme.px(SPACE_S)))
        # A count of things waiting for the user (for example review items); hidden at 0.
        self.badge = tk.Label(self.row, text="", font=theme.font("caption_strong"), borderwidth=0,
                              background=c.warning, foreground=c.bg, padx=theme.px(SPACE_S))
        self.badge_count = 0
        self.alert = False
        self._compact = False
        Tooltip(self, theme, f"{text} ({shortcut})" if shortcut else text)
        for part in (self, self.row, self.indicator, self.icon_label, self.label, self.badge):
            part.bind("<Enter>", self._on_enter, add="+")
            part.bind("<Leave>", self._on_leave, add="+")
            part.bind("<ButtonRelease-1>", self._on_click, add="+")
        for key in ("<Return>", "<KP_Enter>", "<space>"):
            self.bind(key, self._on_key)
        self._paint()

    def set_selected(self, selected: bool) -> None:
        self.selected = selected
        self._paint()

    def set_badge(self, count: int) -> None:
        self.badge_count = max(0, int(count))
        self.alert = False
        if self.badge_count:
            self.badge.configure(text=str(self.badge_count) if self.badge_count < 100 else "99+")
        self._show_badge()

    def set_alert(self, alert: bool) -> None:
        """A "!" instead of a number: something needs attention, not a count of things to decide (v0.4.4 §2.1)."""
        self.alert = bool(alert)
        self.badge_count = 1 if self.alert else 0
        if self.alert:
            self.badge.configure(text="!")
        self._show_badge()

    def set_compact(self, compact: bool) -> None:
        self._compact = compact
        if compact:
            self.label.pack_forget()
        elif not self.label.winfo_manager():
            self.label.pack(side="left", fill="x", expand=True, padx=(self.theme.px(SPACE_S), self.theme.px(SPACE_S)))
        self._show_badge()

    def _show_badge(self) -> None:
        """Beside the text, or on the icon's corner in the narrow sidebar (beside the icon it would be cut off)."""
        self.badge.pack_forget()
        self.badge.place_forget()
        if not self.badge_count:
            return
        if self._compact:
            self.badge.place(in_=self.row, relx=1.0, x=-self.theme.px(SPACE_XXS), y=self.theme.px(SPACE_XXS), anchor="ne")
            self.badge.lift()
        else:
            # Packed before the text so the count keeps its width and a long text shortens instead.
            self.badge.pack(side="right", padx=(0, self.theme.px(SPACE_M)), pady=self.theme.px(SPACE_S),
                            before=self.label if self.label.winfo_manager() else None)

    def _paint(self) -> None:
        c = self.theme.colors
        fill = c.surface_active if self.selected else c.surface_hover if self._hover else self._surface
        for part in (self.row, self.icon_label, self.label):
            part.configure(background=fill)
        self.indicator.configure(background=c.accent_text if self.selected else fill)
        self.icon_label.configure(foreground=c.text if self.selected else c.text_secondary)
        self.label.configure(
            foreground=c.text if self.selected else c.text_secondary,
            font=self.theme.font("body_strong" if self.selected else "body"),
        )

    def _on_enter(self, _event=None) -> None:
        self._hover = True
        self._paint()

    def _on_leave(self, _event=None) -> None:
        if not pointer_inside(self):
            self._hover = False
            self._paint()

    def _on_click(self, _event=None) -> None:
        if pointer_inside(self) and self.command is not None:
            self.command()

    def _on_key(self, _event=None) -> str:
        if self.command is not None:
            self.command()
        return "break"


class RowButton(tk.Frame):
    """Focusable list row; place labels in ``row.body`` and call ``track(widget)``."""

    def __init__(self, master: tk.Misc, theme: Theme, command: Command) -> None:
        self.theme = theme
        self._surface = surface_of(master)
        super().__init__(master, background=self._surface, highlightthickness=theme.px(SPACE_XXS),
                         highlightbackground=self._surface, highlightcolor=theme.colors.focus, takefocus=1)
        self.command = command
        self._hover = False
        self.body = tk.Frame(self, background=self._surface)
        self.body.pack(fill="both", expand=True)
        self._parts: list[tk.Misc] = []
        self.track(self)
        self.track(self.body)
        for key in ("<Return>", "<KP_Enter>", "<space>"):
            self.bind(key, self._on_key)

    def track(self, widget: tk.Misc, *, paint: bool = True) -> tk.Misc:
        """Forward hover/click from ``widget``; ``paint`` also gives it the hover fill."""
        widget.bind("<Enter>", self._on_enter, add="+")
        widget.bind("<Leave>", self._on_leave, add="+")
        widget.bind("<ButtonRelease-1>", self._on_click, add="+")
        if widget is not self and paint:
            self._parts.append(widget)
        return widget

    def _paint(self) -> None:
        fill = self.theme.colors.surface_hover if self._hover else self._surface
        for part in self._parts:
            try:
                part.configure(background=fill)
            except tk.TclError:
                pass

    def _on_enter(self, _event=None) -> None:
        self._hover = True
        self._paint()

    def _on_leave(self, _event=None) -> None:
        if not pointer_inside(self):
            self._hover = False
            self._paint()

    def _on_click(self, _event=None) -> None:
        if pointer_inside(self) and self.command is not None:
            self.command()

    def _on_key(self, _event=None) -> str:
        if self.command is not None:
            self.command()
        return "break"


def style_padding_x(tree: ttk.Treeview, element: str = "") -> int:
    """Left plus right padding of a Treeview style element (".Heading", ".Item"), as ttk draws it; 0 if unset."""
    style = (str(tree.cget("style")) or "Treeview") + element
    try:
        value = ttk.Style(tree).lookup(style, "padding")
    except tk.TclError:
        return 0
    # ttk gives "10 6" or, inside the app, a tuple (10, 6): read the numbers either way (a tuple read as text gave 0
    # and let headings be sized without their padding, 2026-11-16).
    items = value if isinstance(value, (tuple, list)) else str(value or "").split()
    numbers = [int(float(match)) for item in items for match in re.findall(r"\d+(?:\.\d+)?", str(item))]
    if not numbers:
        return 0
    return numbers[0] + (numbers[2] if len(numbers) >= 3 else numbers[0])


def fit_tree_columns(tree: ttk.Treeview, theme: Theme, flexible: str,
                     floor: int = 150) -> Callable[[Iterable[str], int], None]:
    """Keep every column of ``tree`` inside its width: ``flexible`` takes what the others leave (at least ``floor``
    px before scaling), and when that isn't enough the others shrink toward their headings' width. No column is
    narrower than its heading while there is room (a "DESTINATION" heading was cut at about 1,000 px).

    Returns ``fit_contents(columns, cap)``: call it after filling the table so those columns get the width of their
    widest text (at most ``cap`` px before scaling) before ``flexible`` takes the rest."""
    columns = [str(column) for column in tree.cget("columns")]
    style = str(tree.cget("style")) or "Treeview"
    try:
        heading_font = tkfont.nametofont(str(ttk.Style(tree).lookup(style + ".Heading", "font")))
    except (tk.TclError, ValueError):
        heading_font = theme.font("caption_strong")
    try:
        body_font = tkfont.nametofont(str(ttk.Style(tree).lookup(style, "font")))
    except (tk.TclError, ValueError):
        body_font = theme.font("body")
    # The paddings ttk draws with, from the style (a guessed 18 px cut "DESTINATION" by a few pixels, 2026-11-16).
    heading_pad = style_padding_x(tree, ".Heading") or theme.px(SPACE_XL)
    cell_pad = style_padding_x(tree, ".Item") or theme.px(SPACE_XL)
    lowest = {}
    for column in columns:
        heading = str(tree.heading(column, "text"))
        lowest[column] = max(theme.px(SPACE_XL), heading_font.measure(heading) + heading_pad + 2)  # 2: the divider
    designed = {column: max(lowest[column], int(tree.column(column, "width"))) for column in columns}
    for column in columns:
        tree.column(column, minwidth=lowest[column], stretch=False)

    def fit(_event=None) -> None:
        try:
            available = tree.winfo_width() - 2
        except tk.TclError:
            return
        if available <= 1:
            return
        others = [column for column in columns if column != flexible]
        widths = {column: designed[column] for column in others}
        floor_px = theme.px(floor)
        deficit = sum(widths.values()) + floor_px - available
        room = sum(max(0, widths[column] - lowest[column]) for column in others)
        if deficit > 0 and room > 0:
            share = min(1.0, deficit / room)
            for column in others:
                widths[column] -= int((widths[column] - lowest[column]) * share + 0.999) if widths[column] > lowest[
                    column] else 0
        widths[flexible] = max(theme.px(40), available - sum(widths.values()))
        for column, width in widths.items():
            if int(tree.column(column, "width")) != width:
                tree.column(column, width=width)

    def fit_contents(names: Iterable[str], cap: int = 260) -> None:
        for column in names:
            texts = [str(tree.set(iid, column)) for iid in tree.get_children()]
            widest = max((body_font.measure(text) for text in texts), default=0) + cell_pad + 2
            designed[column] = max(lowest[column], min(theme.px(cap), widest))
        fit()

    tree.bind("<Configure>", fit, add="+")
    fit()
    return fit_contents


def _wrapped_lines(text: str, measure: Callable[[str], int], width: int) -> list[str]:
    """``text`` broken into lines no wider than ``width``: at spaces where possible, inside a long word if not."""
    lines: list[str] = []
    for paragraph in text.split("\n"):
        current = ""
        for word in paragraph.split(" "):
            candidate = f"{current} {word}" if current else word
            if measure(candidate) <= width:
                current = candidate
                continue
            if current:
                lines.append(current)
            current = word
            while current and measure(current) > width:
                cut = len(current) - 1
                while cut > 1 and measure(current[:cut]) > width:
                    cut -= 1
                lines.append(current[:cut])
                current = current[cut:]
        lines.append(current)
    return lines


class ClampLabel(tk.Label):
    """Wrapping text of at most ``max_lines`` lines; the last one ends in "…" when there is more, and the full
    text is then shown on hover. For titles, which must not push the buttons below them out of a short pane."""

    def __init__(self, master: tk.Misc, theme: Theme, text: str = "", *, max_lines: int = 3, **options) -> None:
        options.setdefault("justify", "left")
        options.setdefault("anchor", "w")
        options.setdefault("borderwidth", 0)
        options.setdefault("background", surface_of(master))
        super().__init__(master, text=text, wraplength=theme.px(320), **options)
        self._full = text
        self.max_lines = max_lines
        self._tooltip = Tooltip(self, theme, "")
        self.bind("<Configure>", lambda _e: self._fit(), add="+")

    def set_text(self, text: str) -> None:
        self._full = text
        self.configure(text=text)
        self._fit()

    def _fit(self) -> None:
        try:
            width = self.winfo_width() - 4
        except tk.TclError:
            return
        if width <= 40:
            return
        try:
            measure = tkfont.nametofont(str(self.cget("font"))).measure
        except tk.TclError:
            measure = tkfont.Font(font=self.cget("font")).measure
        lines = _wrapped_lines(self._full, measure, width)
        clamped = len(lines) > self.max_lines
        if clamped:
            lines = lines[:self.max_lines]
            last = lines[-1]
            while last and measure(last.rstrip() + "…") > width:
                last = last[:-1]
            lines[-1] = last.rstrip() + "…"
        self._tooltip.text = self._full if clamped else ""
        text = "\n".join(lines)
        if self.cget("text") != text or int(self.cget("wraplength")) != 0:
            self.configure(text=text, wraplength=0)  # already broken into lines that fit


class ElideLabel(tk.Label):
    """One line of text that ends in "…" when it doesn't fit, instead of being cut off at the edge."""

    def __init__(self, master: tk.Misc, text: str = "", **options) -> None:
        options.setdefault("anchor", "w")
        super().__init__(master, text=text, **options)
        self._full = text
        self.bind("<Configure>", lambda _e: self._fit(), add="+")

    def set_text(self, text: str) -> None:
        self._full = text
        self.configure(text=text)
        self._fit()

    def _fit(self) -> None:
        try:
            width = self.winfo_width() - 4
        except tk.TclError:
            return
        if width <= 1:
            return
        try:
            measure = tkfont.nametofont(str(self.cget("font"))).measure  # the theme's named font, not a copy
        except tk.TclError:
            measure = tkfont.Font(font=self.cget("font")).measure
        text = self._full
        if measure(text) > width:
            low, high = 0, len(text)
            while low < high:
                middle = (low + high + 1) // 2
                if measure(text[:middle].rstrip() + "…") <= width:
                    low = middle
                else:
                    high = middle - 1
            text = text[:low].rstrip() + "…"
        if self.cget("text") != text:
            self.configure(text=text)


class FlowFrame(tk.Frame):
    """Buttons in a row that wraps to the next line when the frame is too narrow, so none is ever cut off.

    pack shrinks the last widgets of a row that doesn't fit, and a cut-off Button ignores clicks. Here every child
    keeps its requested size; children are placed left to right and start a new line when the next one would not
    fit. Add children with :meth:`add`; they must be created with this frame as their master.
    """

    def __init__(self, master: tk.Misc, *, gap: int, background: str) -> None:
        super().__init__(master, background=background, height=1)
        self.gap = gap
        self._items: list[tk.Widget] = []
        self._hidden: set[str] = set()
        self._width = 0
        self.bind("<Configure>", self._on_configure, add="+")

    def add(self, widget: tk.Widget) -> tk.Widget:
        self._items.append(widget)
        widget.bind("<Configure>", lambda _e: self._relayout(), add="+")
        self._relayout()
        return widget

    def set_visible(self, widget: tk.Widget, visible: bool) -> None:
        """Show or hide one child; a hidden child takes no room."""
        name = str(widget)
        if visible == (name not in self._hidden):
            return
        if visible:
            self._hidden.discard(name)
        else:
            self._hidden.add(name)
            widget.place_forget()
        self._relayout()

    def is_visible(self, widget: tk.Widget) -> bool:
        """Whether ``set_visible`` left this child shown (the frame itself may still be hidden)."""
        return str(widget) not in self._hidden

    def _on_configure(self, event) -> None:
        if int(event.width) != self._width:
            self._width = int(event.width)
            self._relayout()

    def relayout(self) -> None:
        """Lay the children out again (also after their text or font changed)."""
        self._relayout()

    def _relayout(self) -> None:
        if not self.winfo_exists():
            return
        self._items = [widget for widget in self._items if widget.winfo_exists()]
        shown = [widget for widget in self._items if str(widget) not in self._hidden]
        width = self._width if self._width > 1 else sum(w.winfo_reqwidth() + self.gap for w in shown)
        x = y = line = 0
        for widget in shown:
            need, high = widget.winfo_reqwidth(), widget.winfo_reqheight()
            if x and x + need > width:
                x, y, line = 0, y + line + self.gap, 0
            widget.place(x=x, y=y, width=need, height=high)
            x += need + self.gap
            line = max(line, high)
        total = y + line
        if total and int(self.cget("height")) != total:
            self.configure(height=total)
        # Ask for the width of one row: place() children don't make a frame ask for any width, and a paned window
        # gives a pane that asks for nothing almost no room (seen on a 1024x768 screen: a 42 px reading pane).
        one_row = sum(widget.winfo_reqwidth() for widget in shown) + self.gap * max(0, len(shown) - 1)
        if one_row and int(self.cget("width")) != one_row:
            self.configure(width=one_row)


ROUND_CORNERS = True  # POLISH §2.5 V4: panels and big cards (not the memory cards: 20.9% slower to build, S1)
CORNER_RADIUS = 8


def _rgb(color: str) -> tuple[int, int, int]:
    color = color.lstrip("#")
    return int(color[0:2], 16), int(color[2:4], 16), int(color[4:6], 16)


def corner_images(widget: tk.Misc, radius: int, outside: str, border: str, fill: str, ring: int) -> dict:
    """Four anti-aliased corner images (nw, ne, sw, se): outside → a ``ring``-pixel border → fill. Drawn at run time
    (no data files, D-1) and kept per Tk root, since an image belongs to its interpreter."""
    root = widget._root()
    cache = getattr(root, "_bio_corner_images", None)
    if cache is None:
        cache = {}
        root._bio_corner_images = cache  # type: ignore[attr-defined]
    key = (radius, outside, border, fill, ring)
    if key in cache:
        return cache[key]
    o, b, f = _rgb(outside), _rgb(border), _rgb(fill)

    def mix(a, z, amount):
        return tuple(round(x + (y - x) * amount) for x, y in zip(a, z))

    rows = []
    for y in range(radius):
        row = []
        for x in range(radius):
            distance = ((radius - (x + 0.5)) ** 2 + (radius - (y + 0.5)) ** 2) ** 0.5
            inside_shape = min(1.0, max(0.0, radius - distance + 0.5))
            inside_ring = min(1.0, max(0.0, radius - ring - distance + 0.5))
            row.append("#%02x%02x%02x" % mix(mix(o, b, inside_shape), f, inside_ring))
        rows.append(row)
    images = {}
    for name, flip_x, flip_y in (("nw", False, False), ("ne", True, False), ("sw", False, True), ("se", True, True)):
        image = tk.PhotoImage(master=root, width=radius, height=radius)
        data = [list(reversed(r)) if flip_x else list(r) for r in (list(reversed(rows)) if flip_y else rows)]
        image.put(" ".join("{" + " ".join(r) + "}" for r in data), to=(0, 0))
        images[name] = image
    cache[key] = images
    return images


def round_corners(frame: tk.Frame, theme: Theme, *, border: str, fill: str, outside: str | None = None,
                  radius: int = CORNER_RADIUS) -> list[tk.Label]:
    """Rounded corners on a square ``frame`` with a 1 px border (POLISH §2.5): four small images placed over its
    corners. The frame and its layout stay as they are; the images take no focus and pass clicks to the frame."""
    if not ROUND_CORNERS:
        return []
    size = theme.px(radius)
    images = corner_images(frame, size, outside or surface_of(frame.master), border, fill, theme.px(1))
    covers = []
    for anchor, relx, rely in (("nw", 0, 0), ("ne", 1, 0), ("sw", 0, 1), ("se", 1, 1)):
        cover = tk.Label(frame, image=images[anchor], borderwidth=0, highlightthickness=0, takefocus=0)
        cover.place(relx=relx, rely=rely, anchor=anchor, bordermode="outside")
        cover.bindtags((str(frame),) + cover.bindtags()[1:])
        covers.append(cover)
    return covers


class Card(tk.Frame):
    """Raised surface with a 1px border and rounded corners. Put content in ``card.body``."""

    def __init__(self, master: tk.Misc, theme: Theme, *, padding: int = SPACE_L, background: str | None = None) -> None:
        c = theme.colors
        fill = background or c.surface
        super().__init__(master, background=fill, highlightthickness=1,
                         highlightbackground=c.border, highlightcolor=c.border)
        self.body = tk.Frame(self, background=fill)
        self.body.pack(fill="both", expand=True, padx=theme.px(padding), pady=theme.px(padding))
        self.corners = round_corners(self, theme, border=c.border, fill=fill)


class Pill(tk.Label):
    """Compact status label, e.g. ``Connected`` or ``Not installed``."""

    KINDS = ("success", "warning", "danger", "info", "neutral")

    def __init__(self, master: tk.Misc, theme: Theme, text: str = "", kind: str = "neutral") -> None:
        self.theme = theme
        super().__init__(master, font=theme.font("caption_strong"), padx=theme.px(SPACE_S), pady=theme.px(SPACE_XXS), borderwidth=0)
        self.kind = kind
        self.set(text, kind)

    def set(self, text: str, kind: str = "neutral") -> None:
        c = self.theme.colors
        foreground, background = {
            "success": (c.success, c.success_bg),
            "warning": (c.warning, c.warning_bg),
            "danger": (c.danger, c.danger_bg),
            "info": (c.info, c.info_bg),
        }.get(kind, (c.text_secondary, c.surface_alt))
        self.kind = kind
        self.configure(text=f"• {text}" if kind != "neutral" else text, foreground=foreground, background=background)


class WrapLabel(tk.Label):
    """Label whose wrap length follows its allocated width."""

    def __init__(self, master: tk.Misc, text: str = "", *, max_width: int | None = None, **options) -> None:
        options.setdefault("justify", "left")
        options.setdefault("anchor", "w")
        options.setdefault("borderwidth", 0)
        options.setdefault("background", surface_of(master))
        super().__init__(master, text=text, wraplength=options.pop("wraplength", 320), **options)
        self._max_width = max_width
        self.bind("<Configure>", self._rewrap, add="+")

    def _rewrap(self, event) -> None:
        width = max(40, int(event.width) - 4)
        if self._max_width:
            width = min(width, self._max_width)
        if abs(int(self.cget("wraplength")) - width) > 2:
            self.configure(wraplength=width)


class AutoScrollbar(ttk.Scrollbar):
    """Scrollbar that hides itself while all content fits (grid only)."""

    def set(self, first, last) -> None:  # noqa: A003 - Tk protocol name
        if float(first) <= 0.0 and float(last) >= 1.0:
            self.grid_remove()
        else:
            self.grid()
        super().set(first, last)


class Field(tk.Frame):
    """Bordered single-line text box with focus and error states."""

    def __init__(
        self,
        master: tk.Misc,
        theme: Theme,
        *,
        textvariable: tk.StringVar | None = None,
        font: str = "body",
        readonly: bool = False,
        width: int = 24,
    ) -> None:
        c = theme.colors
        self.theme = theme
        self._fill = c.surface if readonly else c.surface_alt
        super().__init__(master, background=self._fill, highlightthickness=1,
                         highlightbackground=c.border_strong, highlightcolor=c.border_strong)
        self._error = False
        self.content = tk.Frame(self, background=self._fill)
        self.content.pack(fill="both", expand=True)
        self.entry = tk.Entry(
            self.content,
            textvariable=textvariable,
            font=theme.font(font),
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
            background=self._fill,
            foreground=c.text,
            disabledbackground=self._fill,
            disabledforeground=c.text_disabled,
            readonlybackground=self._fill,
            insertbackground=c.text,
            selectbackground=c.selection,
            selectforeground=c.text,
            width=width,
        )
        if readonly:
            self.entry.configure(state="readonly", foreground=c.text_secondary)
        self.entry.pack(side="left", fill="x", expand=True, padx=theme.px(SPACE_M), pady=theme.px(SPACE_S))
        self.entry.bind("<FocusIn>", lambda _e: self._paint(True), add="+")
        self.entry.bind("<FocusOut>", lambda _e: self._paint(False), add="+")
        for part in (self, self.content):
            part.bind("<Button-1>", lambda _e: self.entry.focus_set(), add="+")

    def set_error(self, error: bool) -> None:
        self._error = error
        self._paint(self.focus_get() is self.entry)

    def focus_set(self) -> None:  # type: ignore[override]
        self.entry.focus_set()

    def _paint(self, focused: bool) -> None:
        c = self.theme.colors
        color = c.danger if self._error else c.focus if focused else c.border_strong
        self.configure(highlightbackground=color, highlightcolor=color)


class SearchBox(Field):
    """Search field with icon, placeholder text, and a clear button."""

    def __init__(self, master: tk.Misc, theme: Theme, variable: tk.StringVar, placeholder: str,
                 *, on_clear: Command = None) -> None:
        super().__init__(master, theme, textvariable=variable)
        c = theme.colors
        self.variable = variable
        self.entry.pack_configure(padx=(theme.px(SPACE_XS), theme.px(SPACE_XS)))
        glyph = theme.icon("search")
        if glyph:
            icon = tk.Label(self.content, text=glyph, font=theme.icon_font("small"), background=self._fill,
                            foreground=c.text_muted)
            icon.pack(side="left", padx=(theme.px(SPACE_M), theme.px(SPACE_XXS)), before=self.entry)
            icon.bind("<Button-1>", lambda _e: self.entry.focus_set())
        self.placeholder = tk.Label(self.content, text=placeholder, font=theme.font("body"), background=self._fill,
                                    foreground=c.text_muted, borderwidth=0)
        self.placeholder.bind("<Button-1>", lambda _e: self.entry.focus_set())
        self.clear_button = IconButton(self.content, theme, "close", t("widget.clear_search"), command=self.clear)
        self._on_clear = on_clear
        variable.trace_add("write", lambda *_: self._sync())
        self.entry.bind("<Escape>", lambda _e: self.clear() if self.variable.get() else None, add="+")
        self._sync()

    def clear(self) -> None:
        self.variable.set("")
        self.entry.focus_set()
        if self._on_clear is not None:
            self._on_clear()

    def _sync(self) -> None:
        if self.variable.get():
            self.placeholder.place_forget()
            if not self.clear_button.winfo_manager():
                self.clear_button.pack(side="right", padx=(0, self.theme.px(SPACE_XXS)))
        else:
            self.placeholder.place(in_=self.entry, x=1, rely=0.5, anchor="w")
            if self.clear_button.winfo_manager():
                self.clear_button.pack_forget()


class TextArea(tk.Frame):
    """Multi-line text box with an auto-hiding scrollbar."""

    def __init__(self, master: tk.Misc, theme: Theme, *, font: str = "body", readonly: bool = False,
                 height: int = 10, bordered: bool = True) -> None:
        c = theme.colors
        self.theme = theme
        fill = c.surface if readonly else c.surface_alt
        super().__init__(master, background=fill, highlightthickness=1 if bordered else 0,
                         highlightbackground=c.border_strong, highlightcolor=c.border_strong)
        self._error = False
        self.text = tk.Text(
            self,
            font=theme.font(font),
            wrap="word",
            undo=not readonly,
            height=height,
            width=40,
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
            background=fill,
            foreground=c.text,
            insertbackground=c.text,
            selectbackground=c.selection,
            selectforeground=c.text,
            inactiveselectbackground=c.selection,
            padx=theme.px(SPACE_M) if bordered else 0,
            pady=theme.px(SPACE_M) if bordered else theme.px(SPACE_XXS),
            spacing1=theme.px(1),
            spacing2=theme.px(SPACE_XS),
            spacing3=theme.px(SPACE_S) if readonly else theme.px(SPACE_XXS),
            tabs=(theme.px(SPACE_XXL),),
        )
        self.scrollbar = AutoScrollbar(self, orient="vertical", command=self.text.yview,
                                       style=theme.scrollbar_style(fill))
        self.text.configure(yscrollcommand=self.scrollbar.set)
        self.text.grid(row=0, column=0, sticky="nsew")
        self.scrollbar.grid(row=0, column=1, sticky="ns", padx=(0, theme.px(SPACE_XXS)), pady=theme.px(SPACE_XXS))
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        self.readonly = readonly
        if readonly:
            self.text.configure(state="disabled", cursor="arrow", takefocus=1)
        else:
            self.text.bind("<FocusIn>", lambda _e: self._paint(True), add="+")
            self.text.bind("<FocusOut>", lambda _e: self._paint(False), add="+")
            # Tab moves focus instead of inserting a tab character; Ctrl+Tab inserts one.
            self.text.bind("<Tab>", self._focus_next)
            self.text.bind("<Shift-Tab>", self._focus_prev)
            self.text.bind("<Control-Tab>", lambda _e: (self.text.insert("insert", "\t"), "break")[1])

    def focus_set(self) -> None:  # type: ignore[override]
        self.text.focus_set()

    def get(self) -> str:
        return self.text.get("1.0", "end-1c")

    def set(self, value: str) -> None:
        state = str(self.text.cget("state"))
        self.text.configure(state="normal")
        self.text.delete("1.0", tk.END)
        self.text.insert("1.0", value)
        self.text.edit_reset()
        self.text.edit_modified(False)
        self.text.configure(state=state)
        self.text.yview_moveto(0)

    def set_error(self, error: bool) -> None:
        self._error = error
        self._paint(self.focus_get() is self.text)

    def _paint(self, focused: bool) -> None:
        c = self.theme.colors
        color = c.danger if self._error else c.focus if focused else c.border_strong
        self.configure(highlightbackground=color, highlightcolor=color)

    def _focus_next(self, _event=None) -> str:
        self.text.tk_focusNext().focus_set()
        return "break"

    def _focus_prev(self, _event=None) -> str:
        self.text.tk_focusPrev().focus_set()
        return "break"


class ScrollFrame(tk.Frame):
    """Vertically scrolling container; place children in ``self.body``."""

    def __init__(self, master: tk.Misc, theme: Theme, *, max_width: int | None = None, center: bool = False) -> None:
        fill = surface_of(master)
        super().__init__(master, background=fill)
        self.theme = theme
        self._max_width = theme.px(max_width) if max_width else None
        self._center = center
        self.canvas = tk.Canvas(self, background=fill, highlightthickness=0, borderwidth=0, takefocus=0)
        self.scrollbar = AutoScrollbar(self, orient="vertical", command=self.canvas.yview,
                                       style=theme.scrollbar_style(fill))
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.scrollbar.grid(row=0, column=1, sticky="ns")
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        self.body = tk.Frame(self.canvas, background=fill)
        self._window = self.canvas.create_window(0, 0, window=self.body, anchor="nw")
        self.body.bind("<Configure>", self._on_body_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        # A section that closes or is removed while the view is scrolled below it gets no redraw, so the body keeps
        # its old size and sends no <Configure>: the page looked empty after an import (GUI check, 2026-11-15).
        # Unmap and Destroy events of everything inside also reach the window's bindings, so refit on those.
        self._refit_pending = False
        self._refit_after: str | None = None
        self._closing = False
        top = self.winfo_toplevel()
        self._top_bindings = [(sequence, top.bind(sequence, self._inside_changed, add="+"))
                              for sequence in ("<Unmap>", "<Destroy>")]

    def destroy(self) -> None:
        # Nothing of this frame may outlive it (D-114, 2026-11-25): the children go first, and their <Destroy> reaches
        # the window's bindings, which scheduled a refit whose command died with this frame. Tcl then reported
        # 'invalid command name "…_on_body_configure"' in the background (on stderr when there is one).
        self._closing = True
        if self._refit_after is not None:
            try:
                self.after_cancel(self._refit_after)
            except tk.TclError:
                pass
            self._refit_after = None
        try:
            top = self.winfo_toplevel()
            for sequence, funcid in self._top_bindings:
                top.unbind(sequence, funcid)
        except tk.TclError:
            pass  # the window is going too
        self._top_bindings = []
        super().destroy()

    def scroll(self, units: int) -> None:
        first, last = self.canvas.yview()
        if first <= 0.0 and last >= 1.0:
            return
        self.canvas.yview_scroll(units, "units")

    def scroll_to_widget(self, widget: tk.Misc) -> None:
        self.update_idletasks()
        top = widget.winfo_rooty() - self.body.winfo_rooty()
        height = max(1, self.body.winfo_height())
        view_top, view_bottom = self.canvas.yview()
        visible = (view_bottom - view_top) * height
        if top < view_top * height or top + widget.winfo_height() > view_top * height + visible:
            self.canvas.yview_moveto(max(0.0, (top - self.theme.px(SPACE_L)) / height))

    def _inside_changed(self, event) -> None:
        if self._refit_pending or self._closing:
            return
        try:
            if not self.winfo_exists() or not str(event.widget).startswith(str(self.body) + "."):
                return
        except tk.TclError:
            return
        self._refit_pending = True
        self._refit_after = self.after_idle(self._on_body_configure)

    def _on_body_configure(self, _event=None) -> None:
        self._refit_pending = False
        self._refit_after = None
        try:
            content = self.body.winfo_reqheight()
            self.canvas.configure(scrollregion=(0, 0, self.body.winfo_reqwidth(), content))
            # Keep the view on the content when it gets shorter.
            lowest = max(0, content - self.canvas.winfo_height())
            if self.canvas.canvasy(0) > lowest + 1:
                self.canvas.yview_moveto(lowest / content if content else 0.0)
        except tk.TclError:
            return  # closing

    def _on_canvas_configure(self, event) -> None:
        width = int(event.width)
        if self._max_width:
            width = min(width, self._max_width)
        self.canvas.itemconfigure(self._window, width=width)
        if self._center:
            self.canvas.coords(self._window, max(0, (int(event.width) - width) // 2), 0)


def install_mousewheel(root: tk.Misc) -> None:
    """Route wheel events to the nearest ScrollFrame unless a scrollable widget is under the pointer."""

    def on_wheel(event) -> None:
        try:
            widget = root.winfo_containing(event.x_root, event.y_root)
        except (KeyError, tk.TclError):
            return
        while widget is not None:
            if isinstance(widget, (tk.Text, ttk.Treeview, tk.Listbox)):
                first, last = widget.yview()
                if not (first <= 0.0 and last >= 1.0):
                    return
            if isinstance(widget, ScrollFrame):
                widget.scroll(-1 * int(event.delta / 120) * 3 if event.delta else 0)
                return
            widget = widget.master

    root.bind_all("<MouseWheel>", on_wheel, add="+")
    for widget_class in ("Text", "Treeview", "Listbox"):
        # Hand wheel events back to the page once a list or text has nothing left to scroll.
        root.bind_class(widget_class, "<MouseWheel>", lambda e: _scroll_own(e), add="")


def _scroll_own(event) -> str | None:
    widget = event.widget
    try:
        first, last = widget.yview()
    except (AttributeError, tk.TclError):
        return None
    if first <= 0.0 and last >= 1.0:
        return None
    widget.yview_scroll(-1 * int(event.delta / 120) * 3 if event.delta else 0, "units")
    return "break"


class EmptyState(tk.Frame):
    """Centered icon, heading, explanation, and optional actions."""

    def __init__(self, master: tk.Misc, theme: Theme, *, icon: str, title: str, message: str,
                 actions: tuple[tuple[str, Command, str], ...] = ()) -> None:
        fill = surface_of(master)
        super().__init__(master, background=fill)
        c = theme.colors
        self.theme = theme
        column = tk.Frame(self, background=fill)
        column.place(relx=0.5, rely=0.42, anchor="center")
        self.column = column
        glyph = theme.icon(icon)
        if glyph:
            tk.Label(column, text=glyph, font=theme.icon_font("hero"), background=fill,
                     foreground=c.text_muted).pack(pady=(0, theme.px(SPACE_M)))
        self.title_label = tk.Label(column, text=title, font=theme.font("section"), background=fill, foreground=c.text)
        self.title_label.pack()
        self.message_label = tk.Label(column, text=message, font=theme.font("body"), background=fill,
                                      foreground=c.text_secondary, justify="center",
                                      wraplength=theme.px(420))
        self.message_label.pack(pady=(theme.px(SPACE_XS), 0))
        self.buttons: list[Button] = []
        if actions:
            row = tk.Frame(column, background=fill)
            row.pack(pady=(theme.px(SPACE_L), 0))
            for text, command, variant in actions:
                button = Button(row, theme, text, command=command, variant=variant)
                button.pack(side="left", padx=theme.px(SPACE_XS))
                self.buttons.append(button)
        self.bind("<Configure>", self._fit, add="+")

    def set_text(self, title: str | None = None, message: str | None = None) -> None:
        if title is not None:
            self.title_label.configure(text=title)
        if message is not None:
            self.message_label.configure(text=message)

    def _fit(self, event) -> None:
        self.message_label.configure(wraplength=max(self.theme.px(160), min(self.theme.px(420), event.width - self.theme.px(48))))
        needed = self.column.winfo_reqheight() + self.theme.px(SPACE_XL)
        self.configure(height=max(needed, 1))


class Disclosure(tk.Frame):
    """A part shown on request (POLISH §3.0): a row "Label ▸  what is inside" that opens and closes the body below.

    The whole row takes the click; the label is a Button, so Tab reaches it and Enter or Space opens and closes it.
    Closed is the default and nothing is remembered (R5). ``on_open`` runs before the body is shown (to fill it)."""

    def __init__(self, master: tk.Misc, theme: Theme, label: str, on_open=None, *, hint: str = "") -> None:
        background = surface_of(master)
        super().__init__(master, background=background)
        self.theme = theme
        self.label = label
        self.on_open = on_open
        self.opened = False
        self.head = tk.Frame(self, background=background, cursor="hand2")
        self.head.pack(fill="x")
        self.toggle = Button(self.head, theme, label, icon="chevron_right", variant="link", command=self.flip,
                             anchor="w")
        self.toggle.pack(side="left")
        self.hint_label = tk.Label(self.head, text=hint, font=theme.font("caption"), background=background,
                                   foreground=theme.colors.text_muted, anchor="w", cursor="hand2")
        if hint:
            self.hint_label.pack(side="left", padx=(theme.px(SPACE_XS), 0))
        for part in (self.head, self.hint_label):
            part.bind("<ButtonRelease-1>", lambda _e: self.flip(), add="+")
        self.body = tk.Frame(self, background=background)

    def set_label(self, label: str) -> None:
        self.label = label
        self.toggle.set_text(label)

    def set_hint(self, hint: str) -> None:
        self.hint_label.configure(text=hint)
        if hint and not self.hint_label.winfo_manager():
            self.hint_label.pack(side="left", padx=(self.theme.px(SPACE_XS), 0))
        elif not hint and self.hint_label.winfo_manager():
            self.hint_label.pack_forget()

    def flip(self) -> None:
        self.set_open(not self.opened)

    def set_open(self, opened: bool) -> None:
        self.opened = opened
        if opened:
            if self.on_open is not None:
                self.on_open()
            self.body.pack(fill="x", pady=(self.theme.px(SPACE_XS), 0))
        else:
            self.body.pack_forget()
        if self.toggle.icon_label is not None:
            self.toggle.icon_label.configure(text=self.theme.icon("chevron_down" if opened else "chevron_right"))


class InfoBar(tk.Frame):
    """Inline notification for success, info, warning, and error messages."""

    TIMEOUTS = {"success": 6000, "info": 8000}

    def __init__(self, master: tk.Misc, theme: Theme, *, pack_options: dict, before: tk.Misc | None = None) -> None:
        c = theme.colors
        super().__init__(master, background=c.border, highlightthickness=0)
        self.theme = theme
        self._pack_options = pack_options
        self._before = before
        self._after: str | None = None
        self.kind: str | None = None
        self.title: str = ""
        self.message: str = ""
        self.stripe = tk.Frame(self, width=theme.px(ACCENT_BAR))
        self.stripe.pack(side="left", fill="y")
        self.inner = tk.Frame(self)
        self.inner.pack(side="left", fill="both", expand=True)
        self.icon_label = tk.Label(self.inner, font=theme.icon_font("normal"), borderwidth=0)
        self.icon_label.pack(side="left", anchor="n", padx=(theme.px(SPACE_M), theme.px(SPACE_M)), pady=theme.px(SPACE_M))
        text_column = tk.Frame(self.inner)
        text_column.pack(side="left", fill="both", expand=True, pady=theme.px(SPACE_S))
        self.text_column = text_column
        self.title_label = tk.Label(text_column, font=theme.font("body_strong"), anchor="w", borderwidth=0)
        self.message_label = WrapLabel(text_column, font=theme.font("body"))
        self.message_label.pack(fill="x")
        self.close_button = IconButton(self.inner, theme, "close", t("widget.dismiss"), command=self.hide)
        self.close_button.pack(side="right", anchor="n", padx=theme.px(SPACE_S), pady=theme.px(SPACE_XS))
        self.action_button: Button | None = None

    def set_pack_padx(self, padx: int) -> None:
        """The side space the bar is shown with (the app centres the pages on a big window)."""
        self._pack_options = {**self._pack_options, "padx": padx}
        if self.winfo_manager() == "pack":
            self.pack_configure(padx=padx)

    def show(self, kind: str, message: str, *, title: str = "",
             action: tuple[str, Callable[[], object]] | None = None) -> None:
        c = self.theme.colors
        accent, fill = {
            "success": (c.success, c.success_bg),
            "warning": (c.warning, c.warning_bg),
            "error": (c.danger, c.danger_bg),
        }.get(kind, (c.info, c.info_bg))
        self.kind, self.title, self.message = kind, title, message
        for part in (self.inner, self.text_column, self.title_label, self.message_label, self.icon_label):
            part.configure(background=fill)
        self.stripe.configure(background=accent)
        glyph = kind if kind in {"success", "warning", "error", "info"} else "info"
        self.icon_label.configure(text=self.theme.icon(glyph), foreground=accent)
        self.title_label.configure(text=title, foreground=c.text)
        if title:
            self.title_label.pack(fill="x", before=self.message_label)
        else:
            self.title_label.pack_forget()
        self.message_label.configure(text=message, foreground=c.text)
        if self.action_button is not None:
            self.action_button.destroy()
            self.action_button = None
        self.close_button.destroy()
        self.close_button = IconButton(self.inner, self.theme, "close", t("widget.dismiss"), command=self.hide)
        self.close_button.pack(side="right", anchor="n", padx=self.theme.px(SPACE_S), pady=self.theme.px(SPACE_XS))
        if action is not None:
            label, callback = action
            self.action_button = Button(self.inner, self.theme, label, variant="secondary",
                                        command=lambda: (self.hide(), callback()))
            self.action_button.pack(side="right", anchor="n", pady=self.theme.px(SPACE_S))
        if not self.winfo_manager():
            options = dict(self._pack_options)
            if self._before is not None:
                options["before"] = self._before
            self.pack(**options)
        if self._after is not None:
            self.after_cancel(self._after)
            self._after = None
        timeout = self.TIMEOUTS.get(kind)
        if timeout and action is None:
            self._after = later(self, self.hide, timeout)

    def hide(self) -> None:
        if self._after is not None:
            try:
                self.after_cancel(self._after)
            except tk.TclError:
                pass
            self._after = None
        if self.winfo_manager():
            self.pack_forget()
        self.kind = None

    @property
    def visible(self) -> bool:
        return bool(self.winfo_manager())


def section_label(master: tk.Misc, theme: Theme, text: str, *, font: str = "section") -> tk.Label:
    return tk.Label(master, text=text, font=theme.font(font), background=surface_of(master),
                    foreground=theme.colors.text, anchor="w", borderwidth=0)


def caption_label(master: tk.Misc, theme: Theme, text: str, *, muted: bool = False) -> WrapLabel:
    color = theme.colors.text_muted if muted else theme.colors.text_secondary
    return WrapLabel(master, text, font=theme.font("caption"), foreground=color)


def divider(master: tk.Misc, theme: Theme) -> tk.Frame:
    return tk.Frame(master, height=1, background=theme.colors.border)


def reading_padding(theme: Theme, width: int) -> int:
    """Extra right padding that caps a reading column near the comfortable measure."""
    return max(0, width - theme.px(READING_MAX_WIDTH))


__all__ = [
    "later",
    "AutoScrollbar",
    "Button",
    "Card",
    "CORNER_RADIUS",
    "Disclosure",
    "ROUND_CORNERS",
    "corner_images",
    "round_corners",
    "EmptyState",
    "Field",
    "IconButton",
    "InfoBar",
    "NavItem",
    "Pill",
    "RowButton",
    "ScrollFrame",
    "SearchBox",
    "TextArea",
    "Tooltip",
    "WrapLabel",
    "caption_label",
    "copy_to_clipboard",
    "divider",
    "install_mousewheel",
    "pointer_inside",
    "reading_padding",
    "section_label",
    "surface_of",
]
