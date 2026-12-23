# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Synthetic native chrome. No windows, installed data, settings, backup files or registry access."""

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from bio_ce.native_menu import install_native_menu, native_confirm, native_notice
from bio_ce.webview import rules
from bio_ce.webview.bridge import Bridge


DISCLOSURE = "Create and verify a backup pair before enabling project handoff?\n구판에서는 이전 결정이 보일 수 있습니다."


class Menu:
    def __init__(self):
        self.owner = SimpleNamespace(IsDisposed=False, IsHandleCreated=True, InvokeRequired=False)
        self.calls = []
        self.disposed = 0
        self.actions = {key: lambda key=key: self.calls.append(key)
                        for key in ("enable", "relationships", "state")}

    def factory(self, owner, labels, dispatch, close):
        assert owner is self.owner
        self.labels, self.dispatch, self.close = dict(labels), dispatch, close
        return self

    def dispose(self):
        self.disposed += 1

    def install(self):
        return install_native_menu(self.owner, actions=self.actions, factory=self.factory)


class Dialog:
    def __init__(self, answer=False):
        self.answer = answer
        self.calls = []
        self.interrupted = False
        self.erased = False
        self.displayed = None
        self.on_show = lambda: None

    def factory(self, owner, message, *, consent, default_yes):
        assert default_yes is False
        self.calls.append((owner, message, consent))
        self.displayed = message
        return self

    def show(self):
        self.on_show()
        return self.answer

    def read(self):
        return self.displayed

    def erase(self):
        self.erased = True
        self.displayed = None


def test_menu_does_nothing_at_install_and_invokes_only_the_selected_native_action():
    host = Menu()
    menu = host.install()
    assert not host.calls
    assert tuple(host.labels) == ("enable", "relationships", "state")
    assert all(type(label) is str and label.strip() for label in host.labels.values())
    host.actions["state"] = lambda: pytest.fail("mutable mapping retained")
    for key in ("state", "relationships", "enable"):
        host.dispatch(key)
    assert host.calls == ["state", "relationships", "enable"]
    menu.close()
    host.close()
    host.dispatch("enable")
    assert len(host.calls) == 3 and host.disposed == 1


def test_invalid_keys_and_nested_or_off_thread_events_have_no_effect():
    host = Menu()

    def enable():
        host.calls.append("enable")
        host.dispatch("state")

    host.actions["enable"] = enable
    menu = host.install()
    for key in ("unknown", "ENABLE", "approve", "", None, {"enable": True}):
        host.dispatch(key)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(host.dispatch, "relationships").result(timeout=3)
    host.dispatch("enable")
    assert host.calls == ["enable"]
    host.owner.IsDisposed = True
    host.dispatch("enable")
    assert host.calls == ["enable"]
    menu.close()


@pytest.mark.parametrize("fault", ["missing", "additional", "not_callable"])
def test_no_partial_or_extra_action_registration(fault):
    host = Menu()
    if fault == "missing":
        del host.actions["state"]
    elif fault == "additional":
        host.actions["approve"] = lambda: None
    else:
        host.actions["enable"] = True
    with pytest.raises(ValueError):
        host.install()
    assert not host.calls and not hasattr(host, "dispatch")


@pytest.mark.parametrize("answer", [None, False, 1, "yes", True])
def test_only_positive_consent_may_begin_the_backup_then_enable_sequence(answer):
    host = Menu()
    dialog = Dialog(answer)
    confirm = native_confirm(host.owner, factory=dialog.factory)
    assert not dialog.calls

    def enable():
        if confirm(DISCLOSURE):
            host.calls.extend(["backup verified", "enable"])

    host.actions["enable"] = enable
    menu = host.install()
    host.dispatch("enable")
    assert dialog.calls == [(host.owner, DISCLOSURE, True)]
    assert host.calls == (["backup verified", "enable"] if answer is True else [])
    assert dialog.erased and dialog.displayed is None
    menu.close()


@pytest.mark.parametrize("fault", ["lock", "truncated", "closed", "failure", "nested"])
def test_late_interrupt_malformed_display_and_dialog_failure_never_grant_consent(fault):
    host = Menu()
    dialog = Dialog(True)
    confirm = native_confirm(host.owner, factory=dialog.factory)

    def interfere():
        if fault == "lock":
            dialog.interrupted = True
        elif fault == "truncated":
            dialog.displayed = DISCLOSURE[:-1]
        elif fault == "closed":
            host.owner.IsDisposed = True
        elif fault == "nested":
            assert confirm("Another request") is False
            dialog.answer = False
        else:
            raise RuntimeError("synthetic confidential diagnostic")

    dialog.on_show = interfere
    assert confirm(DISCLOSURE) is False
    assert dialog.erased and len(dialog.calls) == 1


def test_owned_dialog_cannot_be_used_by_background_or_webview_callers():
    host = Menu()
    dialog = Dialog(True)
    confirm = native_confirm(host.owner, factory=dialog.factory)
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert pool.submit(confirm, DISCLOSURE).result(timeout=3) is False
    for bad in ("", " \n", None, "prefix\x00hidden", {"approve": True}):
        assert confirm(bad) is False
    assert not dialog.calls
    assert not {"enable_projects", "native_confirm", "native_notice", "approve", "relationships",
                "project_states", "install_native_menu"}.intersection(set(rules.JS_API) | set(dir(Bridge)))


def test_notice_is_information_only_and_does_not_export_a_decision():
    host = Menu()
    dialog = Dialog(True)
    assert native_notice(host.owner, "Backup verified.", factory=dialog.factory) is None
    assert dialog.calls == [(host.owner, "Backup verified.", False)]
    assert dialog.erased and dialog.displayed is None
