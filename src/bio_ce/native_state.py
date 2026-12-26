# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Local owner-only management of approved history. No host, webview or automatic actions."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from threading import current_thread, local
import time

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.handoff_review import _visible
from bio_ce.native_review import _bounded, _source_text
from bio_ce.project_state import Evidence
from bio_ce.state_drafts import Unavailable
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.project_session import _continuity, repository_id, require_evidence
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from bio_ce.storage.state_ledger import StateLedger, StateUnavailable
from bio_ce.supersession import Refused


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
    read_only: bool = False
    impaired: bool = False


_ACTIONS = {
    "withdraw": "Withdraw current state / 현재 상태 철회",
    "restore": "Restore this revision as a new state / 이 이력을 새 상태로 복구",
    "erase": "Permanently erase all state history / 모든 상태 이력 완전 삭제",
}
_BUSY = local()
# The owner's answer in place of a space ID. Archived spaces are listed only after it.
ARCHIVED = object()
_EVIDENCE_CHANGED = ("Evidence changed / 근거 변경\r\n"
                     "Withdraw this revision without displaying its contents. History will be kept.\r\n"
                     "본문을 표시하지 않고 이 개정을 철회합니다. 이력은 유지됩니다.")
_LOSS_WARNING = ("Even with a deletion marker, BIO CE cannot tell if deletion or damage caused this loss. "
                 "This revision remains unavailable. Withdrawal preserves the audit trail.\r\n"
                 "근거 완전 삭제 표식과 항목 누락만으로는 실제 삭제와 손상을 구별할 수 없습니다. "
                 "이 개정은 계속 사용할 수 없으며 철회해도 감사 기록은 남습니다.")
_EVIDENCE_ERASED = ("Missing evidence / 근거 누락\r\n"
                    "Withdraw without displaying or restoring the text.\r\n"
                    "본문을 표시하거나 복구하지 않고 이 개정을 철회합니다.\r\n" + _LOSS_WARNING)
_SPACE_ARCHIVED = ("Archived space / 보관한 공간\r\n"
                   "Withdraw this revision without displaying its contents. "
                   "The space stays archived and history will be kept. "
                   "A revision whose evidence was permanently deleted cannot be restored.\r\n"
                   "본문을 표시하지 않고 이 개정을 철회합니다. 공간은 보관 상태로 두고 이력은 유지됩니다. "
                   "근거를 완전히 삭제한 개정은 복구할 수 없습니다.")
_NOTICES = {"stale": _EVIDENCE_CHANGED, "erased": _EVIDENCE_ERASED, "archived": _SPACE_ARCHIVED}


def _require(value):
    if not value:
        raise Unavailable()


def _stamp(store, control):
    return tuple((db, db.total_changes, db.execute("PRAGMA data_version").fetchone()[0],
                  db.execute("PRAGMA schema_version").fetchone()[0])
                 for db in (control._connection, store._connection))


def _space_epoch(control, sid):
    return tuple(control._connection.execute(
        "SELECT value FROM app_settings WHERE key=?", ("archive." + sid,)).fetchone() or ())


def _history_snapshot(ledger, control):
    """Pin this space's history, including references redacted from stale entries."""
    db = ledger.store._connection
    sid = ledger.space
    revisions = tuple(tuple(row) for row in db.execute(
        "SELECT * FROM state_revision WHERE space=? ORDER BY rev", (sid,)))
    parts = []
    memories = set()
    for row in db.execute(
            """SELECT p.* FROM state_part p JOIN state_revision r ON r.rev=p.rev
               WHERE r.space=? ORDER BY p.rev,p.section,p.pos""", (sid,)):
        # Keep no separate copy of historical text in the change detector.
        parts.append((row["rev"], row["section"], row["pos"], sha256(row["fragment"]).digest(),
                      row["memory"], row["evidence_rev"], row["invalid"]))
        if row["memory"] is not None:
            memories.add(row["memory"])
    refs = []
    for key in sorted(memories):
        # A stale head can name an old revision. Track today's actual revision
        # as well, even when another change would leave its warning identical.
        current = db.execute(
            "SELECT project,namespace,current_revision_id FROM memories WHERE memory_id=?", (key,)).fetchone()
        continuity = _continuity(ledger.store, control, Evidence(sid, key, current[2])) if current else None
        edge = db.execute("SELECT * FROM replacement_current WHERE src=?", (key,)).fetchone()
        event = db.execute("SELECT seq FROM replacement_event WHERE src=? ORDER BY seq DESC LIMIT 1",
                           (key,)).fetchone()
        refs.append((key, tuple(current or ()), continuity, tuple(edge or ()), tuple(event or ())))
    return control.space(sid), _space_epoch(control, sid), ledger._chain(), revisions, parts, refs


