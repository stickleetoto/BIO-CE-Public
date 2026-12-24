# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A native, volatile review surface for the WinForms owner thread. No web bridge.

The trusted dispatcher supplies the Binding retained with the submitted ticket. Only
a synchronous result handler can compare an approved Page with ReviewFlow.claim().
There is no transport, storage or credential access in this adapter.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from threading import Event, current_thread
from typing import Callable
import unicodedata

from bio_ce.handoff_flow import Outcome, ReviewFlow
from bio_ce.handoff_review import Gesture, Page, Rendered, _visible
from bio_ce.project_state import Evidence
from bio_ce.storage.project_session import ReviewedSource
from bio_ce.state_drafts import Binding, Decision, Ticket, Unavailable


_CONFIRM_EVIDENCE = ("Approving this revision also confirms the evidence used in the proposal. / "
                     "전체 승인 시 제안에 사용한 근거의 내용도 함께 확인합니다.")


def _bounded(text):
    # Count Windows EDIT code units, not Python characters. Never display a clipped receipt.
    if len(text.encode("utf-16-le")) > 2_097_152:
        raise Unavailable()
    return text


def _quoted(text):
    if type(text) is not str or not text.strip() or len(text) > 1_048_576 or "\x00" in text:
        raise Unavailable()
    # Keep data on one quoted line. The separate ASCII view preserves even literal markers.
    value = "".join(f"[U+{ord(c):04X}]" if unicodedata.category(c) == "Cf" else c for c in _visible(text))
    return json.dumps(value, ensure_ascii=False) + "\r\n" + json.dumps(text, ensure_ascii=True)


def _refs(before, after):
    return tuple(dict.fromkeys((before.sources if before is not None else ()) + after.sources))


def _source_text(rows, before, after):
    expected = _refs(before, after)
    if (type(rows) is not tuple or len(rows) != len(expected)
            or any(type(row) is not ReviewedSource or type(row.ref) is not Evidence
                   or type(row.ai_written) is not bool or type(row.revision_number) is not int
                   or row.revision_number <= 0 for row in rows)
            or {row.ref for row in rows} != set(expected)):
        raise Unavailable()
    parts = []
    size = 0
    for row in rows:
        ref = row.ref
        where = []
        if before is not None and ref in before.sources:
            where.append("Before / 이전")
        if ref in after.sources:
            where.append("After / 제안")
        block = [
            "Evidence / 근거 — " + " + ".join(where),
            f"Version {row.revision_number} / 버전 {row.revision_number}",
            f"{ref.space} / {ref.memory_id} / {ref.revision_id}",
            "Author / 작성자 " + _quoted(row.author),
            "AI-written, not verified by you / AI가 적음(사용자 미확인)" if row.ai_written
            else "User-entered / 사용자 직접 입력",
            "Title / 제목 " + _quoted(row.title),
            "Body / 본문 " + _quoted(row.body),
        ]
        text = "\r\n".join(block)
        size += len(text.encode("utf-16-le"))
        if size > 2_097_152:
            raise Unavailable()
        parts.append(text)
    return "\r\n".join(parts)


def _document(page: Page, binding: Binding, rows) -> str:
    header = json.dumps({"connection": binding.connection, "space": page.space, "base": page.base_revision,
                         "generation": page.generation}, ensure_ascii=True)
    lines = ["Project state review / 프로젝트 상태 검토", header,
             f"UTF-8: {len(page.payload)} bytes / 제안 크기",
             "Line counts exclude visual wrapping / 화면 자동 줄바꿈은 줄 수에서 제외됩니다."]
    for label, state in (("Before / 이전", page.before), ("After / 제안", page.proposed)):
        if state is not None:
            lines.append(label)
            for section, entries in (("tasks", state.tasks), ("items", state.items)):
                for entry in entries:
                    text = entry.title if section == "tasks" else entry.body
                    count = text.count("\n") + 1 if text else 0
                    lines.append(f"{section} / {entry.key} [{count} lines]")
    lines.append("Changes (previous -> proposed position, starting at zero)")
    attention = {(section, key): labels for section, key, labels in page.attention()}
    for change in page.diff:
        prior = "-" if change.before_index is None else str(change.before_index)
        current = "-" if change.after_index is None else str(change.after_index)
        tags = ", ".join(attention.get((change.section, change.key), ()))
        lines.append(f"{change.section} / {change.key}   {prior} -> {current}   {tags}")
    sources = _source_text(rows, page.before, page.proposed)
    if sources:
        if page.proposed.sources:
            lines.append(_CONFIRM_EVIDENCE)
        lines.append(sources)
    # The final line is the separate ASCII JSON string of the exact proposal.
    # Explicit CRLF is the native multiline edit control's display representation.
    lines.append(page.plain_text())
    return _bounded("\r\n".join(lines).replace("\r\n", "\n").replace("\n", "\r\n"))


