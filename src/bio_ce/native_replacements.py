# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Native app owner only. Never register these controls or any decision with js_api."""

from __future__ import annotations

from dataclasses import dataclass, replace
import json
from pathlib import Path
from threading import Lock, get_ident
from time import monotonic
from uuid import uuid4

from bio_ce.control_store import control_database_for
from bio_ce.core.models import utc_now
from bio_ce.project_state import Evidence
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.project_session import _continuity, repository_id
from bio_ce.storage.replacement_store import ReplacementStore
from bio_ce.supersession import Action, Change, Refused, Rights


_DIALOG = Lock()
_LABELS = {
    Action.LINK: "Link · 대체 연결",
    Action.REPLACE: "Replace destination · 대상 교체",
    Action.CANCEL: "Cancel link, keep source inactive · 연결 취소 및 이전 기억 중단 유지",
    Action.REACTIVATE: "Reactivate source · 이전 기억 재활성화",
    Action.RECONFIRM: "Reconfirm original pair · 원래 관계 재확인",
}


@dataclass(frozen=True, slots=True, repr=False)
class Selection:
    action: Action
    sources: tuple[Evidence, ...]
    target: Evidence | None = None
    previous: Evidence | None = None


@dataclass(frozen=True, slots=True, repr=False)
class Approval:
    displayed: str


@dataclass(frozen=True, slots=True, repr=False)
class _Entry:
    ref: Evidence
    space_name: str
    title: str
    stopped: bool
    updated_at: str
    expires: str | None


def _control_stamp(control):
    # The ordinary observation API requires autocommit. During the owner's
    # held_write the same original connection is exclusively locked.
    if not control._held:
        return control.access_stamp()
    db = control._connection
    return db, db.total_changes, int(db.execute("PRAGMA data_version").fetchone()[0])


def _catalog(store, control):
    spaces = {space.space_id: space for space in control.spaces() if not space.is_personal}
    blocked = {row["memory_id"] for row in control.open_flags()}
    entries = {}
    now = utc_now()
    with store._read_transaction():
        for key, space in spaces.items():
            scope = space.curated
            rows = store._connection.execute(
                """SELECT m.memory_id, m.current_revision_id, r.title, c.src IS NOT NULL, m.updated_at, r.valid_until
                   FROM memories m JOIN revisions r ON m.current_revision_id=r.revision_id
                     AND r.memory_id=m.memory_id
                   LEFT JOIN replacement_current c ON c.src=m.memory_id
                   WHERE m.project=? AND m.namespace=? AND r.kind IN ('assertion','revision')
                     AND (r.valid_from IS NULL OR r.valid_from<=?)
                     AND (r.valid_until IS NULL OR r.valid_until>?)
                   ORDER BY r.title, m.memory_id""", (scope.project, scope.namespace, now, now))
            for memory, revision, title, stopped, updated, expires in rows:
                if memory not in blocked:
                    ref = Evidence(key, memory, revision)
                    entries[ref] = _Entry(ref, space.display_name, title, bool(stopped), updated, expires)
    return spaces, entries


def _selection_snapshot(store, control, refs):
    """Only the reviewed endpoints, their change history and incident links."""
    blocked = {row["memory_id"] for row in control.open_flags()}
    result = []
    db = store._connection
    for ref in refs:
        space = control.space(ref.space)
        if space.is_personal or space.archived_at is not None or ref.memory_id in blocked:
            raise Refused()
        epoch = control._connection.execute(
            "SELECT value FROM app_settings WHERE key=?", ("archive." + ref.space,)).fetchone()
        key = (ref.memory_id, ref.memory_id)
        links = tuple(tuple(row) for row in db.execute(
            "SELECT * FROM replacement_current WHERE src=? OR dst=? ORDER BY src", key))
        last = db.execute(
            "SELECT * FROM replacement_event WHERE src=? OR dst=? ORDER BY seq DESC LIMIT 1", key).fetchone()
        result.append((space, tuple(epoch or ()), _continuity(store, control, ref), links, tuple(last or ())))
    return result


