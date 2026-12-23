# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Verify a built BIO CE release before anyone publishes it.

Checks (each reported as PASS, FAIL, or NOT RUN in the JSON report):

* hashes: the installer's SHA-256 matches SHA256SUMS.txt and build-manifest.json, and every
  payload file still matches the manifest;
* runtime: no Universal CRT DLLs; no test or pytest modules inside either executable; bundled
  BIO CE code carries only relative source paths;
* leaks: no credential patterns, no build-machine user name, profile path, or git e-mail, and no
  identifier whose SHA-256 is on the private hash list (private names are passed only as hashes, so
  this public script never contains them). The list is required: it is checked first (header, line
  count, format) and must find its canary in tests/fixtures/boundary_canary.txt, else the run fails;
* SQLite (owner 2026-11-29): both executables carry the same sqlite3.dll, the file pinned in
  packaging/sqlite-dll.lock.json, at 3.51.3 or later (the WAL-reset fix), not a withdrawn version (3.52.0), with
  the compile options BIO CE needs (FTS5, THREADSAFE=1, ...). CPython 3.12.10's own DLL (3.49.1) fails;
* licenses: every runtime distribution pinned in requirements-mcp.lock.txt has a notice section,
  plus the CPython, PyInstaller bootloader, and Inno Setup notices; LICENSE, NOTICE, and
  THIRD_PARTY_NOTICES are beside the app; the report names any weak-copyleft module found in the executables;
* v0.5 V7: no Tcl/Tk in either executable (the Tk screens were removed).

Usage:
  python verify_release.py --repo REPO --build-root BUILD --dist-root DIST --report OUT.json
         [--private-hashes FILE]   (the hash list, see HASH_LIST_HEADER; or env BIO_CE_PRIVATE_HASHES)

Requires PyInstaller (the build environment) to read the executables' archives.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import subprocess
import sys


