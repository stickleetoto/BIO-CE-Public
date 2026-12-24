# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The BIO CE window on the Microsoft WebView2 runtime (pywebview; BIO_CE_V05_MODEL.md §8).

The order the Tk app had is kept: one window per Windows session (a second start brings the first to the front); the
WebView2 runtime must be installed (without it BIO CE says so and ends, never falling back to another engine);
nothing is created in the data folder before the first-run notice is accepted; a data file BIO CE refuses to open
(D-127: a -wal it did not write; a full drive) shows its own screen and nothing is opened.

Webview rules: the screens are files opened without pywebview's local server (rule 5 is then "not applicable");
file pages may not read other local files (``ALLOW_FILE_URLS`` off); the window cancels every navigation that would
leave the app's own screen file and opens no other window or browser (rule 2); Forget completely needs Windows' own
confirmation (rule 4, ``NativeDialogs.confirm_native``).
"""

from __future__ import annotations

import ctypes
import os
from pathlib import Path
import sys
import threading
from typing import Any

from bio_ce.webview import rules
from bio_ce.webview.bridge import Bridge, Context
from bio_ce.webview.runtime import webview2_version

WINDOW_TITLE = "BIO Community Edition"
INDEX = rules.SCREEN_FOLDER / "index.html"
DAY_S = 24 * 60 * 60
RETRY_S = 2 * 60


def screen_url() -> str:
    return INDEX.resolve().as_uri()


def allowed_navigation(uri: str) -> bool:
    """Rule 2: only the app's own screen file (with or without a #fragment); everything else is cancelled."""
    base = screen_url()
    return uri == base or uri.startswith(base + "#") or uri == "about:blank"


def keep_page_after_blocked_navigation() -> None:
    """D-158 (owner 2026-12-04): pywebview's WebView2 backend injects its script again after every navigation, also one
    the guard below cancelled; that replaces window.pywebview, so its API is empty for a moment and a call already on
    its way never gets its answer. When a navigation was cancelled and the page is still the screen file, keep the
    page's pywebview; every other navigation goes to pywebview as before. Patched once, before any window is made
    (pywebview binds the handler when it builds the window); pywebview is pinned (requirements-webview.lock.txt)."""
    try:
        from webview.platforms import edgechromium
    except Exception:  # noqa: BLE001 - another platform or no pywebview: nothing to keep
        return
    original = edgechromium.EdgeChrome.on_navigation_completed
    if getattr(original, "_bio_ce_keeps_page", False):
        return

    def on_navigation_completed(self, sender, args):
        try:
            cancelled = args is not None and not bool(args.IsSuccess)
            here = str(sender.Source)
        except Exception:  # noqa: BLE001 - whatever this is, pywebview handles it
            cancelled, here = False, ""
        if cancelled and allowed_navigation(here):
            return
        return original(self, sender, args)

    on_navigation_completed._bio_ce_keeps_page = True
    edgechromium.EdgeChrome.on_navigation_completed = on_navigation_completed


keep_page_after_blocked_navigation()


def _message_box(title: str, text: str, flags: int, hwnd: int | None = None) -> int:
    user32 = ctypes.windll.user32
    user32.MessageBoxW.argtypes = (ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint)
    return int(user32.MessageBoxW(hwnd, text, title, flags))


class NativeDialogs:
    """Dialogs Windows shows, outside the page (file choosers and the Forget completely confirmation)."""

    def __init__(self) -> None:
        self.window: Any = None

    def _hwnd(self) -> int | None:
        try:
            return int(self.window.native.Handle.ToInt64())
        except Exception:  # noqa: BLE001 - no window yet: the box has no owner
            return None

    def confirm_native(self, title: str, message: str) -> bool:
        # MB_YESNO | MB_ICONWARNING | MB_DEFBUTTON2: "No" is the default, so Enter never erases anything.
        return _message_box(title, message, 0x4 | 0x30 | 0x100, self._hwnd()) == 6  # IDYES

    def _dialog(self, kind: int, **options):
        result = self.window.create_file_dialog(kind, **options)
        if not result:
            return None
        return result if isinstance(result, str) else result[0]

    def ask_folder(self):
        import webview
        return self._dialog(webview.FileDialog.FOLDER)

    def ask_open_file(self, kinds=None):
        import webview
        types = (f"{kinds[0]}",) if kinds else ()
        return self._dialog(webview.FileDialog.OPEN, file_types=types)

    def ask_save_file(self, name: str):
        import webview
        return self._dialog(webview.FileDialog.SAVE, save_filename=name)


