# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Use synthetic onedir trees only. Nothing in this suite reads the account's registry."""

from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace

import pytest


@pytest.fixture
def payload(tmp_path):
    from bio_ce.handoff_install import Anchor, build_manifest, InstalledTrust
    root = tmp_path / "installation"
    for path in ("BIO-CE.exe", "_internal/python312.dll", "_internal/bio_ce/webview/screens/index.html",
                 "MCP/BIO-CE-MCP.exe", "MCP/_internal/python312.dll", "MCP/_internal/base_library.zip"):
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(path.encode("utf8"))
    version = "1.3.0"
    data = build_manifest(root, version)
    manifest = root / "handoff-manifest.json"
    manifest.write_bytes(data)
    anchor = Anchor(root, version, sha256(data).hexdigest())
    current = lambda: anchor
    trust = InstalledTrust(lambda: current(), version)
    gui = SimpleNamespace(role="gui", image=str(root / "BIO-CE.exe"))
    mcp = SimpleNamespace(role="mcp", image=str(root / "MCP" / "BIO-CE-MCP.exe"))
    try:
        yield SimpleNamespace(**locals())
    finally:
        trust.close()


def test_exact_identity_for_both_roles_and_no_substitution(payload):
    p = payload
    assert p.build_manifest(p.root, p.version) == p.data
    assert p.trust(p.gui) is True and p.trust(p.mcp) is True
    assert p.trust(SimpleNamespace(role="mcp", image=p.gui.image)) is False
    assert p.trust(SimpleNamespace(role="worker", image=p.gui.image)) is False
    assert p.trust(SimpleNamespace(role="gui", image=str(p.tmp_path / "BIO-CE.exe"))) is False


@pytest.mark.parametrize("case", ["anchor", "version", "manifest", "new_runtime", "gui", "mcp", "screen",
                                  "removed", "missing", "repacked", "unknown_field", "traversal", "duplicate"])
def test_reject_incomplete_mixed_or_unanchored_payload(payload, case):
    p = payload
    anchor = p.anchor
    if case == "anchor":
        anchor = replace(anchor, digest="a"*64)
    elif case == "version":
        anchor = replace(anchor, version="1.2.0")
    elif case == "manifest":
        p.manifest.write_bytes(p.data + b" ")
    elif case == "new_runtime":
        (p.root / "MCP/_internal/other.dll").write_bytes(b"extra")
    elif case == "gui":
        (p.root / "BIO-CE.exe").write_bytes(b"changed")
    elif case == "mcp":
        (p.root / "MCP/_internal/python312.dll").write_bytes(b"changed")
    elif case == "screen":
        (p.root / "_internal/bio_ce/webview/screens/index.html").write_bytes(b"changed")
    elif case == "removed":
        (p.root / "MCP/_internal/base_library.zip").rename(p.tmp_path / "removed")
    elif case == "missing":
        anchor = None
    elif case == "repacked":
        (p.root / "BIO-CE.exe").write_bytes(b"changed")
        p.manifest.write_bytes(p.build_manifest(p.root, p.version))
    else:
        import json
        obj = json.loads(p.data)
        if case == "unknown_field":
            obj["unexpected"] = True
        elif case == "traversal":
            obj["files"][0]["path"] = "../BIO-CE.exe"
        else:
            obj["files"].append(obj["files"][0])
        raw = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()
        p.manifest.write_bytes(raw)
        anchor = replace(anchor, digest=sha256(raw).hexdigest())
    with p.InstalledTrust(lambda: anchor, p.version) as trust:
        assert trust(p.gui) is False and trust(p.mcp) is False


def test_anchor_loss_invalidates_existing_trust_and_cannot_be_rearmed(payload):
    p = payload
    anchor = p.anchor
    with p.InstalledTrust(lambda: anchor, p.version) as trust:
        assert trust(p.mcp) is True
        anchor = None
        assert trust(p.mcp) is False
        anchor = p.anchor
        assert trust(p.mcp) is False


def test_new_dll_after_verification_is_not_silently_accepted(payload):
    p = payload
    assert p.trust(p.gui)
    (p.root / "MCP/bootstrap.dll").write_bytes(b"added")
    assert not p.trust(p.mcp)


def test_uninstaller_and_installation_guide_are_not_roles(payload):
    p = payload
    (p.root / "unins000.exe").write_bytes(b"installer runtime")
    (p.root / "desktop-installation.md").write_text("guide", encoding="utf8")
    assert p.trust(p.gui)
    assert not p.trust(SimpleNamespace(role="gui", image=str(p.root / "unins000.exe")))
