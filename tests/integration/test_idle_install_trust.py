# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Idle UI callbacks may attach an inert menu, never approve without fresh installation checks."""

import sys
from types import SimpleNamespace

import pytest

from bio_ce import handoff_install as install
from bio_ce import display_version
from bio_ce.storage.project_schema import ensure_schema
from tests.integration.test_desktop_projects import app  # noqa: F401


def test_idle_unconverted_shell_does_not_verify_a_payload_or_take_a_pin(app):
    app.context.state = "ready"
    for _ in range(15):
        app.runtime.tick()
    assert app.attached and not app.seen
    app.provider.assert_not_called()
    app.trust.assert_not_called()
    app.attached["enable"]()
    app.confirm.assert_called_once()
    assert app.provider.call_count == 1 and app.trust.called and not app.seen
    count = app.trust.call_count
    for _ in range(4):
        app.runtime.tick()
    assert app.trust.call_count == count
    app.trust.return_value = False
    app.attached["enable"]()
    assert app.confirm.call_count == 1 and app.menu.close.called and not app.seen
    assert app.trust.call_count > count


@pytest.mark.parametrize("action", ["enable", "state", "relationships"])
def test_inert_shell_never_reaches_a_dialog_after_a_failed_first_check(app, action):
    app.context.state = "ready"
    app.runtime.tick()
    app.provider.return_value = None
    app.attached[action]()
    assert app.runtime._closed and app.menu.close.called and not app.seen
    assert not app.confirm.called and not app.state.called and not app.replace.called
    app.runtime.tick()
    app.attached[action]()
    assert app.provider.call_count == 1


@pytest.mark.parametrize("lost", ["privacy", "database", "external-enable"])
def test_idle_shell_does_not_follow_an_unreviewed_database_change(app, lost):
    app.context.state = "ready"
    app.runtime.tick()
    if lost == "privacy":
        app.context.state = "privacy"
    elif lost == "database":
        app.context.service = SimpleNamespace(database=app.database, _store=app.store)
    else:
        ensure_schema(app.store, initialize=True)
        with app.control.held_write():
            app.control.install_flag_cutover()
    app.runtime.tick()
    app.attached["enable"]()
    assert app.menu.close.called and not app.seen and not app.confirm.called
    app.provider.assert_not_called()


def test_enabled_desktop_requires_continuous_full_verification(app):
    ensure_schema(app.store, initialize=True)
    with app.control.held_write():
        app.control.install_flag_cutover()
    app.context.state = "ready"
    app.runtime.tick()
    assert len(app.seen) == 1 and app.trust.called
    for _ in range(3):
        previous = app.trust.call_count
        app.runtime.tick()
        assert app.trust.call_count > previous
    app.trust.return_value = False
    app.runtime.tick()
    assert app.seen[0].close.called and app.runtime._closed


@pytest.mark.parametrize("invalid", ["", "type", "path", "version", "hash", "absent"])
def test_anchor_reads_exact_synthetic_registry_values_only(tmp_path, monkeypatch, invalid):
    from contextlib import nullcontext

    version, digest = display_version(), "A" * 64
    values = {"InstallRoot": str(tmp_path), "Version": version, "ManifestSHA256": digest}
    if invalid == "path":
        values["InstallRoot"] = "relative"
    if invalid == "version":
        values["Version"] = version + ".other"
    if invalid == "hash":
        values["ManifestSHA256"] = digest[:-1]
    seen = []

    def open_key(root, path, reserved, flags):
        assert root is reg.HKEY_CURRENT_USER and path == r"Software\BIO-CE\Handoff"
        assert reserved == 0 and flags == 257
        seen.append("open")
        if invalid == "absent":
            raise FileNotFoundError
        return nullcontext(values)

    reg = SimpleNamespace(HKEY_CURRENT_USER=object(), KEY_QUERY_VALUE=1, KEY_WOW64_64KEY=256, REG_SZ=1,
                          OpenKey=open_key, QueryValueEx=lambda db, key: (db[key], 4 if invalid == "type" else 1))
    monkeypatch.setitem(sys.modules, "winreg", reg)
    monkeypatch.setattr(install, "os", SimpleNamespace(name="nt"))
    result = install.installed_anchor()
    assert seen == ["open"]
    assert result == (None if invalid else install.Anchor(tmp_path, version, digest.lower()))