def set_clipboard(text: str) -> None:
    """Put text on the Windows clipboard (Copy my context)."""
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = (ctypes.c_void_p,)
    kernel32.GlobalUnlock.argtypes = (ctypes.c_void_p,)
    user32.SetClipboardData.argtypes = (ctypes.c_uint, ctypes.c_void_p)
    data = text.encode("utf-16-le") + b"\0\0"
    if not user32.OpenClipboard(None):
        raise RuntimeError("The clipboard is busy; try again.")
    try:
        user32.EmptyClipboard()
        handle = kernel32.GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE
        pointer = kernel32.GlobalLock(handle)
        ctypes.memmove(pointer, data, len(data))
        kernel32.GlobalUnlock(handle)
        user32.SetClipboardData(13, handle)  # CF_UNICODETEXT
    finally:
        user32.CloseClipboard()


def open_data(context: Context) -> None:
    """Open the memories, the connection file and the connection manager (creates the data folder on first use)."""
    from bio_ce.connections import MCPConnectionManager
    from bio_ce.desktop import DesktopMemoryService, privacy_acknowledged, save_privacy_acknowledgement
    from bio_ce.storage.sidecars import DiskSpaceError, LeftoverSidecarsError

    paths = context.paths
    if not privacy_acknowledged(paths.settings_file):
        save_privacy_acknowledgement(paths.settings_file)
    try:
        service = DesktopMemoryService(paths.user_database)
        manager = MCPConnectionManager(service.database, paths.root)
    except LeftoverSidecarsError as exc:
        context.state = "refused"
        context.problem = {"kind": "refused", "name": exc.database.name,
                           "files": [f"{exc.database}-wal", f"{exc.database}-shm"], "detail": str(exc)}
        return
    except DiskSpaceError as exc:
        context.state = "disk"
        # The full path, so the person sees which drive (the Tk notice named the data folder too).
        context.problem = {"kind": "disk", "name": exc.database.name, "files": [str(exc.database)],
                           "detail": str(exc)}
        return
    from bio_ce.project_entry import resume_moves
    from bio_ce.storage.move_receipts import MoveRecoveryError

    try:
        resume_moves(manager.control, service._store)
    except MoveRecoveryError:
        # The app can still inspect the live memories. Further moves and backup
        # replacement require a verifiable pair and are independently guarded.
        context.problem = {"move_pending": True}
    except Exception:
        try:
            manager.close()
        finally:
            service.close()
        context.state = "failed"
        context.problem = {"detail": (
            "Could not verify project data. Close BIO CE and all connected AI tools. "
            "Keep the entire original data folder intact, including both databases and any -wal and -shm files. "
            "Do not reopen it in an older version or delete or replace individual files.\n"
            "프로젝트 데이터를 확인할 수 없습니다. BIO CE와 연결된 AI 도구를 모두 종료하세요. "
            "두 데이터베이스가 들어 있는 원래 데이터 폴더 전체를 그대로 보존하세요. "
            "-wal, -shm 파일이 있으면 함께 보존하세요. 구판으로 다시 열지 마세요. "
            "파일을 개별적으로 삭제하거나 교체하지 마세요.")}
        return
    context.service, context.connections, context.control = service, manager, manager.control
    context.state = "ready"