def _retired_source(ledger, control, space, parts):
    """Prove expiry or an approved replacement, never infer either from a failed read."""
    from bio_ce.core.models import normalize_timestamp
    from bio_ce.project_state import Evidence
    from bio_ce.storage.project_restore import _relations, _spaces
    from bio_ce.storage.replacement_store import ReplacementStore
    from bio_ce.supersession import Rights

    refs = frozenset(Evidence(space.space_id, p["memory"], p["evidence_rev"])
                     for p in parts if p["invalid"] == 0)
    if not refs:
        return False
    rights = Rights(0, refs, frozenset())
    links = ReplacementStore(ledger.store, lambda: rights, scope_of={space.space_id: space.curated}.__getitem__)
    retired = checked_graph = False
    with links._read_view() as view:
        for ref in refs:
            source = view.db.execute(
                """SELECT r.valid_from,r.valid_until FROM memories m JOIN revisions r
                     ON m.memory_id=r.memory_id AND m.current_revision_id=r.revision_id
                   WHERE m.memory_id=? AND m.project=? AND m.namespace=? AND r.revision_id=?
                     AND r.kind IN ('assertion','revision')""",
                (ref.memory_id, space.curated.project, space.curated.namespace, ref.revision_id)).fetchone()
            _require(source is not None)
            start, end = (normalize_timestamp(value, "validity") for value in source)
            _require(not start or (start <= view.now and (not end or start < end)))
            expired = end is not None and end <= view.now
            _require(view.eligible(ref) == (not expired))
            # current_checked short-circuits expired rows; still verify their projection.
            edge = view.edge(ref.memory_id)
            if edge is not None:
                if not checked_graph:
                    _relations(view.db, _spaces(control._connection))
                    checked_graph = True
                if edge["event_seq"] is None:
                    # An intact cancellation proves why the source is stopped. Permanently deleting its
                    # replacement removes every shared event, leaving no event or an earlier reactivation.
                    last = view.db.execute(
                        "SELECT action,space,src_rev FROM replacement_event WHERE src=? ORDER BY seq DESC LIMIT 1",
                        (ref.memory_id,)).fetchone()
                    _require(last is None or last["action"] == "reactivate"
                             or tuple(last) == ("cancel", space.space_id, ref.revision_id))
                else:
                    _require(edge["space"] == space.space_id and edge["src_rev"] == ref.revision_id)
                    ledger._check_reference(edge["dst"], edge["dst_rev"], stale=not edge["usable"])
            retired = retired or expired or edge is not None
    return retired


def _erased(ledger, revision):
    """A marker is only a hint. The ledger must also verify item loss and every surviving record."""
    return ledger.store._connection.execute(
        "SELECT impaired FROM state_revision WHERE rev=? AND space=?", (revision, ledger.space)).fetchone()[0] == 1


def _cited_parts(ledger, revision):
    return ledger.store._connection.execute(
        "SELECT memory,evidence_rev,invalid FROM state_part WHERE rev=? AND memory IS NOT NULL",
        (revision,)).fetchall()


