# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Local owner-only management of approved history. No host, webview or automatic actions."""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
from threading import current_thread, local
import time

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.handoff_review import _visible
from bio_ce.native_review import _bounded, _source_text
from bio_ce.state_drafts import Unavailable
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.project_session import repository_id, require_evidence
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from bio_ce.storage.state_ledger import StateLedger, StateUnavailable


@dataclass(frozen=True, slots=True, repr=False)
class Selection:
    action: str
    revision: str


@dataclass(frozen=True, slots=True, repr=False)
class Entry:
    revision: str
    current: bool
    action: str
    document: str | None


_ACTIONS = {
    "withdraw": "Withdraw current state / 현재 상태 철회",
    "restore": "Restore this revision as a new state / 이 이력을 새 상태로 복구",
    "erase": "Permanently erase all state history / 모든 상태 이력 완전 삭제",
}
_BUSY = local()


def _require(value):
    if not value:
        raise Unavailable()


def _stamp(store, control):
    return tuple((db, db.total_changes, db.execute("PRAGMA data_version").fetchone()[0])
                 for db in (control._connection, store._connection))


def _entry(ledger, control, space, chain, revision):
    _require(type(revision) is str and re.fullmatch(r"s[0-9a-f]{32}-[0-8]-(?:[0-9]|[1-3][0-9]|4[0-8])", revision))
    current = revision == chain[0]
    try:
        row = ledger._load(chain, revision)
        # Owner history is structural. Policy is reapplied only on a request
        # to publish an earlier revision as a newly confirmed state.
        _require(not row.filtered and (row.state is None) == (row.action == "withdraw"))
        if row.state is not None:
            rows = require_evidence(ledger.store, control, space, row.state)
            evidence = _source_text(rows, None, row.state)
    except (StateUnavailable, Unavailable):
        # Never replace the head with an empty state or show a partial historical value.
        return Entry(revision, current, "unavailable", None)
    label = "Current / 현재" if current else "History only / 과거 이력"
    lines = [label, revision, row.action, row.recorded_at,
             f"Author / 작성자: {row.author}   Editor / 편집자: {row.editor}   Confirmed / 승인: {row.confirmed_by}"]
    if row.state is None:
        lines.append("Withdrawn / 철회됨")
    else:
        payload = row.state.encode()
        text = payload.decode("utf-8")
        lines.extend((f"UTF-8 ({len(payload)} bytes)", _visible(text), "Escaped / 이스케이프",
                      json.dumps(text, ensure_ascii=True)))
        if evidence:
            lines.append(evidence)
    return Entry(revision, current, row.action, _bounded("\r\n".join(lines)))


def _review_document(space, head, selected, action):
    lines = [_ACTIONS[action], _visible(json.dumps(space.display_name, ensure_ascii=False)), space.space_id,
             "Current revision / 현재 개정", head.revision]
    if action == "erase":
        _require(selected == head)
        lines.extend(("This removes every state revision in this space. Existing backups remain.",
                      "이 공간의 상태와 과거 이력을 모두 삭제합니다. 기존 백업은 남습니다."))
    elif action == "restore":
        _require(head.action == "withdraw" and not selected.current and selected.document
                 and selected.action in ("approve", "restore"))
        lines.append("Restoring this revision also confirms its evidence. / 복구하면 이 개정의 근거도 함께 확인합니다.")
        lines.append(selected.document)
    else:
        # Identify the exact target without copying old text into the withdrawal prompt.
        _require(action == "withdraw" and selected == head and head.document
                 and head.action in ("approve", "restore"))
    return _bounded("\r\n".join(lines))


