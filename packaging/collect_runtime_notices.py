# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Collect license text for pinned Python runtime dependencies in the app bundle."""

from __future__ import annotations

import argparse
import hashlib
from importlib import metadata
from pathlib import Path
import re
import sys


# Verbatim copy of python/cpython Doc/license.rst at tag v3.12.10. It carries the
# notices for code the Windows build links in (OpenSSL, expat, libffi, zlib,
# libmpdec, ...) that the installed LICENSE.txt does not repeat.
CPYTHON_INCORPORATED = Path(__file__).resolve().parent / "notices" / "cpython-3.12.10-license.rst"
CPYTHON_INCORPORATED_VERSION = "3.12.10"
CPYTHON_INCORPORATED_SHA256 = "341832873fd316a37927e79385093fbbfd40a467428480835fe435a80cadf4e5"
CPYTHON_INCORPORATED_SOURCE = "https://github.com/python/cpython/blob/v3.12.10/Doc/license.rst"


# Owner 2026-11-24 item D: in requirements-mcp.lock.txt (the build backend) but left out of the executables
# (build_windows.ps1 --exclude-module); its license text stays below, marked so.
NOT_BUNDLED = {"setuptools"}

NOTICES = Path(__file__).resolve().parent / "notices"
# v0.5 V6: the webview screens' packages (owner 2026-11-29/30), pinned in their own lock file beside the MCP one.
WEBVIEW_LOCK = Path(__file__).resolve().parents[1] / "requirements-webview.lock.txt"
# A pinned package that ships no license file: the text BIO CE keeps for it (packaging/notices).
FALLBACK_LICENSES = {"proxy_tools": NOTICES / "proxy_tools-0.1.0-LICENSE.txt"}
# Code inside a package that has its own license (pywebview carries Microsoft's WebView2 SDK and two MIT scripts).
EMBEDDED = (
    ("Microsoft WebView2 SDK 1.0.3856.49 (Microsoft.Web.WebView2.Core.dll, .WinForms.dll, WebView2Loader.dll, inside "
     "pywebview)", (NOTICES / "webview2-sdk-1.0.3856.49-LICENSE.txt", NOTICES / "webview2-sdk-1.0.3856.49-NOTICE.txt")),
    ("domJSON and polyfill.js (inside pywebview)", (NOTICES / "pywebview-6.2.1-js-MIT.txt",)),
)


def _lock_files(lock_path: Path) -> list[Path]:
    """The MCP lock and, when it is there, the webview screens' lock."""
    return [lock_path] + ([WEBVIEW_LOCK] if WEBVIEW_LOCK.is_file() and WEBVIEW_LOCK != lock_path else [])


def _all_locked_names(lock_path: Path) -> list[str]:
    names: list[str] = []
    for path in _lock_files(lock_path):
        names += [name for name in _locked_names(path) if name.lower() not in {n.lower() for n in names}]
    return names


def _locked_names(lock_path: Path) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    for line in lock_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.match(r"^([A-Za-z0-9_.-]+)==", line)
        if match and match.group(1).lower() not in seen:
            names.append(match.group(1))
            seen.add(match.group(1).lower())
    return names


def _license_files(distribution: metadata.Distribution) -> list[tuple[str, bytes]]:
    result: list[tuple[str, bytes]] = []
    for entry in distribution.files or ():
        relative = Path(str(entry))
        name = relative.name.lower()
        if not (
            name.startswith(("license", "licence", "copying", "notice"))
            or "/licenses/" in str(entry).lower()
        ):
            continue
        if relative.suffix.lower() in {".py", ".pyc", ".pyd", ".dll", ".so", ".json"}:
            continue
        try:
            content = distribution.locate_file(entry).read_bytes()
        except OSError:
            continue
        if content and len(content) <= 2_000_000:
            result.append((str(entry).replace("\\", "/"), content))
    return result


def _declared_license(distribution: metadata.Distribution) -> str:
    return (
        distribution.metadata.get("License-Expression")
        or distribution.metadata.get("License")
        or "See included license text"
    ).splitlines()[0].strip()