def _stale_head(ledger, control, space, revision):
    """Recognize positive evidence of invalidation, never a failed read or failed policy check."""
    db = ledger.store._connection
    erased = _erased(ledger, revision)
    parts = _cited_parts(ledger, revision)
    if not parts and not erased:
        return None
    _require(ledger.space == space.space_id and not space.is_personal and space.archived_at is None
             and control.space(space.space_id) == space)
    # Always read the live flags, even if a trigger has already invalidated a part.
    # A control error must not be mistaken for an empty set or a stale reference.
    keys = {part["memory"] for part in parts}
    marked = False
    for flag in control.open_flags():
        if flag["memory_id"] in keys:
            _require(db.execute("SELECT 1 FROM revisions WHERE memory_id=? AND revision_id=?",
                                (flag["memory_id"], flag["revision_id"])).fetchone() is not None)
            marked = True
    retired = _retired_source(ledger, control, space, parts)
    if not erased and not retired and not marked and not any(part["invalid"] == 1 for part in parts):
        return None
    # The ledger independently checks chain, encoding, actor and evidence links.
    # Stale evidence never licenses us to display the old payload.
    head = ledger.withdrawable_head(erased=erased)
    _require(head.revision == revision and head.action in ("approve", "restore"))
    return "erased" if erased else "stale"


def _archived_entry(ledger, control, space, chain, revision):
    """An archived space offers its owner one action, withdrawal. Never show, restore or erase its history."""
    current = revision == chain[0]
    lines = ["Current / 현재" if current else "History only / 과거 이력", revision]
    if not current:
        return Entry(revision, False, "archived", "\r\n".join((*lines, "Archived space / 보관한 공간")), read_only=True)
    try:
        _require(ledger.space == space.space_id and not space.is_personal and control.space(space.space_id) == space)
        action, = ledger.store._connection.execute(
            "SELECT action FROM state_revision WHERE rev=? AND space=?", (revision, space.space_id)).fetchone()
        if action == "withdraw":
            _require(ledger._load(chain, revision).state is None)
            return Entry(revision, True, action, "\r\n".join((*lines, "Withdrawn / 철회됨")), read_only=True)
        impaired = _erased(ledger, revision)
        # Archiving already permits a blind withdrawal. Surviving references
        # must still pass the same relationship checks as in an active space.
        _retired_source(ledger, control, space, _cited_parts(ledger, revision))
        head = ledger.withdrawable_head(erased=impaired)
        _require(head.revision == revision and head.action in ("approve", "restore"))
    except (StateUnavailable, Unavailable):
        return Entry(revision, True, "unavailable", None, read_only=True)
    lines.append(_SPACE_ARCHIVED)
    if impaired:
        lines.append(_LOSS_WARNING)
    return Entry(revision, True, "archived", "\r\n".join(lines), impaired=impaired)