class Maintenance(threading.Thread):
    """The daily pass the Tk app ran (v0.5 V5): candidates' 14-day text expiry, recall counts, and the retry of a
    Forget completely clean-up (every two minutes while one waits for another reader)."""

    def __init__(self, bridge: Bridge, context: Context) -> None:
        super().__init__(name="bio-ce-daily", daemon=True)
        self.bridge, self.context = bridge, context
        self.stop = threading.Event()

    def run(self) -> None:
        delay = 5.0
        while not self.stop.wait(delay):
            delay = DAY_S
            ctx = self.context
            if ctx.state != "ready":
                continue
            with self.bridge._lock:
                try:
                    ctx.service.expire_old_candidates(ctx.control)
                except Exception:  # noqa: BLE001 - tried again on the next pass
                    pass
                try:
                    from bio_ce.recalls import collect
                    collect(Path(ctx.service.database).parent, ctx.control)
                except Exception:  # noqa: BLE001
                    pass
                try:
                    ctx.service.finish_cleanups(ctx.control)
                    if ctx.control.curation_items(statuses=("cleanup_pending",)):
                        delay = RETRY_S
                except Exception:  # noqa: BLE001
                    pass


def on_ui_thread(window, work) -> None:
    """Run ``work`` on the window's own thread and wait for it. WebView2 and WinForms objects may only be used there;
    touching them from pywebview's event threads can hang (found 2026-11-30 while capturing the screens)."""
    try:
        from System import Action  # pythonnet, loaded by pywebview's WinForms backend
    except ImportError:
        work()
        return
    window.native.Invoke(Action(work))


def guard_navigation(window) -> None:
    """Rule 2: cancel any navigation away from the screen file, and any new window."""

    def install() -> None:
        browser = window.native.browser.webview

        def starting(_sender, args) -> None:
            if not allowed_navigation(str(args.Uri)):
                args.Cancel = True

        browser.NavigationStarting += starting
        core = browser.CoreWebView2
        if core is not None:
            def new_window(_sender, args) -> None:
                args.Handled = True
            core.NewWindowRequested += new_window

    on_ui_thread(window, install)


def dark_title_bar(window) -> None:
    def apply() -> None:
        hwnd = int(window.native.Handle.ToInt64())
        value = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), 20, ctypes.byref(value), ctypes.sizeof(value))
    try:
        on_ui_thread(window, apply)
    except Exception:  # noqa: BLE001 - cosmetic
        pass


def focus_existing_window() -> bool:
    user32 = ctypes.windll.user32
    user32.FindWindowW.restype = ctypes.c_void_p
    user32.FindWindowW.argtypes = (ctypes.c_wchar_p, ctypes.c_wchar_p)
    hwnd = user32.FindWindowW(None, WINDOW_TITLE)
    if not hwnd:
        return False
    if user32.IsIconic(ctypes.c_void_p(hwnd)):
        user32.ShowWindow(ctypes.c_void_p(hwnd), 9)
    return bool(user32.SetForegroundWindow(ctypes.c_void_p(hwnd)))


def _project_pump(window, context, active, exiting):
    """Install once on the WinForms owner. Stop before its message loop goes away."""
    from System.Windows.Forms import Timer
    from bio_ce.desktop_projects import DesktopProjects

    owner = window.native
    if owner.InvokeRequired or owner.IsDisposed or not owner.IsHandleCreated:
        return
    timer = Timer()
    projects = DesktopProjects(owner, context)
    closed = False

    def changed():
        # A single, data-free invalidation. The page reads through the ordinary bridge
        # after the menu action releases its lock. Never wait for JavaScript here.
        if (closed or exiting.is_set() or context.state != "ready" or owner.IsDisposed
                or not owner.IsHandleCreated or owner.InvokeRequired):
            return
        core = owner.browser.webview.CoreWebView2
        core.ExecuteScriptAsync("window.dispatchEvent(new Event('bio-projects-changed'));")

    def stop(*_):
        nonlocal closed
        if closed:
            return
        closed = True
        context._project_changed = None
        active.discard(projects)
        try:
            projects.close()
        finally:
            try:
                timer.Stop()
                timer.Tick -= tick
                owner.FormClosing -= stop
            finally:
                timer.Dispose()

    def tick(*_):
        if not closed:
            try:
                projects.tick()
            except Exception:
                stop()

    try:
        timer.Interval = 1000
        timer.Tick += tick
        owner.FormClosing += stop
        context._project_changed = changed
        active.add(projects)
        if exiting.is_set():
            stop()
            return
        timer.Start()
        tick()
    except Exception:
        stop()