@dataclass(slots=True, repr=False)
class _Request:
    flow: ReviewFlow
    ticket: Ticket
    binding: Binding
    evidence: Callable | None
    original: tuple | None = None
    before_first_show: Callable[[], None] | None = None

    def document(self, page):
        rows = self.evidence() if self.evidence is not None else ()
        if self.original is None:
            # The initial page must match every authoritative reference exactly.
            text = _document(page, self.binding, rows)
            self.original = rows
            return text
        if type(rows) is not tuple or rows != self.original:
            raise Unavailable()
        # An exclusion can drop an original proposal's source. Keep validating
        # the session, but show only the references in this comparison.
        refs = set(_refs(page.before, page.proposed))
        return _document(page, self.binding, tuple(row for row in rows if row.ref in refs))


@dataclass(slots=True, repr=False)
class _View:
    request: _Request
    controls: object
    document: str
    shown: Rendered | None = None
    gesture: Gesture | None = None
    dirty: bool = False
    deciding: bool = False
    confirmed: bool = False
    confirming: bool = False
    focus_epoch: int = 0


@dataclass(frozen=True, slots=True, repr=False)
class _Events:
    confirmed: Callable
    focus_lost: Callable
    approve: Callable
    reject: Callable
    edit: Callable
    exclude: Callable
    dirty: Callable
    close: Callable
    interrupt: Callable
    refresh: Callable


class _Surface:
    def __init__(self, ui):
        self._ui = ui

    def render(self, page: Page) -> Rendered:
        return self._ui._render(page)

    def clear(self, page: Page) -> None:
        self._ui._clear(page)


class _Input:
    def __init__(self, ui):
        self._ui = ui

    def take(self, rendered: Rendered) -> Gesture:
        self._ui._owner_only()
        view = self._ui._views.get(rendered.page)
        if view is None or view.shown is not rendered or not view.deciding or view.gesture is None:
            raise Unavailable()
        gesture, view.gesture = view.gesture, None
        if gesture.choice is Decision.APPROVE:
            self._ui._read(rendered.page, view)
            if not view.confirmed:
                raise Unavailable()
        return gesture

    def discard(self, page: Page) -> None:
        self._ui._owner_only()
        view = self._ui._views.get(page)
        if view is not None:
            view.gesture = None


