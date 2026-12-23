# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Installed desktop composition. Only the native owner thread decides or displays a review."""

from __future__ import annotations

from concurrent.futures import Future
from contextlib import ExitStack
from pathlib import Path
import sys
from threading import Event, RLock, Thread, current_thread
from time import monotonic
from uuid import uuid4

from bio_ce import display_version
from bio_ce.control_store import control_database_for
from bio_ce.handoff_install import InstalledTrust, installed_anchor
from bio_ce.handoff_peer import PipeError, local_identity
from bio_ce.handoff_pipe import PipeServer
from bio_ce.handoff_runtime import DesktopReviews, receive_review
from bio_ce.handoff_wire import WireError
from bio_ce.native_menu import install_native_menu, native_confirm, native_notice
from bio_ce.native_replacements import run_replacement_review
from bio_ce.native_review import winforms_factory
from bio_ce.native_state import run_state_review
from bio_ce.project_entry import enable_projects
from bio_ce.state_drafts import Unavailable
from bio_ce.storage.project_schema import _installed
from bio_ce.storage.project_session import repository_id


def _installed_gui():
    if not getattr(sys, "frozen", False):
        return None
    verify = InstalledTrust(installed_anchor, display_version())
    try:
        return verify, local_identity("gui", verify)
    except Exception:
        verify.close()
        return None


class OnOwner:
    """Wait only on the pipe worker. A late BeginInvoke must not revive a cancelled request."""

    def __init__(self, enqueue, stopped, *, timeout=3.0):
        self._enqueue, self._stopped, self._timeout = enqueue, stopped, timeout

    def __call__(self, work):
        stopped = self._stopped
        end = monotonic() + self._timeout
        future = Future()

        def invoke():
            if not future.set_running_or_notify_cancel():
                return
            try:
                if stopped.is_set() or monotonic() >= end:
                    raise Unavailable()
                value = work()
                if stopped.is_set() or monotonic() >= end:
                    raise Unavailable()
                future.set_result(value)
            except Exception:
                future.set_exception(Unavailable())

        if stopped.is_set():
            raise Unavailable()
        try:
            self._enqueue(invoke)
            while not stopped.is_set():
                left = end - monotonic()
                if left <= 0:
                    break
                try:
                    result = future.result(timeout=min(left, .05))
                except TimeoutError:
                    continue
                if not stopped.is_set() and monotonic() < end:
                    return result
                break
        finally:
            if not future.cancel() and not future.done():
                # An in-progress call may already have claimed a decision. Retire this listener.
                stopped.set()
        raise Unavailable()


class _Alarm:
    def __init__(self, timers, deadline, callback):
        self.timers, self.deadline, self.callback = timers, deadline, callback

    def cancel(self):
        self.timers.discard(self)
        self.callback = None


class ReviewListener:
    """One first-instance pipe, a bounded dispatch and the form's existing owner timer."""

    def __init__(self, owner, database, verify, report):
        self._alarms = set()
        self._desk = None
        factory = winforms_factory(owner)
        self.stopped = factory.stopped
        self._dispatch = OnOwner(lambda fn: owner.BeginInvoke(factory.action(fn)), self.stopped)
        try:
            self._desk = DesktopReviews(database, verify, factory, self, report=report)
            # The worker exclusively owns the server handle, including cancellation and disposal.
            Thread(target=self._serve, args=(verify,), name="BIO desktop reviews", daemon=False).start()
        except Exception:
            self.close()
            raise

    def _serve(self, verify):
        try:
            with PipeServer(verify) as server:
                while not self.stopped.is_set() and not server.closed:
                    try:
                        with server.accept(timeout=.5, exchange_timeout=5) as channel:
                            if not self.stopped.is_set():
                                receive_review(channel, self._desk, on_owner=self._dispatch)
                    except (PipeError, WireError, Unavailable):
                        # A timed-out accept or rejected exchange never replays a request.
                        continue
        except Exception:
            # No exception text or peer details in an unhandled thread traceback.
            pass
        finally:
            self.stopped.set()

    def at(self, deadline, callback):
        if self.stopped.is_set() or len(self._alarms) >= 8:
            raise Unavailable()
        alarm = _Alarm(self._alarms, deadline, callback)
        self._alarms.add(alarm)
        return alarm

    def tick(self):
        if self.stopped.is_set():
            self.close()
            return
        now = monotonic()
        for alarm in tuple(self._alarms):
            if alarm.callback is not None and now >= alarm.deadline:
                callback = alarm.callback
                alarm.cancel()
                callback()
        if not self.stopped.is_set():
            self._desk.tick()

    def close(self):
        self.stopped.set()
        for alarm in tuple(self._alarms):
            alarm.cancel()
        desk, self._desk = self._desk, None
        if desk is not None:
            desk.close()