CREDENTIALS = {
    "GitHub token": rb"gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}",
    "API key (sk-)": rb"\bsk-(?:ant-|proj-)[A-Za-z0-9_-]{20,}",
    "AWS access key": rb"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",
    "private key": rb"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "Slack token": rb"\bxox[abprs]-[A-Za-z0-9-]{10,}",
}
IDENTIFIER = re.compile(rb"[A-Za-z_][A-Za-z0-9_]{3,63}")
# Beside the app: the license, its notice, and the third-party notices (owner's license decision, 2026-11-22).
LEGAL_FILES = ("LICENSE", "NOTICE", "THIRD_PARTY_NOTICES")
# Bundled code under a weak-copyleft license (THIRD_PARTY_NOTICES.md, first table): recorded, not failed, so the
# report says whether the executables contain it.
COPYLEFT_MODULES = ("autocommand", "setuptools._vendor.autocommand", "setuptools.config._validate_pyproject")
# Owner 2026-11-24 item D: setuptools is left out of the executables; any of these inside fails the check.
NOT_BUNDLED = ("setuptools", "pkg_resources", "_distutils_hack", "distutils", *COPYLEFT_MODULES)
TEXT_SUFFIXES = {".py", ".txt", ".md", ".json", ".toml", ".cfg", ".ini", ".tcl", ".tm", ".html", ".xml", ""}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def identity_patterns(repo: Path) -> dict[str, bytes]:
    """The build machine's own identity, read at run time (never written into this file)."""
    values = {"user name": getpass.getuser(), "profile path": os.environ.get("USERPROFILE", "")}
    try:
        email = subprocess.run(["git", "-C", str(repo), "config", "user.email"], capture_output=True, text=True,
                               timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        email = ""
    values["git e-mail"] = email
    # Shared account names (hosted CI runners) are not a personal identity: third-party wheels built on
    # hosted runners already contain C:\Users\runneradmin.
    shared = {"runneradmin", "user", "admin"}
    # Owner 2026-12-18: the user name counts only as a whole word (no ASCII letter or digit just before or after), and
    # the profile path only when the name in it ends there, so a longer word that starts with the user name (a public
    # handle in a copyright line) is not the build machine's identity. Case is matched as before.
    word_start, word_end = rb"(?<![A-Za-z0-9])", rb"(?![A-Za-z0-9])"
    patterns = {}
    for name, value in values.items():
        if value and len(value) >= 4 and value.lower() not in shared and \
                PureWindowsPath(value).name.lower() not in shared:
            pattern = re.escape(value.encode("utf-8"))
            if name == "user name":
                pattern = word_start + pattern + word_end
            elif name == "profile path":
                pattern = pattern + word_end
            patterns[name] = pattern
    return patterns


# The private-name hash list (owner 2026-11-24, W1): a header with the number of hash lines, then one SHA-256 per
# line, lower-case. "<sha256>" is a whole identifier; "<sha256> <n>" is n characters inside a word (used by the
# pre-push hook only); exactly one "<sha256> canary" is the positive control, the hash of the made-up identifier in
# CANARY_FIXTURE. Every run scans that fixture first and fails when the canary is not found.
HASH_LIST_HEADER = re.compile(r"# bio-ce private hashes v1 lines=(\d+)")
HASH_LINE = re.compile(r"([0-9a-f]{64})(?: (canary|[1-9][0-9]?))?")
CANARY_FIXTURE = Path("tests") / "fixtures" / "boundary_canary.txt"


class HashListError(ValueError):
    pass


def load_private_hashes(path: str | None) -> str | None:
    """The list's text: from a file, else from the BIO_CE_PRIVATE_HASHES secret."""
    return Path(path).read_text(encoding="utf-8") if path else os.environ.get("BIO_CE_PRIVATE_HASHES")


def parse_private_hashes(text: str | None) -> tuple[set[str], str]:
    """(whole-identifier hashes, the canary hash), or HashListError. Nothing is guessed from a damaged list."""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    if not lines:
        raise HashListError("the hash list is empty")
    header = HASH_LIST_HEADER.fullmatch(lines[0])
    if not header:
        raise HashListError("the first line is not '# bio-ce private hashes v1 lines=N'")
    body = lines[1:]
    if len(body) != int(header.group(1)):
        raise HashListError(f"the header says {header.group(1)} lines, the list has {len(body)}")
    whole, canaries = set(), []
    for number, line in enumerate(body, start=2):
        match = HASH_LINE.fullmatch(line)
        if not match:
            raise HashListError(f"line {number} is not '<sha256>', '<sha256> <n>' or '<sha256> canary'")
        if match.group(2) == "canary":
            canaries.append(match.group(1))
        elif match.group(2) is None:
            whole.add(match.group(1))
    if len(canaries) != 1:
        raise HashListError(f"the list has {len(canaries)} canary lines, not 1")
    return whole, canaries[0]


def private_scan_self_test(repo: Path, text: str | None) -> dict:
    """{"check": the check's result, "hashes": the list to scan with, or None when it may not be trusted}."""
    try:
        whole, canary = parse_private_hashes(text)
    except HashListError as error:
        return {"check": {"result": "FAIL", "reason": str(error)}, "hashes": None}
    fixture = repo / CANARY_FIXTURE
    if not fixture.is_file():
        return {"check": {"result": "FAIL", "reason": f"no {CANARY_FIXTURE.as_posix()}"}, "hashes": None}
    found = any(hashlib.sha256(token.lower()).hexdigest() == canary
                for token in IDENTIFIER.findall(fixture.read_bytes()))
    if not found:
        return {"check": {"result": "FAIL", "reason": "the canary was not found in the fixture"}, "hashes": None}
    return {"check": {"result": "PASS", "hashes": len(whole), "canary": "found"}, "hashes": whole}


def scan_bytes(data: bytes, patterns: dict[str, re.Pattern], private: set[str] | None) -> list[str]:
    found = [name for name, pattern in patterns.items() if pattern.search(data)]
    if private:
        for token in set(IDENTIFIER.findall(data)):
            if hashlib.sha256(token.lower()).hexdigest() in private:
                found.append("private identifier (by hash)")
                break
    return found


def archive_modules(exe: Path):
    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(str(exe))
    name = next(entry for entry in archive.toc if "PYZ" in entry)
    return archive.open_embedded_archive(name)


def code_strings(code) -> list[str]:
    values = [code.co_filename, *code.co_names]
    for constant in code.co_consts:
        if isinstance(constant, str):
            values.append(constant)
        elif hasattr(constant, "co_filename"):
            values.extend(code_strings(constant))
    return values


def version_tuple(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split("."))


_SQLITE_FACTS = r"""
import ctypes, json, sys
dll = ctypes.CDLL(sys.argv[1])
dll.sqlite3_libversion.restype = ctypes.c_char_p
dll.sqlite3_sourceid.restype = ctypes.c_char_p
dll.sqlite3_compileoption_get.restype = ctypes.c_char_p
options, index = [], 0
while True:
    value = dll.sqlite3_compileoption_get(index)
    if value is None:
        break
    options.append(value.decode())
    index += 1
print(json.dumps({"version": dll.sqlite3_libversion().decode(), "source_id": dll.sqlite3_sourceid().decode(),
                  "threadsafe": dll.sqlite3_threadsafe(), "compile_options": options}))
"""


def sqlite_dll_facts(dll: Path) -> dict:
    """Version, source id, thread safety and compile options of one sqlite3.dll, read in a separate process so the
    DLL this interpreter already loaded is never mixed in."""
    done = subprocess.run([sys.executable, "-I", "-c", _SQLITE_FACTS, str(dll)], capture_output=True, text=True,
                          timeout=60)
    if done.returncode != 0:
        return {"error": (done.stderr or done.stdout).strip()[-300:]}
    return json.loads(done.stdout)


def sqlite_check(payload: Path, lock: dict) -> tuple[bool, dict]:
    """Both executables carry the locked sqlite3.dll, new enough, not withdrawn, with the required options."""
    found = sorted(payload.rglob("sqlite3.dll"))
    detail: dict = {"files": [p.relative_to(payload).as_posix() for p in found], "problems": []}
    problems = detail["problems"]
    in_mcp = [p for p in found if p.relative_to(payload).parts[0] == "MCP"]  # MCP\ holds BIO-CE-MCP.exe's files
    for exe, own in (("BIO-CE.exe", [p for p in found if p not in in_mcp]), ("BIO-CE-MCP.exe", in_mcp)):
        if len(own) != 1:
            problems.append(f"{exe}: {len(own)} sqlite3.dll files")
    hashes = {sha256(p) for p in found}
    detail["sha256"] = sorted(hashes)
    if len(hashes) != 1:
        problems.append("the two executables carry different sqlite3.dll files")
    if hashes and hashes != {lock["dll_sha256"]}:
        problems.append("sqlite3.dll is not the file pinned in packaging/sqlite-dll.lock.json")
    if found:
        facts = sqlite_dll_facts(found[0])
        detail.update({k: facts.get(k) for k in ("version", "source_id", "threadsafe")})
        if "error" in facts:
            problems.append(f"could not read the DLL: {facts['error']}")
        else:
            version = facts["version"]
            if version_tuple(version) < version_tuple(lock["minimum_version"]):
                problems.append(f"SQLite {version} is older than {lock['minimum_version']} (WAL-reset bug)")
            if version in lock.get("withdrawn_versions", ()):
                problems.append(f"SQLite {version} was withdrawn by sqlite.org")
            missing = [o for o in lock["required_compile_options"] if o not in facts["compile_options"]]
            if missing:
                problems.append(f"missing compile options: {', '.join(missing)}")
            if facts["threadsafe"] == 0:
                problems.append("built without thread safety")
    return bool(found) and not problems, detail


_SHARED = {
    "bio_ce", "bio_ce.project_entry", "bio_ce.handoff_install", "bio_ce.handoff_peer",
    "bio_ce.handoff_pipe", "bio_ce.handoff_wire", "bio_ce.handoff_runtime",
    "bio_ce.storage.project_session", "bio_ce.storage.project_schema", "bio_ce.storage.state_ledger",
}
PROJECT_MODULES = {
    "gui": _SHARED | {"bio_ce.webview.app", "bio_ce.desktop_projects", "bio_ce.native_menu",
                      "bio_ce.native_review", "bio_ce.native_state", "bio_ce.native_replacements"},
    "mcp": _SHARED | {"bio_ce.cli", "bio_ce.mcp_server", "bio_ce.host_hooks", "bio_ce.storage.managed_recall"},
}
_IMAGES = {"gui": "BIO-CE.exe", "mcp": "MCP/BIO-CE-MCP.exe"}
_GUIDES = {"desktop-installation.md", "desktop-security.md"}
_MANIFEST = "handoff-manifest.json"


def frozen_role_matches(pyz, role: str, version: str) -> bool:
    """Read the package version assignment without executing archived code."""
    import dis
    from build_assets import display_version

    if role not in PROJECT_MODULES or not PROJECT_MODULES[role].issubset(pyz.toc):
        return False
    code = pyz.extract("bio_ce")
    if code is None:
        return False
    previous = None
    versions = []
    for op in dis.get_instructions(code):
        if op.opname in ("STORE_NAME", "STORE_GLOBAL") and op.argval == "__version__":
            if not previous or previous.opname != "LOAD_CONST" or type(previous.argval) is not str:
                return False
            versions.append(display_version(previous.argval))
        previous = op
    return versions == [version]


def _records(payload: Path, ignored: set[str]) -> list[dict]:
    """Never follow path strings supplied by a prior manifest."""
    import stat

    result = []
    pending = [payload]
    while pending:
        path = pending.pop()
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Unexpected link in payload.")
        if stat.S_ISDIR(info.st_mode):
            pending.extend(path.iterdir())
            continue
        name = path.relative_to(payload).as_posix()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or re.fullmatch(r"unins[0-9]{3}\.(?:exe|dat|msg)", name, re.I)):
            raise ValueError("Unexpected setup input.")
        if name not in ignored:
            result.append({"path": name, "bytes": info.st_size, "sha256": sha256(path)})
    return sorted(result, key=lambda row: row["path"])