class NativeReview:
    """Separate display and input ports. Each control callback belongs to exactly one Page."""

    def __init__(self, factory, on_result: Callable[[Ticket, Outcome | None], None]):
        self._owner = current_thread()
        self._factory = factory
        self._result = on_result
        self._views: dict[Page, _View] = {}
        self._opening: _Request | None = None
        self._rendering = False
        self._final: dict[Ticket, Page] = {}
        self._closed = False
        self.surface = _Surface(self)
        self.user = _Input(self)
        if isinstance(factory, _WinFormsFactory):
            factory.start(self.close)

    def _owner_only(self):
        if current_thread() is not self._owner:
            raise Unavailable()

    def _blocked(self) -> bool:
        # SystemEvents may run off-thread. Do not wait for the queued UI teardown
        # to reject a late decision, including inside the synchronous result callback.
        return self._closed or (isinstance(self._factory, _WinFormsFactory) and self._factory.stopped.is_set())

    def show(self, flow: ReviewFlow, ticket: Ticket, binding: Binding, *, evidence=None,
             before_first_show: Callable[[], None] | None = None) -> Page:
        self._owner_only()
        if self._blocked() or self._opening is not None or type(binding) is not Binding or not binding.valid():
            raise Unavailable()
        request = _Request(flow, ticket, binding, evidence, before_first_show=before_first_show)
        return self._open(request, lambda: flow.show(ticket))

    def _open(self, request, operation):
        if self._blocked() or self._opening is not None:
            raise Unavailable()
        self._opening = request
        try:
            page = operation()
            view = self._views.get(page)
            if view is None or view.request is not request or view.shown is None:
                raise Unavailable()
            self._read(page, view)
            view.controls.enable_approval(False)
            return page
        except Exception:
            request.flow.cancel(request.ticket)
            raise Unavailable() from None
        finally:
            self._opening = None

    def _render(self, page: Page) -> Rendered:
        self._owner_only()
        if self._rendering:
            raise Unavailable()
        self._rendering = True
        try:
            return self._render_page(page)
        finally:
            self._rendering = False

    def _render_page(self, page: Page) -> Rendered:
        request = self._opening
        if (self._blocked() or request is None or request.binding.space != page.space or page in self._views
                or page.payload != page.proposed.encode()):
            raise Unavailable()
        events = _Events(lambda: self._confirmed(page), lambda: self._focus_lost(page),
                         lambda: self._decide(page, Decision.APPROVE), lambda: self._decide(page, Decision.REJECT),
                         lambda key, text: self._edit(page, key, text), lambda key: self._edit(page, key, None),
                         lambda: self._dirty(page), lambda: self._cancel(page), self.interrupt,
                         lambda: self._refresh(page))
        document = request.document(page)
        if self._blocked():
            raise Unavailable()
        view = _View(request, self._factory(events), document)
        self._views[page] = view
        edits = tuple((i.key, i.body) for i in page.proposed.items if i.kind == "failed")
        exclusions = tuple(c.key for c in page.diff if c.section == "items")
        # Rendering and control construction can take time. Reserve at the display boundary,
        # once per request, never on edits. A callback may synchronously retire this page.
        reserve, request.before_first_show = request.before_first_show, None
        if reserve is not None:
            reserve()
        if self._blocked() or self._opening is not request or self._views.get(page) is not view:
            raise Unavailable()
        view.controls.show(document, edits, exclusions)
        payload = self._read(page, view)
        view.shown = Rendered(page, payload, True)
        return view.shown

    def _read(self, page, view):
        actual = view.controls.read()
        if (self._blocked() or view.dirty or self._views.get(page) is not view or type(actual) is not str
                or actual != view.document or actual != view.request.document(page)
                or self._blocked() or self._views.get(page) is not view):
            raise Unavailable()
        payload = json.loads(actual.rsplit("\r\n", 1)[-1]).encode("utf-8")
        if payload != page.payload or payload != page.proposed.encode():
            raise Unavailable()
        return payload

    def _clear(self, page):
        self._owner_only()
        view = self._views.pop(page, None)
        if view is not None:
            view.confirmed = False
            view.shown = view.gesture = None
            view.document = ""
            view.controls.erase()

    def _cancel(self, page):
        self._owner_only()
        view = self._views.get(page)
        if view is not None:
            request = view.request
            request.flow.cancel(request.ticket)
            self._result(request.ticket, None)

    def _refresh(self, page):
        self._owner_only()
        view = self._views.get(page)
        if view is not None and view.shown is not None and not view.deciding:
            try:
                view.request.flow.refresh()
                if self._views.get(page) is view and view.request.document(page) != view.document:
                    raise Unavailable()
            except Exception:
                self._cancel(page)

    def _focus_lost(self, page):
        self._owner_only()
        view = self._views.get(page)
        if view is None:
            return
        view.focus_epoch += 1
        view.confirmed = False
        view.gesture = None
        try:
            view.controls.enable_approval(False)
        except Exception:
            self._cancel(page)

    def _confirmed(self, page):
        self._owner_only()
        view = self._views.get(page)
        if (view is None or view.shown is None or view.dirty or view.deciding or view.confirming
                or view.confirmed or self._opening is not None):
            return
        # Reading a control or rechecking evidence may dispatch a focus change.
        # A later activation must never complete that earlier confirmation.
        epoch = view.focus_epoch
        view.confirming = True
        try:
            view.request.flow.refresh()
            if self._views.get(page) is not view:
                return
            self._read(page, view)
            if view.focus_epoch != epoch or view.dirty:
                return
            view.controls.enable_approval(True)
            if self._views.get(page) is view and not self._blocked():
                view.confirmed = view.focus_epoch == epoch and not view.dirty
                if not view.confirmed:
                    view.controls.enable_approval(False)
        except Exception:
            self._cancel(page)
        finally:
            view.confirming = False

    def _dirty(self, page):
        self._owner_only()
        view = self._views.get(page)
        if view is not None:
            view.dirty = True
            self._focus_lost(page)

    def _edit(self, page, key, text):
        self._owner_only()
        view = self._views.get(page)
        if view is None or view.deciding or view.shown is None:
            return
        request = view.request
        self._dirty(page)
        try:
            if text is None:
                if not any(c.section == "items" and c.key == key for c in page.diff):
                    raise Unavailable()
                self._open(request, lambda: request.flow.exclude(page, key))
            else:
                self._open(request, lambda: request.flow.edit_failure(page, key, text))
        except Exception:
            request.flow.cancel(request.ticket)
            self._result(request.ticket, None)

    def _decide(self, page, choice):
        self._owner_only()
        view = self._views.get(page)
        if view is None or view.deciding or view.shown is None or self._opening is not None:
            return
        if choice is Decision.APPROVE and (view.confirming or not view.confirmed):
            if view.dirty:
                self._cancel(page)
            return
        request = view.request
        view.deciding = True
        try:
            view.controls.enable_approval(False)
            if choice is Decision.APPROVE:
                self._read(page, view)
                if not view.confirmed:
                    raise Unavailable()
            view.gesture = Gesture(view.shown, choice)
            outcome = request.flow.decide(page)
            if self._blocked():
                raise Unavailable()
        except Exception:
            self._cancel(page)
            request.flow.cancel(request.ticket)
            return
        if outcome is Outcome.APPROVED:
            self._final[request.ticket] = page
        try:
            self._result(request.ticket, outcome)
        except Exception:
            request.flow.cancel(request.ticket)
            raise Unavailable() from None
        finally:
            self._final.pop(request.ticket, None)

    def final_page(self, ticket: Ticket) -> Page:
        self._owner_only()
        if self._blocked() or ticket not in self._final:
            raise Unavailable()
        return self._final[ticket]

    def interrupt(self) -> None:
        self._owner_only()
        failed = False
        for page in tuple(self._views):
            try:
                self._cancel(page)
            except Exception:
                # The application callback or a control may have failed. Retire
                # every other review before reporting a single generic failure.
                failed = True
                try:
                    self._clear(page)
                except Exception:
                    pass
        if failed:
            raise Unavailable()

    def close(self) -> None:
        self._owner_only()
        if not self._closed:
            self._closed = True
            self._final.clear()
            try:
                self.interrupt()
            finally:
                if isinstance(self._factory, _WinFormsFactory):
                    self._factory.dispose()


