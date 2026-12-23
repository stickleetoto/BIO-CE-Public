# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Synthetic payloads and Inno source contracts only. No registry, setup or executable launch."""

from pathlib import Path

import pytest

from bio_ce import handoff_install as install

from .test_handoff_install import payload  # noqa: F401 - shared synthetic onedir fixture


def _family(root):
    for suffix in ("exe", "dat", "msg"):
        (root / f"unins000.{suffix}").write_bytes(f"setup-{suffix}".encode())


def test_setup_generated_family_is_outside_the_build_manifest_and_never_a_role(payload):
    p = payload
    _family(p.root)
    assert install.build_manifest(p.root, p.version) == p.data
    assert p.trust(p.gui) and p.trust(p.mcp)
    p.gui.image = str(p.root / "unins000.exe")
    assert not p.trust(p.gui)


@pytest.mark.parametrize("extra", ["unins999.exe", "unins002.dat", "unins001.msg", "MCP/unins000.exe"])
def test_second_or_mixed_uninstaller_family_cannot_hide_in_the_exception(payload, extra):
    p = payload
    _family(p.root)
    (p.root / extra).write_bytes(b"unrelated file")
    assert not p.trust(p.gui)
    assert not p.trust(p.mcp)


@pytest.mark.parametrize("late", ["unins000.exe", "unins000.dat", "unins000.msg"])
def test_even_the_first_uninstaller_family_cannot_appear_after_pinning(payload, late):
    p = payload
    assert p.trust(p.mcp)
    (p.root / late).write_bytes(b"arrived during a request")
    assert not p.trust(p.gui)
    assert not p.trust(p.mcp)


@pytest.mark.parametrize("suffix", ["exe", "dat", "msg"])
def test_original_setup_files_cannot_be_replaced_during_a_request(payload, suffix):
    p = payload
    _family(p.root)
    assert p.trust(p.gui)
    try:
        (p.root / f"unins000.{suffix}").write_bytes(b"replacement with a different size")
    except PermissionError:
        # Windows may prevent the operation entirely while the original file is pinned.
        assert p.trust(p.mcp)
    else:
        assert not p.trust(p.mcp)
        assert not p.trust(p.gui)


@pytest.mark.parametrize("which", ["root", "parent", "runtime"])
def test_directory_identity_change_retires_the_whole_verifier(payload, monkeypatch, which):
    p = payload
    assert p.trust(p.gui)
    target = {"root": p.root, "parent": p.root.parent, "runtime": p.root / "MCP" / "_internal"}[which]
    original = install._ordinary
    observed = []

    def substituted(path):
        info = original(path)
        if path != target:
            return info
        observed.append(path)

        class ChangedDirectory:
            # Only the directory's file ID changed. Every leaf, path and timestamp is identical.
            st_ino = info.st_ino + 1

            def __getattr__(self, key):
                return getattr(info, key)

        return ChangedDirectory()

    with monkeypatch.context() as patch:
        patch.setattr(install, "_ordinary", substituted)
        accepted = p.trust(p.mcp)
    assert observed and not accepted
    assert not p.trust(p.gui)


@pytest.mark.parametrize("change", [None, "gui", "mcp"])
def test_pin_rechecks_both_live_processes_around_one_fresh_inventory(payload, monkeypatch, change):
    from dataclasses import replace
    from types import SimpleNamespace
    from bio_ce import handoff_peer as peer
    from .test_handoff_pipe_policy import GUI, MCP

    p = payload
    local = replace(GUI, image=p.gui.image)
    remote = replace(MCP, image=p.mcp.image)
    assert p.trust(local)
    scans = []
    inventory = install._inventory

    def scan(root):
        scans.append(root)
        return inventory(root)

    def inspect(handle, role):
        identity = local if handle == 1 else remote
        assert identity.role == role
        if scans and role == change:
            return replace(identity, created=identity.created + 1)
        return identity

    monkeypatch.setattr(install, "_inventory", scan)
    monkeypatch.setattr(peer, "_open_process", lambda _: 1)
    monkeypatch.setattr(peer, "_inspect", inspect)
    monkeypatch.setattr(peer, "_live", lambda _: None)
    monkeypatch.setattr(peer, "win", SimpleNamespace(CloseHandle=lambda _: None), raising=False)
    with peer.PeerPin(2, remote, local, p.trust) as pin:
        if change:
            with pytest.raises(peer.PipeError):
                pin.check()
        else:
            pin.check()
            # Without Windows sharing locks, every check also verifies a second
            # inventory after hashing. Both roles must share that same work.
            per_check = 1 if install.os.name == "nt" else 2
            assert scans == [p.root] * per_check
            pin.check()
            assert scans == [p.root] * (2 * per_check)
