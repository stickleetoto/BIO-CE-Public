# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""A scrolling area keeps its view on the content when the content gets shorter (GUI check, 2026-11-15).

After an import the preview closed while the view was scrolled down to it, and the page looked empty. The same
happens to any list whose items are removed while scrolled down (Suggestions after "Approve all shown…").
"""

from __future__ import annotations

import tkinter as tk
import unittest

from bio_ce.ui.theme import Theme
from bio_ce.ui.widgets import ScrollFrame, later
from tests.integration.test_desktop_ui_redesign import new_root
from tests.tk_support import catch_background_errors, run_pending_events


class ScrollFrameShrinkTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = new_root()
        self.root.geometry("400x300+20+20")
        self.scroll = ScrollFrame(self.root, Theme(self.root))
        self.scroll.pack(fill="both", expand=True)
        self.section = tk.Frame(self.scroll.body)
        self.section.pack(fill="x")
        self.rows = [tk.Label(self.section, text=f"Row {n}") for n in range(60)]
        for row in self.rows:
            row.pack(fill="x")
        tk.Label(self.scroll.body, text="Always here").pack(fill="x")
        self.settle()
        self.scroll.canvas.yview_moveto(1.0)
        self.settle()
        self.assertGreater(self.scroll.canvas.canvasy(0), 300)  # positive control: scrolled far down

    def tearDown(self) -> None:
        self.root.destroy()

    def settle(self) -> None:
        for _ in range(4):
            self.root.update()

    def assert_view_on_content(self) -> None:
        content = self.scroll.body.winfo_reqheight()
        lowest = max(0, content - self.scroll.canvas.winfo_height())
        self.assertLessEqual(self.scroll.canvas.canvasy(0), lowest + 1, f"content={content}")

    def test_a_section_that_closes(self):
        self.section.pack_forget()
        self.settle()
        self.assert_view_on_content()

    def test_items_that_are_removed(self):
        for row in self.rows[5:]:
            row.destroy()
        self.settle()
        self.assert_view_on_content()


if __name__ == "__main__":
    unittest.main()


class ScrollFrameLeavesNothingBehindTests(unittest.TestCase):
    """D-114 (2026-11-25): while a window closed, the <Destroy> of the frame's own children scheduled a refit that
    outlived the frame. Tcl then reported 'invalid command name "…_on_body_configure"' in the background, and under
    pytest wrote it through a stale stderr handle into a test database."""

    def setUp(self) -> None:
        self.errors: list[str] = []
        self.root = new_root()
        catch_background_errors(self.root, self.errors)
        self.scroll = ScrollFrame(self.root, Theme(self.root))
        self.scroll.pack(fill="both", expand=True)
        for number in range(5):
            tk.Label(self.scroll.body, text=f"Row {number}").pack(fill="x")
        self.root.update()

    def tearDown(self) -> None:
        try:
            self.root.destroy()
        except tk.TclError:
            pass  # the test closed it

    def test_closing_the_window_leaves_no_callback_behind(self):
        self.root.destroy()
        run_pending_events()
        self.assertEqual(self.errors, [])

    def test_removing_the_frame_from_an_open_window_leaves_no_callback_behind(self):
        self.scroll.destroy()
        self.root.update()
        tk.Label(self.root, text="next page").pack()  # the window's <Unmap>/<Destroy> bindings still fire
        self.root.update()
        for child in list(self.root.children.values()):
            child.destroy()
        self.root.update()
        run_pending_events()
        self.assertEqual(self.errors, [])
        self.assertEqual(self.root.bind("<Destroy>"), "")  # the frame's window bindings went with it

    def test_a_refit_still_happens_while_the_frame_is_open(self):
        tk.Label(self.scroll.body, text="Row 5").pack(fill="x")
        self.scroll.body.winfo_children()[0].destroy()
        self.root.update()
        run_pending_events()
        self.assertEqual(self.errors, [])
        self.assertEqual(int(self.scroll.canvas.cget("scrollregion").split()[3]), self.scroll.body.winfo_reqheight())


class LaterTests(unittest.TestCase):
    """``widgets.later``: a callback scheduled on a widget runs while the widget lives and never after it (D-114)."""

    def setUp(self) -> None:
        self.errors: list[str] = []
        self.root = new_root()
        catch_background_errors(self.root, self.errors)
        self.ran: list[str] = []

    def tearDown(self) -> None:
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def test_it_runs_while_the_widget_lives(self):
        frame = tk.Frame(self.root)
        later(frame, lambda: self.ran.append("idle"))
        later(frame, lambda: self.ran.append("timer"), 1)
        self.root.after(30)
        self.root.update()
        self.assertEqual(sorted(self.ran), ["idle", "timer"])

    def test_nothing_is_left_when_the_widget_goes_first(self):
        frame = tk.Frame(self.root)
        tk.Label(frame, text="inside").pack()  # a child's <Destroy> must not cancel or fail anything
        later(frame, lambda: self.ran.append("idle"))
        later(frame, lambda: self.ran.append("timer"), 1)
        frame.destroy()
        self.root.after(30)
        self.root.update()
        run_pending_events()
        self.assertEqual((self.ran, self.errors), ([], []))

    def test_nothing_is_left_when_the_window_closes(self):
        frame = tk.Frame(self.root)
        later(frame, lambda: self.ran.append("idle"))
        later(self.root, lambda: self.ran.append("root"))
        self.root.destroy()
        run_pending_events()
        self.assertEqual((self.ran, self.errors), ([], []))

    def test_the_check_sees_a_callback_left_behind(self):
        """Positive control for the check the tests above rely on: a plain ``after_idle`` outlives its widget."""
        frame = tk.Frame(self.root)
        frame.after_idle(lambda: self.ran.append("idle"))
        frame.destroy()
        run_pending_events()
        self.assertEqual(len(self.errors), 1, self.errors)
        self.assertIn("invalid command name", self.errors[0])