class _WinFormsFactory:
    """Subscribe once per owner. A session event closes the gate before dispatching to the UI."""

    def __init__(self, owner, on_interrupt):
        from System import Action
        from System.Windows import Forms
        from Microsoft.Win32 import SystemEvents

        if owner.IsDisposed or not owner.IsHandleCreated or owner.InvokeRequired:
            raise Unavailable()
        self.owner, self.forms, self.action = owner, Forms, Action
        self._events = SystemEvents
        self._extra = on_interrupt
        self.stopped = Event()
        self._detach = []
        self._stop = None

    def start(self, stop):
        if self._stop is not None or self.stopped.is_set():
            raise Unavailable()
        self._stop = stop

        def on_owner():
            if self._stop is None:
                return
            try:
                self._stop()
            finally:
                if self._extra is not None:
                    self._extra()

        def interrupted(*_):
            self.stopped.set()
            if self.owner.InvokeRequired:
                if self.owner.IsHandleCreated and not self.owner.IsDisposed:
                    self.owner.BeginInvoke(self.action(on_owner))
            else:
                on_owner()

        try:
            for source, name in ((self._events, "SessionSwitch"), (self._events, "SessionEnding"),
                                 (self._events, "PowerModeChanged"), (self.owner, "FormClosing")):
                event = getattr(source, name)
                event += interrupted
                self._detach.append((source, name, interrupted))
        except Exception:
            self.dispose()
            raise Unavailable() from None

    def dispose(self):
        self.stopped.set()
        self._stop = None
        while self._detach:
            source, name, callback = self._detach.pop()
            try:
                event = getattr(source, name)
                event -= callback
            except Exception:
                # Any surviving handler has already been disarmed.
                pass

    def __call__(self, events):
        if self.stopped.is_set() or self.owner.InvokeRequired:
            raise Unavailable()
        return _WinFormsControls(self, events)