_MESSAGES = {
    "SAVED": "Project state saved. / 프로젝트 상태를 저장했습니다.",
    "UNKNOWN": "Result unknown. Check the current state before retrying. / 결과가 불확실합니다. 먼저 현재 상태를 확인하세요.",
    "UNAVAILABLE": "Project action unavailable. / 프로젝트 작업을 할 수 없습니다.",
    "ENABLED": "Backup verified. Restart connected AI tools. / 백업을 검증했습니다. 연결된 AI 도구를 다시 시작하세요.",
    "CHECKPOINT_PENDING": "History removed. Disk cleanup pending. / 이력을 삭제했습니다. 디스크 정리가 남아 있습니다.",
    "ERASED": "History erased. / 이력을 삭제했습니다.",
    "WITHDRAWN": "State withdrawn. / 상태를 철회했습니다.",
    "RESTORED": "State restored. / 상태를 복구했습니다.",
    "LINKED": "Relationship updated. / 대체 관계를 변경했습니다.",
}


class DesktopProjects:
    """One native menu and at most one listener per app lifetime. Never retry lost trust."""

    def __init__(self, owner, context):
        self._owner, self._ctx = owner, context
        self._thread = current_thread()
        self._guard = getattr(context, "_project_lock", RLock())
        self._resources = ExitStack()
        self._aborted = Event()
        self._closed = self._busy = self._expiring = False
        self._attached = False
        self._verify = self._listener = None
        self._messages = []

    def _owner_live(self):
        return (current_thread() is self._thread and not self._closed and not self._aborted.is_set()
                and not self._owner.InvokeRequired
                and self._owner.IsHandleCreated and not self._owner.IsDisposed)

    def _bound(self):
        try:
            ctx = self._ctx
            return (self._owner_live() and ctx.state == "ready" and ctx.service is self._service
                    and ctx.service._store is self._store and ctx.control is self._control
                    and self._database == ctx.paths.user_database == ctx.service.database == Path(self._store.path)
                    and self._control.path == control_database_for(self._database)
                    and (self._listener is None or not self._listener.stopped.is_set())
                    and repository_id(self._database) == self._identity)
        except Exception:
            return False

    def _trusted(self):
        try:
            return (self._bound() and self._verify is not None and self._local.role == "gui"
                    and self._verify(self._local) is True)
        except Exception:
            return False

    def _check_installation(self):
        # An idle, unconverted menu conveys no authority. The first action, or
        # attachment to a converted pair, needs the full pinned verification.
        if not self._bound():
            return False
        if self._verify is None:
            identity = _installed_gui()
            if identity is None:
                return False
            self._verify, self._local = identity
            self._resources.callback(self._verify.close)
        return self._trusted()

    def _migrated(self):
        with self._store._read_transaction():
            active = _installed(self._store._connection)
        if active:
            self._control.require_flag_cutover()
        return active

    def _attach(self):
        self._service, self._control = self._ctx.service, self._ctx.control
        self._store, self._database = self._service._store, self._service.database
        self._identity = repository_id(self._database)
        if not self._bound():
            raise Unavailable()
        enabled = self._migrated()
        if enabled and not self._check_installation():
            self.close()
            return
        menu = install_native_menu(self._owner, actions={
            key: lambda name=key: self._act(name) for key in ("enable", "state", "relationships")
        })
        self._resources.callback(menu.close)
        self._attached = True
        if enabled:
            self._listen()

    def _listen(self):
        if self._listener is not None or not self._trusted() or not self._migrated():
            raise Unavailable()
        self._listener = ReviewListener(self._owner, self._database, self._verify, self._report)
        self._resources.callback(self._listener.close)
        if self._aborted.is_set():
            self.close()

    def _report(self, status):
        # Dispatch returns to the pipe before any modal status UI can block the owner.
        if not self._closed and status in _MESSAGES:
            if len(self._messages) >= 8:
                self._messages[:] = ["UNKNOWN"]
            else:
                self._messages.append(status)

    def _invalidate_page(self):
        changed = getattr(self._ctx, "_project_changed", None)
        if self._owner_live() and changed is not None:
            changed()

    def _enable(self):
        if self._listener is not None or self._migrated():
            return
        ask = native_confirm(self._owner)
        accepted = False

        def confirm(message):
            nonlocal accepted
            accepted = ask(message) is True and self._trusted() and not self._migrated()
            return accepted

        backup = self._ctx.paths.root / "backups" / f"before-projects-{uuid4().hex}.sqlite3"
        enabled = enable_projects(self._database, backup, confirm=confirm)
        if accepted:
            self._invalidate_page()
        if enabled is True and accepted:
            self._listen()
            self._report("ENABLED")
        elif accepted:
            # Commit or backup verification may have failed after changing disk state.
            self.close()
            native_notice(self._owner, _MESSAGES["UNKNOWN"])

    def _act(self, name):
        if self._busy or not self._owner_live() or not self._guard.acquire(blocking=False):
            return
        self._busy = True
        try:
            if not self._check_installation():
                self.close()
            elif name == "enable":
                self._enable()
            elif self._listener is None or not self._migrated():
                self._report("UNAVAILABLE")
            elif name == "state":
                self._report(run_state_review(self._owner, self._store, self._control,
                                              enabled=True, trusted=self._trusted))
            elif name == "relationships":
                saved = run_replacement_review(self._owner, self._store, self._control,
                                               enabled=True, trusted=self._trusted)
                # An audit error can follow a successful relationship commit. Refresh
                # even on an uncertain outcome, without forwarding the result itself.
                self._invalidate_page()
                self._report("LINKED" if saved else "UNKNOWN")
        except Exception:
            self.close()
            raise
        finally:
            self._busy = False
            self._guard.release()

    def tick(self):
        if self._closed or current_thread() is not self._thread:
            return
        if not self._owner_live() or (self._listener is not None and self._listener.stopped.is_set()):
            self.close()
            return
        # Review sessions own separate connections. Expiry must keep running during a
        # native modal dialog and while the web bridge exclusively owns its service.
        if self._expiring:
            return
        if self._listener is not None:
            self._expiring = True
            try:
                self._listener.tick()
            except Exception:
                self.close()
                return
            finally:
                self._expiring = False
        if self._closed or self._busy or not self._guard.acquire(blocking=False):
            return
        self._busy = True
        try:
            if self._ctx.state != "ready":
                if self._attached or self._ctx.state != "privacy":
                    self.close()
                return
            if not self._attached:
                self._attach()
                return
            listening = self._listener is not None
            valid = self._trusted() if listening or self._messages else self._bound()
            if not valid or self._migrated() != listening:
                self.close()
                return
            if self._messages:
                native_notice(self._owner, _MESSAGES[self._messages.pop(0)])
        except Exception:
            self.close()
        finally:
            self._busy = False
            self._guard.release()

    def abort(self):
        """Safe after a failed message loop. Never invoke forms from this thread."""
        self._aborted.set()
        listener = self._listener
        if listener is not None:
            listener.stopped.set()

    def close(self):
        if not self._closed:
            self.abort()
            self._closed = True
            self._messages.clear()
            self._resources.close()