def reusable_payload(payload: Path, version: str, previous: dict) -> bool:
    """Allow repackaging only one previously recorded pair of complete onedir trees."""
    regenerated = _GUIDES | {_MANIFEST, "LICENSE", "NOTICE", "THIRD_PARTY_NOTICES"}
    try:
        if previous["version"] != version:
            return False
        rows = [row for row in previous["files"] if row["path"] not in regenerated]
        return (set(_IMAGES.values()).issubset(row["path"] for row in rows)
                and sorted(rows, key=lambda row: row["path"]) == _records(payload, regenerated))
    except (KeyError, TypeError, ValueError, OSError):
        return False


def handoff_payload_matches(payload: Path, version: str, digest: str) -> bool:
    """Reconstruct the canonical role manifest independently of the outer build inventory."""
    try:
        records = _records(payload, _GUIDES | {_MANIFEST})
        if not set(_IMAGES.values()).issubset(row["path"] for row in records):
            return False
        expected = json.dumps({"version": version, "roles": _IMAGES, "files": records},
                              sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(expected).hexdigest() == digest and (payload / _MANIFEST).read_bytes() == expected
    except (ValueError, OSError):
        return False


def verify(repo: Path, build: Path, dist: Path, hash_list: str | None) -> dict:
    checks: dict[str, dict] = {}

    def check(name: str, ok: bool | None, **detail) -> None:
        checks[name] = {"result": "NOT RUN" if ok is None else ("PASS" if ok else "FAIL"), **detail}

    # First, so a missing or damaged list fails the run instead of a scan that silently finds nothing.
    self_test = private_scan_self_test(repo, hash_list)
    checks["private identifier self-test"] = self_test["check"]
    private = self_test["hashes"]

    manifest = json.loads((build / "build-manifest.json").read_text(encoding="utf-8-sig"))
    installer = dist / manifest["installer"]["name"]
    actual = sha256(installer) if installer.is_file() else None
    sums = (dist / "SHA256SUMS.txt").read_text(encoding="ascii").split() if (dist / "SHA256SUMS.txt").is_file() else []
    check("installer hash", actual is not None and actual == manifest["installer"]["sha256"]
          and sums[:2] == [actual, installer.name], installer=installer.name, sha256=actual,
          bytes=installer.stat().st_size if actual else None, signature=manifest.get("installer_signature"))

    import tomllib
    from build_assets import display_version

    version = display_version(tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"])
    payload = build / "payload"
    check("handoff manifest", manifest.get("version") == version
          and handoff_payload_matches(payload, version, manifest.get("handoff_manifest_sha256")))
    mismatched = [entry["path"] for entry in manifest["files"]
                  if not (payload / entry["path"]).is_file() or sha256(payload / entry["path"]) != entry["sha256"]]
    on_disk = {p.relative_to(payload).as_posix() for p in payload.rglob("*") if p.is_file()}
    extra = sorted(on_disk - {entry["path"] for entry in manifest["files"]})
    check("payload matches manifest", not mismatched and not extra, files=len(on_disk),
          mismatched=mismatched[:10], unlisted=extra[:10])

    crt = [p.name for p in payload.rglob("*.dll") if p.name.lower().startswith("api-ms-win-") or
           p.name.lower() == "ucrtbase.dll"]
    check("no bundled Universal CRT", not crt, found=crt)

    lock = json.loads((repo / "packaging" / "sqlite-dll.lock.json").read_text(encoding="utf-8"))
    ok, detail = sqlite_check(payload, lock)
    check(f"SQLite {lock['minimum_version']} or later in both executables", ok, **detail)

    patterns = {name: re.compile(value) for name, value in {**CREDENTIALS, **identity_patterns(repo)}.items()}
    leaks: dict[str, list[str]] = {}
    for path in payload.rglob("*"):
        if path.is_file():
            hits = scan_bytes(path.read_bytes(), patterns, private if path.suffix.lower() in TEXT_SUFFIXES
                              or path.suffix.lower() in {".exe", ".pyd", ".dll"} else None)
            for hit in hits:
                leaks.setdefault(hit, []).append(path.relative_to(payload).as_posix())
    check("payload leak scan", not leaks, findings={k: v[:5] for k, v in leaks.items()},
          private_hash_list="used" if private is not None else "not usable (see the self-test)")

    for role, image in _IMAGES.items():
        exe = payload / image
        pyz = archive_modules(exe)
        check(f"{exe.name} handoff modules and version", frozen_role_matches(pyz, role, version))
        test_modules = sorted(n for n in pyz.toc if n.split(".")[0] in {"tests", "pytest", "_pytest", "unittest_mock"})
        absolute, code_leaks = [], set()
        for name in pyz.toc:
            if not name.startswith("bio_ce"):
                continue
            code = pyz.extract(name)
            if code is None:
                continue
            strings = code_strings(code)
            if re.match(r"^[A-Za-z]:[\\/]|^/", code.co_filename):
                absolute.append(name)
            blob = "\n".join(strings).encode("utf-8")
            code_leaks.update(scan_bytes(blob, patterns, private))
        check(f"{exe.name} bundled code", not test_modules and not absolute and not code_leaks,
              bio_ce_modules=sum(1 for n in pyz.toc if n.startswith("bio_ce")), test_modules=test_modules[:5],
              absolute_paths=absolute[:5], leaks=sorted(code_leaks),
              copyleft_modules=sorted(n for n in pyz.toc if any(n == m or n.startswith(m + ".")
                                                               for m in COPYLEFT_MODULES)))
        unwanted = sorted(n for n in pyz.toc if any(n == m or n.startswith(m + ".") for m in NOT_BUNDLED))
        check(f"{exe.name} without setuptools", not unwanted, found=unwanted[:10], count=len(unwanted))

    left_in = sorted(p.relative_to(payload).as_posix() for p in payload.rglob("*")
                     if p.is_file() and any(part in NOT_BUNDLED for part in p.relative_to(payload).parts))
    check("payload without setuptools files", not left_in, found=left_in[:10], count=len(left_in))

    absent = [name for name in LEGAL_FILES if not (payload / name).is_file()]
    check("license files beside the app", not absent, missing=absent)

    notices = (payload / "THIRD_PARTY_NOTICES").read_text(encoding="utf-8") if (payload / "THIRD_PARTY_NOTICES").is_file() else ""
    def canonical(name: str) -> str:  # PEP 503: "typing_extensions" and "typing-extensions" are one distribution
        return re.sub(r"[-_.]+", "-", name).lower()

    headers = set()
    for line in notices.splitlines():
        parts = line.strip().split(" ")
        if len(parts) == 2:
            headers.add(f"{canonical(parts[0])} {parts[1]}")
    missing = []
    locks = [repo / "requirements-mcp.lock.txt"] + [p for p in (repo / "requirements-webview.lock.txt",) if p.is_file()]
    for lock in locks:  # v0.5 V6: the webview screens' packages too
        for line in lock.read_text(encoding="utf-8").splitlines():
            match = re.match(r"^([A-Za-z0-9_.-]+)==([^\s;]+)", line)
            if match and f"{canonical(match.group(1))} {match.group(2)}" not in headers:
                missing.append(f"{match.group(1)}=={match.group(2)}")
    extras = {name: name.lower() in notices.lower() for name in ("CPython", "PyInstaller", "Inno Setup")}
    if len(locks) > 1:
        extras["WebView2 SDK"] = "webview2 sdk" in notices.lower()
    check("license notices", bool(notices) and not missing and all(extras.values()), missing=missing,
          runtime_components=extras)

    # v0.5 V6: the webview screens are in the app and carry the page policy (rule 2).
    screens = payload / "_internal" / "bio_ce" / "webview" / "screens"
    index = screens / "index.html"
    page = index.read_text(encoding="utf-8") if index.is_file() else ""
    scripts = sorted(p.name for p in (screens / "js").glob("*.js")) if (screens / "js").is_dir() else []
    check("webview screens in the app", bool(page) and "default-src 'self'" in page and len(scripts) >= 5,
          scripts=scripts)
    # pywebview's WebView2 module looks up all three runtime folders when it loads; the first dev4 build had two
    # removed and stopped at start ("Cannot find win-arm64", 2026-11-30).
    if page:
        runtimes = payload / "_internal" / "webview" / "lib" / "runtimes"
        found = {name: (runtimes / name / "native").is_dir() for name in ("win-arm64", "win-x64", "win-x86")}
        loader = (runtimes / "win-x64" / "native" / "WebView2Loader.dll").is_file()
        check("webview runtime folders", all(found.values()) and loader, folders=found, x64_loader=loader)
        # v0.5 V7: the Tk screens were removed and the build excludes tkinter; nothing of Tcl/Tk may come along.
        tk_names = {"_tkinter.pyd", "tcl86t.dll", "tk86t.dll", "_tcl_data", "_tk_data", "tkinter"}
        tk_found = sorted(str(p.relative_to(payload)) for p in payload.rglob("*") if p.name.lower() in tk_names)
        check("no Tcl/Tk in the executables", not tk_found, found=tk_found[:10])
    return checks


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--build-root", required=True, type=Path)
    parser.add_argument("--dist-root", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--private-hashes")
    args = parser.parse_args(argv)
    checks = verify(args.repo.resolve(), args.build_root.resolve(), args.dist_root.resolve(),
                    load_private_hashes(args.private_hashes))  # the list's text; parsed and self-tested in verify
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(checks, indent=2, ensure_ascii=False), encoding="utf-8")
    for name, result in checks.items():
        print(f"{result['result']:8} {name}")
    return 0 if all(r["result"] != "FAIL" for r in checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