def _offer_legacy_keep(context: Context) -> bool:
    """One installed startup only. No bridge method, automatic reopen or data in the page."""
    if context.state != "failed" or not getattr(sys, "frozen", False):
        return False
    try:
        from bio_ce.legacy_erase import offer_keep
        from bio_ce.webview.texts import texts

        words = texts(Bridge(context)._language())

        def confirm(step):
            return context.dialogs.confirm_native(words["legacy_keep.title"], words["legacy_keep." + step])

        if offer_keep(context.paths.user_database, confirm=confirm):
            _message_box(words["legacy_keep.title"], words["legacy_keep.saved"], 0x40)
            return True
    except Exception:
        # Retain open_data's static preservation notice. Never show an exception or database value.
        pass
    return False


def run(argv: list[str] | None = None) -> int:
    from bio_ce.desktop import AppDataPaths, claim_single_instance, privacy_acknowledged

    instance = claim_single_instance()
    if instance is None:
        focus_existing_window()
        return 0
    if webview2_version() is None:
        _message_box("BIO CE", "BIO CE needs the Microsoft Edge WebView2 Runtime, which is part of Windows 11. It "
                     "was not found on this PC. Install it from Microsoft (WebView2 Runtime, Evergreen), then start "
                     "BIO CE again.\n\nBIO CE에는 Microsoft Edge WebView2 런타임이 필요합니다. 이 PC에서 찾지 "
                     "못했습니다. Microsoft에서 설치한 뒤 다시 시작하세요.", 0x10)
        return 2
    import webview

    try:
        paths = AppDataPaths.from_local_app_data()
        acknowledged = privacy_acknowledged(paths.settings_file)
    except Exception as exc:  # noqa: BLE001
        _message_box("BIO CE cannot start", str(exc), 0x10)
        return 2
    dialogs = NativeDialogs()
    context = Context(paths=paths, dialogs=dialogs, clipboard=set_clipboard,
                      open_file=lambda path: os.startfile(str(path)))  # noqa: S606 - a file the app ships
    context.open_data = lambda: open_data(context)
    if acknowledged:
        open_data(context)
        if _offer_legacy_keep(context):
            return 0
    else:
        context.state = "privacy"
    from bio_ce.project_entry import current_mode

    bridge = Bridge(context, current_only=lambda: current_mode(context))
    context._project_lock = bridge._lock
    for key, value in (("ALLOW_FILE_URLS", False), ("OPEN_EXTERNAL_LINKS_IN_BROWSER", False),
                       ("ALLOW_DOWNLOADS", False)):
        webview.settings[key] = value
    window = webview.create_window(WINDOW_TITLE, url=screen_url(), js_api=bridge, width=1280, height=820,
                                   min_size=(900, 600), background_color="#0f1013")
    dialogs.window = window
    maintenance = Maintenance(bridge, context)

    shown_lock = threading.Lock()
    active_projects = set()
    exiting = threading.Event()

    def shown() -> None:
        if not shown_lock.acquire(blocking=False):
            return
        guard_navigation(window)
        dark_title_bar(window)
        maintenance.start()
        if getattr(sys, "frozen", False):
            try:
                on_ui_thread(window, lambda: _project_pump(window, context, active_projects, exiting))
            except Exception:
                # No native owner or runtime. Leave the optional project entry closed.
                pass

    window.events.shown += shown
    try:
        webview.start(gui="edgechromium", **{k: v for k, v in rules.START_OPTIONS.items() if k != "gui"})
    finally:
        exiting.set()
        # Normally FormClosing has already cleaned up on the owner thread. If the
        # loop itself failed, signal the pipe worker without invoking a dead UI.
        for projects in tuple(active_projects):
            projects.abort()
        maintenance.stop.set()
        with bridge._lock:
            for item in (context.connections, context.service):
                try:
                    if item is not None:
                        item.close()
                except Exception:  # noqa: BLE001
                    pass
    return 0


if __name__ == "__main__":
    sys.exit(run())
