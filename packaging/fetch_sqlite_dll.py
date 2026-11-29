# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Get the sqlite3.dll named in packaging/sqlite-dll.lock.json, checked, for the build.

usage: python -I fetch_sqlite_dll.py --output FOLDER [--zip FILE]

Downloads the official zip from sqlite.org (or takes --zip), checks its size, its SHA3-256 (the value sqlite.org
publishes) and its SHA-256 against the lock, then writes only sqlite3.dll into FOLDER and checks that file's size and
SHA-256 too. Any difference stops with an error and leaves no DLL behind. Nothing in the zip is run.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
from pathlib import Path
import sys
import urllib.request
import zipfile

LOCK = Path(__file__).resolve().parent / "sqlite-dll.lock.json"


def load_lock() -> dict:
    return json.loads(LOCK.read_text(encoding="utf-8"))


def checked_dll(data: bytes, lock: dict) -> bytes:
    if len(data) != lock["zip_bytes"] or hashlib.sha3_256(data).hexdigest() != lock["zip_sha3_256"] \
            or hashlib.sha256(data).hexdigest() != lock["zip_sha256"]:
        raise SystemExit("the SQLite zip differs from packaging/sqlite-dll.lock.json")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        dll = archive.read("sqlite3.dll")
    if len(dll) != lock["dll_bytes"] or hashlib.sha256(dll).hexdigest() != lock["dll_sha256"]:
        raise SystemExit("sqlite3.dll in the zip differs from packaging/sqlite-dll.lock.json")
    return dll


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--zip", type=Path)
    args = parser.parse_args(argv)
    lock = load_lock()
    if args.zip:
        data = args.zip.read_bytes()
    else:
        request = urllib.request.Request(lock["url"], headers={"User-Agent": "bio-ce-build"})
        data = urllib.request.urlopen(request, timeout=120).read()
    dll = checked_dll(data, lock)
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "sqlite3.dll").write_bytes(dll)
    print(args.output / "sqlite3.dll")
    return 0


if __name__ == "__main__":
    sys.exit(main())