def _entry(ledger, control, space, chain, revision):
    _require(type(revision) is str and re.fullmatch(r"s[0-9a-f]{32}-[0-8]-(?:[0-9]|[1-3][0-9]|4[0-8])", revision))
    if space.archived_at is not None:
        return _archived_entry(ledger, control, space, chain, revision)
    current = revision == chain[0]
    try:
        reason = _stale_head(ledger, control, space, revision) if current else None
        if reason is not None:
            return Entry(revision, True, reason, "Current / 현재\r\n" + revision + "\r\n" + _NOTICES[reason])
        row = ledger._load(chain, revision)
        # Owner history is structural. Policy is reapplied only on a request
        # to publish an earlier revision as a newly confirmed state.
        _require(not row.filtered and (row.state is None) == (row.action == "withdraw"))
        if row.state is not None:
            rows = require_evidence(ledger.store, control, space, row.state)
            evidence = _source_text(rows, None, row.state)
    except Refused:
        # A relationship that cannot be checked (for example, after a clock
        # rollback) is not proof of stale evidence or permission to erase it.
        return Entry(revision, current, "unavailable", None, read_only=True)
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
    _require(not head.read_only and not selected.read_only)
    lines = [_ACTIONS[action], _visible(json.dumps(space.display_name, ensure_ascii=False)), space.space_id,
             "Current revision / 현재 개정", head.revision]
    if action == "erase":
        _require(selected == head and space.archived_at is None)
        lines.extend(("This removes every state revision in this space. Existing backups remain.",
                      "이 공간의 상태와 과거 이력을 모두 삭제합니다. 기존 백업은 남습니다."))
    elif action == "restore":
        _require(head.action == "withdraw" and not selected.current and selected.document
                 and selected.action in ("approve", "restore"))
        lines.append("Restoring this revision also confirms its evidence. / 복구하면 이 개정의 근거도 함께 확인합니다.")
        lines.append(selected.document)
    else:
        # Identify the exact target without copying old text into the withdrawal prompt.
        _require(action == "withdraw" and selected == head and head.current and head.document
                 and head.action in ("approve", "restore", *_NOTICES))
        if head.action in _NOTICES:
            lines.append(_NOTICES[head.action])
            if head.action == "archived" and head.impaired:
                lines.append(_LOSS_WARNING)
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

        ledger = None
        snapshot = None

        def named():
            _require(all(control.space(key) == value and _space_epoch(control, key) == epochs[key]
                         for key, value in choices.items()))

        def check():
            nonlocal stamp
            live()
            observed = _stamp(store, control)
            if observed == stamp:
                return
            _require(all(old[0] is new[0] and old[3] == new[3] for old, new in zip(stamp, observed)))
            ensure_schema(store)
            if ledger is None:
                # Only names are visible until the owner selects a space.
                named()
            else:
                _require(_history_snapshot(ledger, control) == snapshot)
            _require(_stamp(store, control) == observed)
            stamp = observed

        ensure_schema(store)
        choices = {s.space_id: s for s in control.spaces() if not s.is_personal and s.archived_at is None}
        # An archived space matters here only while an approval in it is still in force.
        approved = {row[0] for row in store._connection.execute(
            "SELECT h.space FROM state_head h LEFT JOIN state_revision r ON r.rev=h.rev "
            "WHERE r.action IS NOT 'withdraw'")}
        archived = {s.space_id: s for s in control.spaces(include_archived=True)
                    if not s.is_personal and s.archived_at is not None and s.space_id in approved}
        epochs = {key: _space_epoch(control, key) for key in (*choices, *archived)}
        _require(_stamp(store, control) == stamp)
        screen = factory(owner) if factory is not None else _Forms(owner, check)
        screen.offer_archived = bool(archived)
        check()
        sid = screen.select_space(tuple((key, s.display_name) for key, s in choices.items()))
        if sid is ARCHIVED:
            check()
            # Until now a change to an archived space was no concern of this review.
            choices = archived
            named()
            _require(choices and _stamp(store, control) == stamp)
            screen.offer_archived = False
            screen.space_title = "Archived spaces / 보관한 공간"
            sid = screen.select_space(tuple((key, s.display_name) for key, s in choices.items()))
        if sid is None:
            return "CLOSED"
        check()
        _require(type(sid) is str and sid in choices)
        space = choices[sid]
        ledger = StateLedger(store, sid)
        snapshot = _history_snapshot(ledger, control)
        _require(snapshot[0] == space and snapshot[1] == epochs[sid] and _stamp(store, control) == stamp)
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
            _require(_history_snapshot(ledger, control) == snapshot)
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
                ledger.withdraw(head.revision, erased=_erased(ledger, head.revision))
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
        self.offer_archived = False
        self.space_title = "Project / 프로젝트"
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
        actions = [("Open / 열기", lambda i: spaces[i][0])]
        if self.offer_archived:
            actions.append(("Archived spaces / 보관한 공간", lambda i: ARCHIVED))
        return self._dialog(self.space_title, labels, lambda i: "", actions)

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
            if head.read_only or item.read_only:
                return []
            if i == 0:
                return ((["withdraw"] if head.action in ("approve", "restore", *_NOTICES) else [])
                        + (["erase"] if head.action != "archived" else []))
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