def summary_lines(lock_path: Path, *, inno_version: str = "6") -> list[str]:
    """The table at the top (owner, 2026-11-22): every bundled component with its version and license, read from
    the installed distributions; THIRD_PARTY_NOTICES.md in the repository holds the same list."""
    rows: list[tuple[str, str, str]] = []
    for name in _all_locked_names(lock_path):
        try:
            distribution = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            continue  # collect() reports it as missing
        license_name = _declared_license(distribution)
        if name.lower() in NOT_BUNDLED:
            license_name += " (pinned for the build only; not in the executables)"
        rows.append((name, distribution.version, license_name))
    runtime = sys.version.split()[0]
    try:
        bootloader = metadata.distribution("pyinstaller").version
    except metadata.PackageNotFoundError:
        bootloader = "(not installed)"
    rows += [
        ("CPython", runtime, "PSF-2.0 and the Windows-build conditions below"),
        ("Tcl/Tk", "8.6", "TCL (BSD-style)"),
        ("Microsoft Visual C++ runtime", f"from CPython {runtime}", "Microsoft Distributable Code terms"),
        ("Microsoft WebView2 SDK", "1.0.3856.49 (in pywebview)", "Microsoft BSD-style license"),
        ("PyInstaller bootloader", bootloader, "GPL-2.0-or-later WITH Bootloader-exception"),
        ("Inno Setup", inno_version, "Inno Setup License"),
    ]
    width = max(len(row[0]) for row in rows) + 2
    version_width = max(len(row[1]) for row in rows) + 2
    return ["Component".ljust(width) + "Version".ljust(version_width) + "License",
            *(name.ljust(width) + found.ljust(version_width) + license_name for name, found, license_name in rows)]