def winforms_factory(owner, *, on_interrupt=None):
    """Call on the existing pywebview WinForms thread with window.native, never via js_api."""
    return _WinFormsFactory(owner, on_interrupt)


class _WinFormsControls:
    """Ordinary EDIT controls only. No HTML, RTF, navigation, clipboard helpers or default approval."""

    def __init__(self, factory, events):
        from System.Drawing import Size

        self.factory, self.events = factory, events
        forms = factory.forms
        self._erased = False
        self._loading = False
        self._edits = {}
        self.form = form = forms.Form()
        form.Text = "BIO CE — Review project state"
        form.Size = Size(1040, 780)
        form.MinimumSize = Size(860, 640)
        form.StartPosition = forms.FormStartPosition.CenterParent
        form.ShowInTaskbar = False
        form.AcceptButton = None
        form.AutoScaleMode = forms.AutoScaleMode.Dpi
        self.timer = forms.Timer()
        self.timer.Interval = 1000

        def text_box(read_only):
            box = forms.TextBox()
            box.Multiline = True
            box.ReadOnly = read_only
            box.MaxLength = 1048576
            box.ShortcutsEnabled = False
            box.AllowDrop = False
            box.ScrollBars = forms.ScrollBars.Vertical
            box.WordWrap = True
            box.Dock = forms.DockStyle.Fill
            return box

        def button(text):
            control = forms.Button()
            control.AutoSize = True
            control.Text = text
            control.UseMnemonic = False
            return control

        def choices():
            box = forms.ComboBox()
            box.DropDownStyle = forms.ComboBoxStyle.DropDownList
            box.Width = 180
            box.DropDownWidth = 560
            return box

        self.document = text_box(True)
        self.editor = text_box(False)
        self.editor.ReadOnly = True
        self.editor.Dock = forms.DockStyle.Bottom
        self.editor.Height = 90
        self.edit_key, self.exclude_key = choices(), choices()
        self.confirm = button("I reviewed this entire revision · 전체 확인")
        self.confirm.TabStop = False
        self.approve = button("Approve entire revision · 이 개정 승인")
        self.approve.Enabled = False
        self.approve.TabStop = False
        self.reject = button("Reject")
        self.apply = button("Review edited failure")
        self.exclude = button("Exclude item change")
        self.apply.Enabled = self.exclude.Enabled = False
        tools = forms.FlowLayoutPanel()
        tools.Dock = forms.DockStyle.Bottom
        tools.AutoSize = True
        for item in (self.edit_key, self.apply, self.exclude_key, self.exclude):
            tools.Controls.Add(item)
        # Keep both actions in different fixed rows. A repeated click on the
        # confirmation control cannot land on the newly enabled approval.
        review = forms.FlowLayoutPanel()
        review.Dock = forms.DockStyle.Top
        review.AutoSize = True
        review.Controls.Add(self.confirm)
        actions = forms.FlowLayoutPanel()
        actions.Dock = forms.DockStyle.Bottom
        actions.AutoSize = True
        actions.Controls.Add(self.reject)
        actions.Controls.Add(self.approve)
        notice = forms.Label()
        notice.UseMnemonic = False
        notice.Text = ("Review all changes and the escaped text. Lines wrap. Edits require a new review.\r\n"
                       "If another app controls your desktop, reject this request and disable that control.")
        notice.Dock = forms.DockStyle.Top
        notice.Height = 54
        for control in (self.document, review, notice, tools, self.editor, actions):
            form.Controls.Add(control)

        def select(*_):
            if self._erased or self.edit_key.SelectedIndex < 0:
                return
            self._loading = True
            try:
                key = str(self.edit_key.SelectedItem)
                self.editor.Text = self._edits[key].replace("\n", "\r\n")
                self.editor.ClearUndo()
                self.editor.ReadOnly = False
                self.apply.Enabled = True
            finally:
                self._loading = False

        def changed(*_):
            if not self._loading and not self._erased:
                self.events.dirty()

        def edit(*_):
            if not self._erased and self.edit_key.SelectedIndex >= 0:
                key = str(self.edit_key.SelectedItem)
                body = str(self.editor.Text).replace("\r\n", "\n")
                self.events.edit(key, body)

        def exclude(*_):
            if not self._erased and self.exclude_key.SelectedIndex >= 0:
                self.events.exclude(str(self.exclude_key.SelectedItem))

        def choose_exclusion(*_):
            if not self._erased:
                self.exclude.Enabled = self.exclude_key.SelectedIndex >= 0

        def confirm(sender, args):
            if (not self._erased and self.confirm.Enabled and args.Button == forms.MouseButtons.Left
                    and args.Clicks == 1 and form.ContainsFocus and not self.factory.stopped.is_set()):
                self.events.confirmed()

        def focus_lost(*_):
            if not self._erased:
                self.events.focus_lost()

        def approve(sender, args):
            if (not self._erased and self.approve.Enabled and args.Button == forms.MouseButtons.Left
                    and args.Clicks == 1 and form.ContainsFocus and not self.factory.stopped.is_set()):
                self.events.approve()

        def reject(*_):
            if not self._erased:
                self.events.reject()

        def closing(*_):
            if not self._erased:
                self.events.close()

        def refresh(*_):
            if not self._erased:
                if self.factory.stopped.is_set():
                    self.events.interrupt()
                else:
                    self.events.refresh()

        self.edit_key.SelectedIndexChanged += select
        self.exclude_key.SelectedIndexChanged += choose_exclusion
        self.editor.TextChanged += changed
        self.apply.Click += edit
        self.exclude.Click += exclude
        # Enter, Space, a default button and programmatic PerformClick cannot approve.
        self.confirm.MouseClick += confirm
        self.approve.MouseClick += approve
        self.reject.Click += reject
        form.FormClosing += closing
        form.Activated += refresh
        form.Deactivate += focus_lost
        self.timer.Tick += refresh

    def show(self, document, edits, exclusions):
        self._edits = dict(edits)
        for key in self._edits:
            self.edit_key.Items.Add(key)
        for key in exclusions:
            self.exclude_key.Items.Add(key)
        self.document.Text = document
        self.document.Select(0, 0)
        self.document.ClearUndo()
        self.form.Show(self.factory.owner)
        if self._erased or self.factory.stopped.is_set():
            raise Unavailable()
        self.timer.Start()

    def read(self):
        # Read the native EDIT window itself, not a cached Python string or model property.
        import ctypes as c
        from ctypes import wintypes as w

        if (self._erased or self.factory.stopped.is_set() or self.form.InvokeRequired
                or self.form.IsDisposed or not self.form.Visible or not self.document.Visible
                or not self.document.IsHandleCreated or not self.document.ReadOnly
                or self.form.WindowState == self.factory.forms.FormWindowState.Minimized):
            raise Unavailable()
        user = c.WinDLL("user32", use_last_error=True)
        length = user.GetWindowTextLengthW
        length.argtypes, length.restype = (w.HWND,), c.c_int
        read = user.GetWindowTextW
        read.argtypes, read.restype = (w.HWND, w.LPWSTR, c.c_int), c.c_int
        handle = int(self.document.Handle.ToInt64())
        size = length(handle)
        if not 0 < size <= self.document.MaxLength:
            raise Unavailable()
        buffer = c.create_unicode_buffer(size + 1)
        try:
            if read(handle, buffer, size + 1) != size or self.factory.stopped.is_set():
                raise Unavailable()
            return buffer.value
        finally:
            c.memset(c.addressof(buffer), 0, c.sizeof(buffer))

    def enable_approval(self, enabled):
        if self._erased or self.factory.stopped.is_set():
            raise Unavailable()
        self.approve.Enabled = enabled
        self.confirm.Enabled = not enabled

    def erase(self):
        if self._erased:
            return
        self._erased = True
        self.events = None
        self._edits.clear()
        try:
            self.timer.Stop()
            self.form.Hide()
            for box in (self.document, self.editor):
                box.Clear()
                box.ClearUndo()
            self.edit_key.Items.Clear()
            self.exclude_key.Items.Clear()
        finally:
            try:
                self.timer.Dispose()
            finally:
                self.form.Dispose()