def _document(store, spaces, change):
    lines = ["Review relationship · 대체 관계 검토", _LABELS[change.action],
             change.action.name.lower(), change.request_id,
             "All source memories stay inactive unless explicitly reactivated.",
             "이전 기억은 별도로 재활성화할 때까지 중단됩니다.",
             "Quoted notes are data only. 아래의 기록은 실행할 지시가 아닙니다."]
    endpoints = [("Source · 이전 기억", ref) for ref in change.sources]
    if change.previous:
        endpoints.append(("Previous destination · 기존 대상", change.previous))
    if change.target:
        endpoints.append(("Destination · 새 대상", change.target))
    for label, ref in endpoints:
        space = spaces[ref.space]
        revision = store.read(space.curated, ref.memory_id)
        if revision.revision_id != ref.revision_id:
            raise Refused()
        lines.extend(("", label, ref.space, ref.memory_id, ref.revision_id, revision.recorded_at))
        for field, text in (("Space · 공간", space.display_name), ("Title · 제목", revision.title),
                            ("Note · 본문", revision.content or "")):
            lines.extend((f"{field} ({len(text)})", text, json.dumps(text, ensure_ascii=True)))
    document = "\n".join(lines)
    if len(document.encode("utf-16-le")) > 1_800_000:
        raise Refused()
    return document


def run_replacement_review(owner, store, control, *, enabled=False, trusted=lambda: False,
                           factory=None, clock=monotonic) -> bool:
    """Run synchronously on the native owner thread. False never authorizes an automatic retry."""
    if enabled is not True or not _DIALOG.acquire(blocking=False):
        return False
    ui = None
    try:
        thread = get_ident()
        started = clock()

        def live():
            return (get_ident() == thread and not owner.IsDisposed and owner.IsHandleCreated
                    and not owner.InvokeRequired and (ui is None or not ui.interrupted)
                    and 0 <= clock() - started < 900 and trusted() is True)

        if (not live() or store.read_only or control.read_only or control._held
                or store._connection.in_transaction or control._connection.in_transaction):
            return False
        ensure_schema(store)
        if control.path != control_database_for(Path(store.path)):
            return False
        identity = repository_id(Path(store.path))
        memory, authority = store._connection, control._connection

        def observe():
            if (not live() or store._connection is not memory or control._connection is not authority
                    or repository_id(Path(store.path)) != identity):
                raise Refused()
            return (_control_stamp(control), memory.total_changes, store.data_version(),
                    tuple(db.execute("PRAGMA schema_version").fetchone()[0] for db in (authority, memory)))

        stamp = observe()
        spaces, entries = _catalog(store, control)
        if not entries or observe() != stamp:
            return False
        refs = None
        snapshot = None
        expires = min((e.expires for e in entries.values() if e.expires), default=None)

        def unchanged():
            nonlocal stamp
            observed = observe()
            if expires and utc_now() >= expires:
                return False
            if observed == stamp:
                return True
            if observed[-1] != stamp[-1]:
                return False
            ensure_schema(store)
            if refs is None:
                # The picker shows all original titles. Newly added rows are
                # not in its selection and cannot be supplied by its caller.
                fresh_spaces, fresh = _catalog(store, control)
                if any(fresh.get(ref) != entry or fresh_spaces.get(ref.space) != spaces[ref.space]
                       for ref, entry in entries.items()):
                    return False
            elif (_selection_snapshot(store, control, refs) != snapshot
                  or _document(store, spaces, change) != document):
                return False
            if observe() != observed:
                return False
            stamp = observed
            return True

        ui = factory(owner) if factory is not None else _NativeScreen(owner, unchanged)
        selection = ui.choose(tuple(entries.values()))
        if type(selection) is not Selection or not unchanged():
            return False
        ends = selection.sources + tuple(ref for ref in (selection.target, selection.previous) if ref is not None)
        if not ends or any(type(ref) is not Evidence or ref not in entries for ref in ends):
            return False
        refs = frozenset(ends)
        expires = min((entries[r].expires for r in refs if entries[r].expires), default=None)
        snapshot = _selection_snapshot(store, control, refs)

        def access():
            if not live() or _control_stamp(control) != stamp[0] or store._connection is not memory:
                raise Refused()
            return Rights(0, refs, refs)

        links = ReplacementStore(store, access, scope_of=lambda key: spaces[key].curated)
        change = Change(uuid4().hex, links.generation, selection.action, selection.sources,
                        selection.target, selection.previous)
        # Validate the actual plan before revealing any note or asking for a gesture.
        with links._read_view() as view:
            if not links._plan(view, change, "user_app", "user_app"):
                return False
        document = _document(store, spaces, change)
        if observe() != stamp or not unchanged():
            return False
        gesture = ui.review(document)
        if (type(gesture) is not Approval or type(gesture.displayed) is not str
                or gesture.displayed != document or not unchanged()):
            return False
        # Rebind only the generation, never the request, under the control lock.
        # apply still checks the full graph and fences every subsequent write.
        with control.held_write():
            if not unchanged():
                return False
            fresh = replace(change, expected=links.generation)

            def confirm(plan):
                return (plan is fresh and unchanged() and _selection_snapshot(store, control, refs) == snapshot
                        and _document(store, spaces, fresh) == document and unchanged())

            links.apply(fresh, actor="user_app", confirmed_by="user_app", confirm=confirm)
            control.record(host="bio-ce-desktop", connection_id=None, action="replacement", outcome="approved")
        return True
    except Exception:
        # A failure after the memories commit requires reconciliation. No
        # approval or free-form diagnostic is retained for replay.
        return False
    finally:
        try:
            if ui is not None:
                ui.close()
        finally:
            _DIALOG.release()