def run_state_review(owner, store: SQLiteMemoryStore, control: ControlStore, *, enabled=False,
                     trusted=lambda: False, factory=None, clock=time.monotonic) -> str:
    """Open at most one owner dialog. The caller must explicitly enable and supply live trust."""
    if enabled is not True or getattr(_BUSY, "active", False):
        return "UNAVAILABLE"
    _BUSY.active = True
    screen = None
    committing = False
    try:
        thread = current_thread()
        start = last = clock()
        _require(type(start) in (int, float) and math.isfinite(start))
        path = Path(store.path)
        _require(control.path == control_database_for(path) and not store.read_only and not control.read_only)
        _require(not store._connection.in_transaction and not control._connection.in_transaction)
        identity = repository_id(path)
        stamp = _stamp(store, control)

        def live():
            nonlocal last
            _require(current_thread() is thread and not owner.InvokeRequired
                     and owner.IsHandleCreated and not owner.IsDisposed and trusted() is True)
            now = clock()
            _require(type(now) in (int, float) and last <= now < start + 900)
            last = now
            _require(repository_id(path) == identity)
            _require(screen is None or screen.active() is True)

        def check():
            live()
            _require(_stamp(store, control) == stamp)

        check()
        ensure_schema(store)
        choices = {s.space_id: s for s in control.spaces() if not s.is_personal and s.archived_at is None}
        screen = factory(owner) if factory is not None else _Forms(owner, check)
        check()
        sid = screen.select_space(tuple((key, s.display_name) for key, s in choices.items()))
        if sid is None:
            return "CLOSED"
        check()
        _require(type(sid) is str and sid in choices)
        space = choices[sid]
        ledger = StateLedger(store, sid)
        chain = ledger._chain()
        entries = tuple(_entry(ledger, control, space, chain, rev) for rev in chain)
        if isinstance(screen, _Forms):
            # A validity interval can end without a database write. Revalidate
            # the visible revision on activation, on timer ticks and on input.
            def visible(index):
                check()
                if entries:
                    _require(_entry(ledger, control, space, chain, chain[index]) == entries[index])
                check()

            screen.visible = visible
        check()
        choice = screen.choose(entries)
        if choice is None:
            return "CLOSED"
        check()
        _require(type(choice) is Selection and type(choice.action) is str and choice.action in _ACTIONS
                 and type(choice.revision) is str and choice.revision in chain)
        action = choice.action
        selected = entries[chain.index(choice.revision)]
        document = _review_document(space, entries[0], selected, action)
        if action == "restore":
            # A restore is a new approval. Refuse a blocked source before
            # displaying a confirmation. StateLedger.restore checks again under lock.
            screened = ledger.revision(selected.revision)
            _require(screened.revision == selected.revision and screened.action == selected.action
                     and not screened.filtered and screened.state is not None)
        if isinstance(screen, _Forms):
            screen.visible = lambda _: visible(chain.index(choice.revision))
        check()
        if screen.confirm(action, document) is not True:
            return "CLOSED"
        _require(screen.read() == document)
        check()
        # The owner does not borrow an AI grant. Re-read the exact native selection and
        # current evidence inside both writer locks, after all modal callbacks return.
        with control.held_write(), store.together():
            check()
            _require(control.space(sid) == space and ledger._chain() == chain)
            ensure_schema(store)
            head = _entry(ledger, control, space, chain, chain[0])
            target = head if selected.current else _entry(ledger, control, space, chain, selected.revision)
            _require(head == entries[0] and target == selected)
            _require(_review_document(space, head, target, action) == document)
            check()
            if action == "erase":
                _require(store._connection.execute("PRAGMA secure_delete").fetchone()[0] == 1)
                ledger.erase(head.revision)
            elif action == "withdraw":
                ledger.withdraw(head.revision)
            else:
                ledger.restore(head.revision, target.revision)
            live()
            committing = True
        if action == "erase":
            try:
                return "ERASED" if store.checkpoint(wait=False) else "CHECKPOINT_PENDING"
            except Exception:
                return "CHECKPOINT_PENDING"
        return "WITHDRAWN" if action == "withdraw" else "RESTORED"
    except Exception:
        return "UNKNOWN" if committing else "UNAVAILABLE"
    finally:
        try:
            if screen is not None:
                screen.close()
        except Exception:
            pass
        _BUSY.active = False


