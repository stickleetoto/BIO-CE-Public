# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Synthetic inventories and module tables only. No setup, registry or executable launch."""

from hashlib import sha256
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from .test_handoff_install import payload  # noqa: F401 - shared synthetic fixture

PACKAGING = Path(__file__).resolve().parents[2] / "packaging"


@pytest.fixture
def verifier(monkeypatch):
    monkeypatch.syspath_prepend(str(PACKAGING))
    import verify_release
    return verify_release


@pytest.mark.parametrize("change", ["none", "missing", "extra", "mixed", "version", "duplicate"])
def test_package_only_reuses_one_pair_and_allows_updated_guides(payload, verifier, change):
    p = payload
    previous = {"version": p.version, "files": json.loads(p.data)["files"]}
    p.manifest.unlink()
    (p.root / "desktop-security.md").write_bytes(b"updated guide")
    if change == "missing":
        (p.root / "_internal/python312.dll").unlink()
    elif change == "extra":
        (p.root / "extra.dll").write_bytes(b"new")
    elif change == "mixed":
        (p.root / "MCP/BIO-CE-MCP.exe").write_bytes(b"other build")
    elif change == "version":
        previous["version"] = "1.2.0"
    elif change == "duplicate":
        previous["files"].append(previous["files"][0])
    assert verifier.reusable_payload(p.root, p.version, previous) is (change == "none")


@pytest.mark.parametrize("change", ["none", "self", "role", "version", "omission", "digest", "uninstaller"])
def test_release_checks_inner_manifest_and_compiler_input(payload, verifier, change):
    p = payload
    data = json.loads(p.data)
    if change == "self":
        data["files"].append({"path": p.manifest.name, "bytes": 1, "sha256": "0" * 64})
    elif change == "role":
        data["roles"]["gui"] = data["roles"]["mcp"]
    elif change == "version":
        data["version"] = "1.2.0"
    elif change == "omission":
        data["files"].pop()
    elif change == "uninstaller":
        (p.root / "unins000.exe").write_bytes(b"unexpected before setup")
    raw = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    p.manifest.write_bytes(raw)
    digest = "0" * 64 if change == "digest" else sha256(raw).hexdigest()
    assert verifier.handoff_payload_matches(p.root, p.version, digest) is (change == "none")


@pytest.mark.parametrize("role,missing", [
    ("gui", "native_review"), ("gui", "desktop_projects"), ("gui", "webview.app"),
    ("mcp", "host_hooks"), ("mcp", "mcp_server"), ("mcp", "cli"),
    ("gui", "handoff_install"), ("mcp", "handoff_runtime"), ("mcp", "storage.project_session"),
])
def test_frozen_role_needs_its_modules_and_actual_package_version(verifier, role, missing):
    modules = set(verifier.PROJECT_MODULES[role])
    assert "bio_ce." + missing in modules

    def archive(version):
        return SimpleNamespace(toc=modules, extract=lambda _: compile(f"__version__ = {version!r}", "fixture", "exec"))

    assert verifier.frozen_role_matches(archive("1.3.0rc1"), role, "1.3.0-rc1")
    assert verifier.frozen_role_matches(archive("1.3.0.dev0"), role, "1.3.0-dev0")
    assert not verifier.frozen_role_matches(archive("1.2.0"), role, "1.3.0-rc1")
    modules.remove("bio_ce." + missing)
    assert not verifier.frozen_role_matches(archive("1.3.0rc1"), role, "1.3.0-rc1")


def test_build_checks_before_compilation_and_release_rechecks():
    script = (PACKAGING / "build_windows.ps1").read_text(encoding="utf-8-sig")
    source = (PACKAGING / "verify_release.py").read_text(encoding="utf-8")
    build = script.split("$payloadRoot = ", 1)[1].split("& $InnoCompiler ", 1)[0]
    assert "if ($PackageOnly)" in build and "reusable_payload(" in build
    assert ".ProductVersion" in script and ".OriginalFilename" in script
    assert "frozen_role_matches(" in build and "handoff_payload_matches(" in build
    assert "handoff_manifest_sha256 = $trustHash" in script
    verify = source.split("def verify(", 1)[1]
    assert "frozen_role_matches(" in verify and "handoff_payload_matches(" in verify


def test_missing_registration_differs_from_access_failure_and_values_are_read_back():
    code = (PACKAGING / "BIO-CE.iss").read_text(encoding="utf-8-sig").casefold().split("[code]", 1)[1]
    assert "regopenkeyexw" in code and "error_file_not_found" in code
    setup = code.split("procedure curstepchanged", 1)[1].split("function dataroot", 1)[0]
    after = setup.split("regwritestringvalue(hkcu, handoffkey, 'manifestsha256'", 1)[1]
    for field in ("installroot", "version", "manifestsha256"):
        assert f"regquerystringvalue(hkcu, handoffkey, '{field}'" in after