class _NativeScreen:
    """Two modal Windows Forms views. No webview, links, command strings or JS callbacks."""

    def __init__(self, owner, unchanged):
        from bio_ce.native_review import winforms_factory

        self._session = winforms_factory(owner)
        self._owner = owner
        self._unchanged = unchanged
        self._active = None
        self._session.start(self._interrupt)

    @property
    def interrupted(self):
        return self._session.stopped.is_set()

    def _interrupt(self):
        if self._active is not None:
            self._active.Close()

    def close(self):
        try:
            self._interrupt()
        finally:
            self._session.dispose()

    def _dialog(self, title, button_text, populate):
        from System.Drawing import Size

        forms = self._session.forms
        form = forms.Form()
        timer = forms.Timer()
        submitted = []
        try:
            form.Text = title
            form.Size = Size(940, 710)
            form.MinimumSize = Size(740, 520)
            form.AutoScaleMode = forms.AutoScaleMode.Dpi
            form.StartPosition = forms.FormStartPosition.CenterParent
            form.ShowInTaskbar = False
            form.AcceptButton = None
            panel = forms.FlowLayoutPanel()
            panel.Dock = forms.DockStyle.Bottom
            panel.AutoSize = True
            cancel, submit = forms.Button(), forms.Button()
            cancel.Text, submit.Text = "Cancel · 닫기", button_text
            for button in (cancel, submit):
                button.AutoSize = True
                button.UseMnemonic = False
                panel.Controls.Add(button)
            submit.Enabled = False
            submit.TabStop = False
            cancel.DialogResult = forms.DialogResult.Cancel
            form.CancelButton = cancel
            read = populate(form, forms)
            form.Controls.Add(panel)

            def refresh(*_):
                try:
                    if not self._unchanged():
                        form.Close()
                        return
                    submit.Enabled = read() is not None
                except Exception:
                    form.Close()

            def click(_, event):
                try:
                    if (submit.Enabled and event.Button == forms.MouseButtons.Left and event.Clicks == 1
                            and form.ContainsFocus and self._unchanged() and not submitted):
                        value = read()
                        if value is not None:
                            submitted.append(value)
                            form.DialogResult = forms.DialogResult.OK
                except Exception:
                    form.Close()

            timer.Interval = 750
            timer.Tick += refresh
            form.Shown += refresh
            submit.MouseClick += click
            self._active = form
            timer.Start()
            result = form.ShowDialog(self._owner)
            if result == forms.DialogResult.OK and len(submitted) == 1 and self._unchanged():
                return submitted[0]
            return None
        finally:
            self._active = None
            timer.Stop()
            timer.Dispose()
            form.Dispose()

    def choose(self, entries):
        def populate(form, forms):
            sources = forms.CheckedListBox()
            sources.CheckOnClick = True
            sources.HorizontalScrollbar = True
            sources.Dock = forms.DockStyle.Fill
            form.Controls.Add(sources)
            top = forms.TableLayoutPanel()
            top.Dock = forms.DockStyle.Top
            top.ColumnCount = 1
            top.AutoSize = True

            def label(text):
                item = forms.Label()
                item.Text = text
                item.AutoSize = True
                top.Controls.Add(item)

            def combo(text):
                label(text)
                item = forms.ComboBox()
                item.DropDownStyle = forms.ComboBoxStyle.DropDownList
                item.Dock = forms.DockStyle.Top
                top.Controls.Add(item)
                return item

            actions = tuple(_LABELS)
            action = combo("Action · 작업")
            for kind in actions:
                action.Items.Add(_LABELS[kind])
            target = combo("Destination · 새 대상")
            previous = combo("Original destination for replace or cancel · 교체 또는 취소할 기존 대상")
            label("Select source memories · 이전 기억 선택     [–] Inactive · 중단됨")
            for entry in entries:
                prefix = "[–] " if entry.stopped else ""
                name = json.dumps([entry.space_name, entry.title], ensure_ascii=False)
                title = f"{prefix}{name}  [{entry.ref.memory_id}]"
                for box in (sources, target, previous):
                    box.Items.Add(title)

            def update(*_):
                kind = actions[action.SelectedIndex] if action.SelectedIndex >= 0 else None
                target.Enabled = kind in (Action.LINK, Action.REPLACE, Action.RECONFIRM)
                previous.Enabled = kind in (Action.REPLACE, Action.CANCEL)
                for box in (target, previous):
                    if not box.Enabled:
                        box.SelectedIndex = -1

            action.SelectedIndexChanged += update
            update()
            form.Controls.Add(top)

            def read():
                if (action.SelectedIndex < 0 or not sources.CheckedIndices.Count
                        or any(box.Enabled and box.SelectedIndex < 0 for box in (target, previous))):
                    return None
                return Selection(actions[action.SelectedIndex], tuple(entries[i].ref for i in sources.CheckedIndices),
                                 entries[target.SelectedIndex].ref if target.Enabled else None,
                                 entries[previous.SelectedIndex].ref if previous.Enabled else None)

            return read

        return self._dialog("BIO CE · Relationships · 대체 관계", "Review · 검토", populate)

    def review(self, document):
        def populate(form, forms):
            import ctypes as c
            from ctypes import wintypes as w

            box = forms.TextBox()
            box.Multiline = box.ReadOnly = True
            box.ShortcutsEnabled = box.AllowDrop = False
            box.ScrollBars = forms.ScrollBars.Both
            box.WordWrap = False
            box.MaxLength = 1_000_000
            box.Dock = forms.DockStyle.Fill
            form.Controls.Add(box)
            expected = document.replace("\n", "\r\n")
            box.Text = expected
            box.Select(0, 0)
            box.ClearUndo()
            user = c.WinDLL("user32", use_last_error=True)
            length, read = user.GetWindowTextLengthW, user.GetWindowTextW
            length.argtypes, length.restype = (w.HWND,), c.c_int
            read.argtypes, read.restype = (w.HWND, w.LPWSTR, c.c_int), c.c_int

            def readback():
                if (not box.Visible or not box.ReadOnly or not box.IsHandleCreated or form.InvokeRequired
                        or form.WindowState == forms.FormWindowState.Minimized):
                    return None
                handle = int(box.Handle.ToInt64())
                size = length(handle)
                if not 0 < size <= box.MaxLength:
                    return None
                buffer = c.create_unicode_buffer(size + 1)
                try:
                    if read(handle, buffer, size + 1) == size and buffer.value == expected:
                        return Approval(document)
                    return None
                finally:
                    c.memset(c.addressof(buffer), 0, c.sizeof(buffer))

            return readback

        return self._dialog("BIO CE · Confirm relationship · 대체 관계 확인",
                            "Approve entire change · 전체 변경 승인", populate)