class _Forms:
    """Modal WinForms on the existing owner thread. No default approval or clipboard commands."""

    def __init__(self, owner, check):
        from bio_ce.native_review import winforms_factory

        self.owner, self.check = owner, check
        self.visible = lambda _: check()
        self.guard = winforms_factory(owner)
        self.forms = self.guard.forms
        self.dialog = None
        self.readback = None
        self.guard.start(self.interrupt)

    def interrupt(self):
        if self.dialog is not None and not self.dialog.IsDisposed:
            self.dialog.Close()

    def active(self):
        return not self.guard.stopped.is_set()

    def close(self):
        self.readback = None
        try:
            self.interrupt()
        finally:
            self.guard.dispose()

    def read(self):
        return self.readback

    def select_space(self, spaces):
        labels = [f"{_visible(json.dumps(name, ensure_ascii=False))}  [{key}]" for key, name in spaces]
        return self._dialog("Project / 프로젝트", labels, lambda i: "", [("Open / 열기", lambda i: spaces[i][0])])

    def choose(self, entries):
        if not entries:
            self._dialog("Approved state / 승인 상태", [], lambda i: "No approved state / 승인 상태 없음", [])
            return None
        labels = [("Current / 현재" if item.current else "History / 과거") + f" · {item.action} · {item.revision}"
                  for item in entries]
        def document(i):
            return entries[i].document or "Unavailable evidence / 근거를 확인할 수 없습니다."

        def buttons(i):
            head, item = entries[0], entries[i]
            if i == 0:
                return (["withdraw"] if head.action in ("approve", "restore") else []) + ["erase"]
            return ["restore"] if head.action == "withdraw" and item.action in ("approve", "restore") else []

        actions = [(_ACTIONS[key], lambda i, key=key: Selection(key, entries[i].revision)) for key in _ACTIONS]
        return self._dialog("Approved history / 승인 이력", labels, document, actions,
                            allowed=lambda i, n: tuple(_ACTIONS)[n] in buttons(i))

    def confirm(self, action, document):
        return self._dialog("Confirm / 최종 확인", [], lambda i: document,
                            [(_ACTIONS[action], lambda i: True)]) is True

    def _dialog(self, title, labels, document, actions, *, allowed=lambda i, n: True):
        forms = self.forms
        form = self.dialog = forms.Form()
        form.Text, form.Width, form.Height = title, 920, 650
        form.StartPosition = forms.FormStartPosition.CenterParent
        form.ShowInTaskbar = False
        box = forms.TextBox()
        box.Multiline, box.ReadOnly, box.ShortcutsEnabled, box.AllowDrop = True, True, False, False
        box.ContextMenuStrip = forms.ContextMenuStrip()
        box.MaxLength = 1048576
        box.ScrollBars, box.Dock = forms.ScrollBars.Vertical, forms.DockStyle.Fill
        picker = forms.ComboBox()
        picker.DropDownStyle = forms.ComboBoxStyle.DropDownList
        picker.Dock = forms.DockStyle.Top
        picker.Visible = bool(labels)
        for label in labels:
            picker.Items.Add(label)
        bar = forms.FlowLayoutPanel()
        bar.Dock, bar.AutoSize = forms.DockStyle.Bottom, True
        cancel = forms.Button()
        cancel.Text, cancel.AutoSize, cancel.DialogResult = "Cancel / 취소", True, forms.DialogResult.Cancel
        bar.Controls.Add(cancel)
        form.CancelButton = cancel
        form.AcceptButton = None
        buttons = []
        choice = []
        timer = forms.Timer()
        timer.Interval = 500

        def index():
            return picker.SelectedIndex if labels else 0

        def refresh(*_):
            try:
                i = index()
                self.visible(i)
                if i < 0 or str(box.Text) != document(i):
                    raise Unavailable()
            except Exception:
                self.guard.stopped.set()
                self.interrupt()

        def show(*_):
            i = index()
            if i < 0:
                return
            try:
                self.visible(i)
            except Exception:
                self.guard.stopped.set()
                self.interrupt()
                return
            box.Text = document(i)
            box.ClearUndo()
            box.Select(0, 0)
            for n, button in enumerate(buttons):
                button.Enabled = allowed(i, n) and str(box.Text) == document(i)

        def handler(n, operation):
            def click(sender, event):
                if (event.Button != forms.MouseButtons.Left or event.Clicks != 1 or choice
                        or not form.ContainsFocus or not sender.Enabled):
                    return
                refresh()
                if not self.active() or index() < 0 or not allowed(index(), n):
                    return
                self.readback = str(box.Text)
                choice.append(operation(index()))
                form.Close()
            return click

        try:
            for n, (label, operation) in enumerate(actions):
                button = forms.Button()
                button.Text, button.AutoSize, button.TabStop = label, True, False
                button.UseMnemonic = False
                button.MouseClick += handler(n, operation)
                buttons.append(button)
                bar.Controls.Add(button)
            for control in (box, picker, bar):
                form.Controls.Add(control)
            picker.SelectedIndexChanged += show
            if labels:
                picker.SelectedIndex = 0
            show()
            timer.Tick += refresh
            form.Activated += refresh
            self.check()
            timer.Start()
            form.ShowDialog(self.owner)
            return choice[0] if choice and self.active() else None
        finally:
            self.dialog = None
            timer.Stop()
            timer.Dispose()
            box.Clear()
            box.ClearUndo()
            picker.Items.Clear()
            box.ContextMenuStrip.Dispose()
            form.Dispose()