def test_handoff_is_never_packaged_as_an_older_release():
    import tomllib

    from bio_ce import __version__, display_version

    project = tomllib.loads((PACKAGING.parent / "pyproject.toml").read_text(encoding="utf-8"))
    assert project["project"]["version"] == __version__
    parsed = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:(?:-dev|-rc|-a|-b)\d+)?", display_version())
    assert parsed is not None
    assert tuple(map(int, parsed.groups())) >= (1, 3, 0)


def test_build_integrates_trust_before_setup_and_clears_it_for_uninstall():
    packaging = Path(__file__).resolve().parents[2] / "packaging"
    script = (packaging / "build_windows.ps1").read_text(encoding="utf-8-sig")
    iss = (packaging / "BIO-CE.iss").read_text(encoding="utf-8-sig")
    assert script.index("handoff-manifest.json") < script.index("/DHandoffManifestSHA256=")
    assert script.index("collect_runtime_notices.py") < script.index("handoff-manifest.json")
    assert "HandoffManifestSHA256" in iss and "Software\\BIO-CE\\Handoff" in iss
    assert "ssInstall" in iss and "ssPostInstall" in iss
    assert "uninsdeletevalue" in iss


def _code():
    text = (Path(__file__).resolve().parents[2] / "packaging" / "BIO-CE.iss").read_text(encoding="utf-8-sig")
    code = text.split("[Code]", 1)[1]
    code = re.sub(r"\{\s+.*?\}", " ", code, flags=re.S)
    return re.sub(r"\s+", " ", code).casefold()


def test_uninstall_uses_the_registered_hand_off_root_before_deleting_any_trust_value():
    code = _code()
    assert r"handoffkey = 'software\bio-ce\handoff'" in code
    uninstall = code.split("procedure curuninstallstepchanged", 1)[1].split("uspostuninstall", 1)[0]
    assert re.search(
        r"if curuninstallstep = usuninstall then\s+(?:begin )?"
        r"if regquerystringvalue\(hkcu, handoffkey, 'installroot', registeredroot\) then\s+(?:begin )?"
        r"if comparetext\(registeredroot, expandconstant\('\{app\}'\)\) = 0 then\s+(?:begin )?"
        r"(?:if not )?clearhandoff\b", uninstall,
    )
    assert uninstall.count("clearhandoff") == 1
    assert "regdelete" not in uninstall
    assert "clearhandoff" not in code.split("function initializeuninstall", 1)[1].split(
        "procedure curuninstallstepchanged", 1)[0]


def test_setup_writes_only_the_three_handoff_values_and_publishes_the_digest_last():
    code = _code()
    setup = code.split("procedure curstepchanged", 1)[1].split("function dataroot", 1)[0]
    assert setup.index("ssinstall") < setup.index("clearhandoff") < setup.index("sspostinstall")
    assert setup.index("getsha256offile") < setup.index("regwritestringvalue")
    names = re.findall(r"regwritestringvalue\(hkcu, handoffkey, '([^']+)'", setup)
    assert names == ["installroot", "version", "manifestsha256"]
    assert setup.rindex("clearhandoff") > setup.rindex("regwritestringvalue")


def test_cleanup_checks_failure_on_the_actual_handoff_values_not_the_language_setting():
    code = _code()
    cleanup = re.split(r"(?:function|procedure) clearhandoff\b", code, maxsplit=1)[1].split(
        "procedure curstepchanged", 1)[0]
    assert "regdeletekey" not in cleanup
    assert "installlanguage" not in cleanup
    names = re.findall(r"regdeletevalue\(hkcu, handoffkey, '([^']+)'", cleanup)
    assert names and names[0] == "manifestsha256" and set(names) == {"manifestsha256", "installroot", "version"}
    for name in names:
        # Verify the postcondition, or require an explicit branch on a failed deletion.
        delete = f"regdeletevalue(hkcu, handoffkey, '{name}')"
        check = f"regvalueexists(hkcu, handoffkey, '{name}')"
        assert check in cleanup.split(delete, 1)[1] or f"if not {delete}" in cleanup
    assert "raiseexception" in cleanup or "result :=" in cleanup


def test_registry_api_imports_pin_the_windows_system_directory():
    code = _code()
    for symbol in ("regopenkeyexw", "regclosekey"):
        assert "external '" + symbol + r"@{sys}\advapi32.dll stdcall'" in code