def collect(lock_path: Path, output: Path, *, version: str, installer_license: Path | None = None) -> None:
    sections = [
        f"BIO CE {version} - third-party runtime notices",
        "",
        "BIO CE is licensed under the Apache License 2.0 (see LICENSE and NOTICE in this folder).",
        "Bundled components, their versions and licenses:",
        "",
        *summary_lines(lock_path),
        "",
        "The following license texts are copied from exact installed distributions resolved by requirements-mcp.lock.txt",
        "and requirements-webview.lock.txt (a package that ships none gets the text kept in packaging/notices).",
        "Each upstream component remains under its own license. BIO CE does not relicense these components.",
        "",
    ]
    missing: list[str] = []
    for name in _all_locked_names(lock_path):
        try:
            distribution = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            missing.append(name)
            continue
        license_name = (
            distribution.metadata.get("License-Expression")
            or distribution.metadata.get("License")
            or "See included license text"
        )
        files = _license_files(distribution)
        fallback = FALLBACK_LICENSES.get(name.lower().replace("-", "_"))
        if not files and fallback is not None and fallback.is_file():
            files = [(f"packaging/notices/{fallback.name} (the package ships none)", fallback.read_bytes())]
        sections.extend(
            [
                "=" * 78,
                f"{distribution.metadata.get('Name', name)} {distribution.version}",
                f"Declared license: {license_name}",
                "",
            ]
        )
        if not files:
            missing.append(f"{name} {distribution.version}: no license text in installed distribution")
            continue
        for filename, content in files:
            sections.extend(
                [
                    f"--- {filename} ---",
                    content.decode("utf-8", errors="replace").strip(),
                    "",
                ]
            )

    if any(name.lower() == "pywebview" for name in _all_locked_names(lock_path)):
        for title, paths in EMBEDDED:
            sections.extend(["=" * 78, title, ""])
            for path in paths:
                if not path.is_file():
                    missing.append(f"{title}: {path.name}")
                    continue
                sections.extend([f"--- {path.name} ---", path.read_text(encoding="utf-8").strip(), ""])
    candidates = (Path(sys.base_prefix) / "LICENSE.txt", Path(sys.base_prefix) / "LICENSE")
    python_license = next((path for path in candidates if path.is_file()), None)
    if python_license is None:
        missing.append("CPython runtime license file")
    else:
        sections.extend(
            [
                "=" * 78,
                f"CPython {sys.version.split()[0]} (Python Software Foundation License)",
                "",
                python_license.read_text(encoding="utf-8", errors="replace").strip(),
                "",
            ]
        )
    runtime_version = sys.version.split()[0]
    incorporated = CPYTHON_INCORPORATED.read_bytes() if CPYTHON_INCORPORATED.is_file() else b""
    if runtime_version != CPYTHON_INCORPORATED_VERSION:
        missing.append(
            f"CPython incorporated-software notices for {runtime_version} "
            f"(packaging/notices covers {CPYTHON_INCORPORATED_VERSION})"
        )
    elif hashlib.sha256(incorporated).hexdigest() != CPYTHON_INCORPORATED_SHA256:
        missing.append("unmodified CPython incorporated-software notices")
    else:
        text = incorporated.decode("utf-8")
        start = text.index("Licenses and Acknowledgements for Incorporated Software")
        sections.extend(
            [
                "=" * 78,
                f"CPython {runtime_version} - Licenses and Acknowledgements for Incorporated Software",
                f"Source: {CPYTHON_INCORPORATED_SOURCE}",
                "Covers, among others, OpenSSL (libcrypto-3-x64.dll, libssl-3-x64.dll), expat (pyexpat),",
                "libffi, zlib, and libmpdec (_decimal) as built into the Windows runtime.",
                "SQLite (sqlite3.dll) and liblzma (_lzma) are in the public domain and need no notice.",
                "The sqlite3.dll beside the app is not CPython's: it is the official build from sqlite.org named in",
                "packaging/sqlite-dll.lock.json (3.51.3 or later, for the WAL-reset fix), also public domain.",
                "",
                text[start:].strip(),
                "",
            ]
        )
    tk_license = Path(sys.base_prefix) / "tcl" / "tk8.6" / "license.terms"
    if tk_license.is_file():
        sections.extend(
            [
                "=" * 78,
                "Tcl/Tk 8.6 license terms (bundled with the Python Tk runtime)",
                "",
                tk_license.read_text(encoding="utf-8", errors="replace").strip(),
                "",
            ]
        )
    else:
        missing.append("Tcl/Tk runtime license terms")
    try:
        bootloader = metadata.distribution("pyinstaller")
    except metadata.PackageNotFoundError:
        missing.append("PyInstaller bootloader license")
    else:
        bootloader_files = [item for item in _license_files(bootloader) if "copying" in item[0].lower()]
        if not bootloader_files:
            missing.append("PyInstaller bootloader license text")
        sections.extend(
            [
                "=" * 78,
                f"PyInstaller {bootloader.version} bootloader (embedded in BIO-CE.exe and BIO-CE-MCP.exe;"
                " GPL-2.0-or-later with the PyInstaller bootloader exception)",
                "",
            ]
        )
        for filename, content in bootloader_files:
            sections.extend([f"--- {filename} ---", content.decode("utf-8", errors="replace").strip(), ""])
    if installer_license is not None:
        if not installer_license.is_file():
            missing.append("Inno Setup license text")
        else:
            sections.extend(
                [
                    "=" * 78,
                    "Inno Setup 6 (setup and uninstall programs that install BIO CE)",
                    "",
                    installer_license.read_text(encoding="utf-8", errors="replace").strip(),
                    "",
                ]
            )
    if missing:
        raise RuntimeError("Runtime license materials are incomplete: " + "; ".join(missing))
    output.write_text("\n".join(sections) + "\n", encoding="utf-8", newline="\n")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--lock",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "requirements-mcp.lock.txt",
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--version", required=True, help="BIO CE version shown in the notice header")
    parser.add_argument("--installer-license", type=Path, help="Inno Setup license.txt used to build Setup")
    args = parser.parse_args()
    collect(args.lock, args.output, version=args.version, installer_license=args.installer_license)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
