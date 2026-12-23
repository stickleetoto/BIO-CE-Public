# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Native-only project entry points. Do not expose this module or its callbacks via js_api.

The caller owns the opt-in disclosure, backup and migration. Installing a menu
never asks for consent, opens a database or changes a setting.
"""

from __future__ import annotations

from threading import current_thread
from typing import Callable, Mapping


_EN = {"enable": "Enable project handoff…", "relationships": "Memory replacements…", "state": "Project states…"}
_KO = {"enable": "프로젝트 인수인계 켜기…", "relationships": "기억 대체…", "state": "프로젝트 상태…"}


def _korean() -> bool:
    try:
        from System.Globalization import CultureInfo

        return str(CultureInfo.CurrentUICulture.TwoLetterISOLanguageName) == "ko"
    except ImportError:
        return False


def _live(owner) -> bool:
    try:
        return not owner.IsDisposed and owner.IsHandleCreated and not owner.InvokeRequired
    except Exception:
        return False


class NativeMenu:
    """Only the native control factory receives the dispatcher. An old menu cannot be reused."""

    def __init__(self, owner, actions: Mapping[str, Callable[[], None]], factory):
        actions = dict(actions)
        if set(actions) != set(_EN) or not all(callable(action) for action in actions.values()):
            raise ValueError("Invalid project menu actions.")
        if not _live(owner):
            raise ValueError("A live native UI owner is required.")
        self._owner = owner
        self._thread = current_thread()
        self._actions = actions
        self._busy = False
        self._control = None
        labels = dict(_KO if _korean() else _EN)
        self._control = factory(owner, labels, self._dispatch, self.close)

    def _dispatch(self, key):
        if (current_thread() is not self._thread or self._control is None or self._busy
                or type(key) is not str or key not in self._actions or not _live(self._owner)):
            return
        self._busy = True
        try:
            self._actions[key]()
        except Exception:
            # Do not hand application exception text to the runtime's unhandled-exception UI.
            native_notice(self._owner, "Could not verify the result. Check the current state before trying again.\n"
                          "결과를 확인할 수 없습니다. 다시 시도하기 전에 현재 상태를 확인하세요.")
        finally:
            self._busy = False

    def close(self):
        if current_thread() is not self._thread:
            raise RuntimeError("Close the project menu on its owner thread.")
        control, self._control = self._control, None
        self._actions.clear()
        if control is not None:
            control.dispose()


class _MenuStrip:
    def __init__(self, owner, labels, dispatch, close):
        from System.Windows import Forms

        self.owner = owner
        self.previous = owner.MainMenuStrip
        self.strip = self.previous if self.previous is not None else Forms.MenuStrip()
        self.root = Forms.ToolStripMenuItem("프로젝트" if _korean() else "Projects")
        self._handlers = []
        self._closing = lambda *_: close()
        try:
            for key, label in labels.items():
                item = Forms.ToolStripMenuItem(label)
                handler = lambda _sender, _event, selected=key: dispatch(selected)
                item.Click += handler
                self._handlers.append((item, handler))
                self.root.DropDownItems.Add(item)
            self.strip.Items.Add(self.root)
            if self.previous is None:
                self.strip.Dock = Forms.DockStyle.Top
                owner.Controls.Add(self.strip)
                self.strip.SendToBack()  # dock the strip before the fill-docked WebView2 control
                owner.MainMenuStrip = self.strip
            owner.FormClosed += self._closing
        except Exception:
            self.dispose()
            raise

    def dispose(self):
        try:
            self.owner.FormClosed -= self._closing
            for item, handler in self._handlers:
                item.Click -= handler
            self._handlers.clear()
            if not self.strip.IsDisposed:
                self.strip.Items.Remove(self.root)
            if self.previous is None and not self.owner.IsDisposed:
                if self.owner.MainMenuStrip == self.strip:
                    self.owner.MainMenuStrip = None
                self.owner.Controls.Remove(self.strip)
        finally:
            self.root.Dispose()
            if self.previous is None:
                self.strip.Dispose()


def install_native_menu(owner, *, actions, factory=_MenuStrip) -> NativeMenu:
    """Install once on the existing WinForms thread, with window.native as owner."""
    return NativeMenu(owner, actions, factory)


class _Dialog:
    def __init__(self, owner, message, *, consent, default_yes):
        from System.Drawing import Size
        from bio_ce.native_review import winforms_factory

        if default_yes:
            raise ValueError("Positive default is unavailable.")
        self._gate = winforms_factory(owner)
        self._owner = owner
        self._message = message
        self._display = message.replace("\r\n", "\n").replace("\n", "\r\n")
        self._accepted = False
        self._receipt = None
        forms = self._gate.forms
        self._form = form = forms.Form()
        self._box = box = forms.TextBox()
        try:
            form.Text = "BIO CE — 프로젝트" if _korean() else "BIO CE — Projects"
            form.Size = Size(780, 510)
            form.MinimumSize = Size(560, 360)
            form.ShowInTaskbar = False
            form.StartPosition = forms.FormStartPosition.CenterParent
            form.AutoScaleMode = forms.AutoScaleMode.Dpi
            box.Multiline = True
            box.ReadOnly = True
            box.ShortcutsEnabled = False
            box.AllowDrop = False
            box.WordWrap = True
            box.ScrollBars = forms.ScrollBars.Vertical
            box.MaxLength = 1048576
            box.Dock = forms.DockStyle.Fill
            box.Text = self._display
            box.Select(0, 0)
            buttons = forms.FlowLayoutPanel()
            buttons.AutoSize = True
            buttons.Dock = forms.DockStyle.Bottom
            no = forms.Button()
            no.AutoSize = True
            no.Text = ("아니요" if _korean() else "No") if consent else ("닫기" if _korean() else "Close")
            no.DialogResult = forms.DialogResult.Cancel
            form.AcceptButton = no
            form.CancelButton = no
            buttons.Controls.Add(no)
            if consent:
                yes = forms.Button()
                yes.AutoSize = True
                yes.TabStop = False
                yes.Text = "예, 백업 후 켜기" if _korean() else "Yes, back up and enable"

                def accept(_sender, args):
                    if (not self.interrupted and args.Button == forms.MouseButtons.Left and args.Clicks == 1
                            and form.ContainsFocus and box.Visible and box.ReadOnly and box.IsHandleCreated
                            and str(box.Text) == self._display):
                        self._receipt = self._message
                        self._accepted = True
                        form.DialogResult = forms.DialogResult.OK

                yes.MouseClick += accept
                buttons.Controls.Add(yes)
            form.Controls.Add(box)
            form.Controls.Add(buttons)
            form.ActiveControl = no
            self._gate.start(self._cancel)
        except Exception:
            self.erase()
            raise

    @property
    def interrupted(self):
        return self._gate.stopped.is_set()

    def _cancel(self):
        self._accepted = False
        self._receipt = None
        if not self._form.IsDisposed:
            self._form.DialogResult = self._gate.forms.DialogResult.Cancel

    def show(self):
        if self.interrupted:
            return False
        result = self._form.ShowDialog(self._owner)
        return self._accepted and result == self._gate.forms.DialogResult.OK

    def read(self):
        return self._receipt

    def erase(self):
        self._message = self._display = self._receipt = None
        try:
            self._gate.dispose()
            if not self._box.IsDisposed:
                self._box.Clear()
                self._box.ClearUndo()
        finally:
            self._form.Dispose()


def _prompt(owner, factory, consent):
    thread = current_thread()
    busy = False

    def ask(message):
        nonlocal busy
        if (current_thread() is not thread or busy or not _live(owner) or type(message) is not str
                or not message.strip() or "\x00" in message):
            return False
        busy = True
        try:
            dialog = factory(owner, message, consent=consent, default_yes=False)
            try:
                answer = dialog.show()
                return (consent and answer is True and dialog.read() == message
                        and _live(owner) and dialog.interrupted is False)
            finally:
                dialog.erase()
        except Exception:
            return False
        finally:
            busy = False

    return ask


def native_confirm(owner, *, factory=_Dialog) -> Callable[[str], bool]:
    """Return a native confirmation function for project_entry.enable_projects."""
    return _prompt(owner, factory, True)


def native_notice(owner, message: str, *, factory=_Dialog) -> None:
    """Display a local status without producing a consent receipt."""
    _prompt(owner, factory, False)(message)
