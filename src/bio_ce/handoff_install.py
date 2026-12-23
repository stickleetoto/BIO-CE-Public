# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Build the onedir inventory or pin an installer-anchored copy for one handoff.

No registry access at import or build time. The pipe layer separately authenticates
the live process, creation time, login and integrity. This is not publisher signing
and cannot defend against arbitrary code already running as the installing user.
"""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from threading import RLock
from typing import Callable, TYPE_CHECKING

if TYPE_CHECKING:
    from bio_ce.handoff_peer import Identity

_MANIFEST = "handoff-manifest.json"
_IMAGES = {"gui": "BIO-CE.exe", "mcp": "MCP/BIO-CE-MCP.exe"}
_GUIDES = {"desktop-installation.md", "desktop-security.md"}
_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-(?:a|b|rc|dev)[0-9]+)?")


@dataclass(frozen=True, slots=True, repr=False)
class Anchor:
    root: Path
    version: str
    digest: str


def installed_anchor() -> Anchor | None:
    """Read only the dedicated per-user values, and only on explicit installed use."""
    if os.name != "nt":
        return None
    import winreg
    from bio_ce import display_version

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\BIO-CE\Handoff", 0,
                            winreg.KEY_QUERY_VALUE | winreg.KEY_WOW64_64KEY) as key:
            values = [winreg.QueryValueEx(key, field) for field in ("InstallRoot", "Version", "ManifestSHA256")]
        if any(kind != winreg.REG_SZ or type(value) is not str for value, kind in values):
            return None
        root, version, digest = (value for value, _ in values)
        if version != display_version() or not re.fullmatch(r"[a-fA-F0-9]{64}", digest):
            return None
        path = Path(root)
        if not path.is_absolute() or str(path) != root:
            return None
        return Anchor(path, version, digest.lower())
    except (OSError, ValueError):
        return None


def _ordinary(path: Path) -> os.stat_result:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("Linked installation path.")
    return info


_FileID = tuple[int, int, int, int]


@dataclass(frozen=True, slots=True)
class _Inventory:
    files: dict[str, _FileID]
    setup: dict[str, _FileID]
    directories: dict[Path, tuple[int, int]]


def _directory_id(info: os.stat_result) -> tuple[int, int]:
    if not stat.S_ISDIR(info.st_mode) or not info.st_ino:
        raise ValueError("Invalid installation directory.")
    return info.st_dev, info.st_ino


def _root(path: Path) -> dict[Path, tuple[int, int]]:
    if not path.is_absolute() or not path.name or ".." in path.parts:
        raise ValueError("Invalid installation root.")
    if os.name == "nt":
        import ctypes
        if not re.fullmatch(r"[a-zA-Z]:", path.drive):
            raise ValueError("A local fixed drive is required.")
        drive_type = ctypes.WinDLL("kernel32", use_last_error=True).GetDriveTypeW
        drive_type.argtypes = [ctypes.c_wchar_p]
        drive_type.restype = ctypes.c_uint
        if drive_type(path.anchor) != 3:  # DRIVE_FIXED
            raise ValueError("A local fixed drive is required.")
    return {part: _directory_id(_ordinary(part)) for part in (*reversed(path.parents), path)}


def _inventory(root: Path) -> _Inventory:
    directories = _root(root)
    files = {}
    setup = {}
    family = None
    seen = set()
    pending = [root]
    while pending:
        directory = pending.pop()
        for path in directory.iterdir():
            name = path.name
            relative = path.relative_to(root).as_posix()
            if (relative.casefold() in seen or name.endswith((" ", ".")) or ":" in name
                    or "\\" in name or any(ord(ch) < 32 for ch in name)):
                raise ValueError("Ambiguous installation path.")
            seen.add(relative.casefold())
            info = _ordinary(path)
            if stat.S_ISDIR(info.st_mode):
                directories[path] = _directory_id(info)
                pending.append(path)
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_ino:
                raise ValueError("Unsupported installation file.")
            identity = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
            # Setup can add one root-only uninstaller family. Keep these files
            # outside the build manifest, but inside the lifetime inventory.
            match = re.fullmatch(r"(unins[0-9]{3})\.(?:exe|dat|msg)", relative)
            if match:
                if family is not None and family != match[1]:
                    raise ValueError("Mixed uninstallers.")
                family = match[1]
            if match or relative in _GUIDES:
                setup[relative] = identity
            else:
                files[relative] = identity
    if family is not None and family + ".exe" not in setup:
        raise ValueError("Incomplete uninstaller.")
    required = {*_IMAGES.values(), "_internal/bio_ce/webview/screens/index.html", "MCP/_internal/base_library.zip"}
    if not required <= files.keys() or not all(
            any(re.fullmatch(prefix + r"_internal/python[0-9]{2,3}t?\.dll", name, re.I) for name in files)
            for prefix in ("", "MCP/")):
        raise ValueError("Incomplete application payload.")
    return _Inventory(files, setup, directories)


def _open(path: Path, pins: ExitStack):
    """Read via the very handle we pin. Retain native handles, not one CRT fd per file."""
    if os.name != "nt":
        return path.open("rb")
    import _winapi
    import msvcrt

    # GENERIC_READ, FILE_SHARE_READ (no write/delete), OPEN_EXISTING, OPEN_REPARSE_POINT.
    handle = _winapi.CreateFile(str(path), 0x80000000, 1, 0, 3, 0x00200000, 0)
    pins.callback(_winapi.CloseHandle, handle)
    process = _winapi.GetCurrentProcess()
    duplicate = _winapi.DuplicateHandle(process, handle, process, 0, False, _winapi.DUPLICATE_SAME_ACCESS)
    try:
        descriptor = msvcrt.open_osfhandle(duplicate, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        _winapi.CloseHandle(duplicate)
        raise
    return os.fdopen(descriptor, "rb")


def _hash(path: Path, identity: tuple[int, int, int, int], pins: ExitStack) -> str:
    digest = sha256()
    with _open(path, pins) as stream:
        info = os.fstat(stream.fileno())
        if ((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns) != identity
                or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
            raise ValueError("Application file changed.")
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _encode(root: Path, version: str, inventory: dict, pins: ExitStack) -> bytes:
    if not _VERSION.fullmatch(version):
        raise ValueError("Invalid display version.")
    records = [{"path": name, "bytes": identity[2], "sha256": _hash(root / name, identity, pins)}
               for name, identity in sorted(inventory.items()) if name != _MANIFEST]
    return json.dumps({"version": version, "roles": _IMAGES, "files": records},
                      sort_keys=True, separators=(",", ":")).encode("utf-8")


def build_manifest(root: Path, version: str) -> bytes:
    """Inventory the finished payload independently of any manifest already in it."""
    with ExitStack() as pins:
        inventory = _inventory(root)
        data = _encode(root, version, inventory.files, pins)
        if inventory != _inventory(root):
            raise ValueError("Application payload changed during build.")
        return data


class InstalledTrust:
    """One verification lifetime. A rejected check permanently closes this instance."""

    def __init__(self, anchor_reader: Callable[[], Anchor | None], version: str) -> None:
        self._reader = anchor_reader
        self._version = version
        self._lock = RLock()
        self._pins = ExitStack()
        self._anchor: Anchor | None = None
        self._snapshot: _Inventory | None = None
        self._setup_hashes: dict[str, str] | None = None
        self._closed = False

    def __enter__(self) -> InstalledTrust:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._pins.close()

    def __call__(self, identity: Identity) -> bool:
        return self._verify((identity,))

    def verify_pair(self, local: Identity, peer: Identity) -> bool:
        """Check both role paths against the same fresh snapshot and pinned handles."""
        return self._verify((local, peer))

    def _verify(self, identities: tuple[Identity, ...]) -> bool:
        with self._lock:
            if self._closed:
                return False
            try:
                anchor = self._reader()
                if (type(anchor) is not Anchor or anchor.version != self._version
                        or not re.fullmatch(r"[0-9a-f]{64}", anchor.digest)
                        or (self._anchor is not None and anchor != self._anchor)):
                    raise ValueError("Invalid installation anchor.")
                if len({identity.role for identity in identities}) != len(identities):
                    raise ValueError("Repeated application role.")
                for identity in identities:
                    expected = anchor.root / _IMAGES[identity.role]
                    if type(identity.image) is not str or os.path.normcase(identity.image) != os.path.normcase(str(expected)):
                        raise ValueError("Incorrect application role.")
                snapshot = _inventory(anchor.root)
                if self._snapshot is not None and self._snapshot != snapshot:
                    raise ValueError("Installation changed.")
                if self._snapshot is None or os.name != "nt":
                    files = snapshot.files
                    setup = {name: _hash(anchor.root / name, identity, self._pins)
                             for name, identity in snapshot.setup.items()}
                    if self._setup_hashes is not None and self._setup_hashes != setup:
                        raise ValueError("Setup files changed.")
                    self._setup_hashes = setup
                    # Never parse or follow paths from a supplied manifest. Reconstruct
                    # the canonical bytes and require both independent hashes to match.
                    actual = _hash(anchor.root / _MANIFEST, files[_MANIFEST], self._pins)
                    if actual != anchor.digest or sha256(_encode(anchor.root, self._version, files,
                                                                 self._pins)).hexdigest() != actual:
                        raise ValueError("Untrusted application payload.")
                    if snapshot != _inventory(anchor.root):
                        raise ValueError("Installation changed during verification.")
                if self._reader() != anchor or self._closed:
                    raise ValueError("Installation changed during handoff.")
                self._anchor, self._snapshot = anchor, snapshot
                return True
            except Exception:
                self.close()
                return False


def _main() -> None:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    root = args.root.absolute()
    data = build_manifest(root, args.version)
    with (root / _MANIFEST).open("xb") as output:
        output.write(data)


if __name__ == "__main__":
    _main()
