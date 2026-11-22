# Third-party notices

BIO CE is licensed under Apache-2.0 ([LICENSE](LICENSE), [NOTICE](NOTICE)). The installer also carries the
components below; each keeps its own license, and BIO CE does not relicense them. The full license texts are in
the `THIRD_PARTY_NOTICES` file installed beside the app (**Settings → Third-party notices**), which starts with the
same table, built from the installed packages at build time. More detail (sources, how the build collects the
texts): [Third-party license inventory](docs/THIRD_PARTY_LICENSES.md).

Checked 2026-11-22 against `requirements-mcp.lock.txt`, `requirements-build.lock.txt`, the installed package
metadata, and the file list of the 0.4.5-dev9 build (release qualification run 44973624070).

## Licenses that are not permissive, listed first

None of these was changed. Whether they fit how BIO CE is distributed is the owner's call.

| Component | Version | License | Where it is | What it means |
|---|---|---|---|---|
| autocommand (inside setuptools) | 2.2.2 | LGPL-3.0 | vendored in `setuptools/_vendor`; setuptools is bundled because the build pulls it in, BIO CE never imports it | Weak copyleft. Only two command-line scripts of `jaraco.text` import it, and their file names (`show-newlines.py`, `strip-prefix.py`) can't be imported, so it is probably not in the executables. The build's module list does not record this yet: not confirmed |
| validate-pyproject (generated code and schemas inside setuptools) | as vendored in setuptools 84.0.0 | MPL-2.0 | `setuptools/config/_validate_pyproject`; the `*.schema.json` files are not in the build's file list | File-level weak copyleft: those files stay under MPL-2.0 and their source must stay available. They are unchanged upstream files |
| PyInstaller bootloader | 6.22.3 | GPL-2.0-or-later WITH Bootloader-exception | embedded in `BIO-CE.exe` and `MCP\BIO-CE-MCP.exe` | The exception allows distributing the combined executables under any terms. PyInstaller's run-time hooks, also embedded, are Apache-2.0 |
| Microsoft Visual C++ runtime | from CPython 3.12.10 | Microsoft Distributable Code terms (proprietary, redistributable) | `VCRUNTIME140.dll`, `VCRUNTIME140_1.dll` | May be redistributed with the app; not open source |

## Python packages bundled in both executables

From `requirements-mcp.lock.txt`. The license is the one the installed package declares.

| Package | Version | License |
|---|---|---|
| annotated-types | 0.8.0 | MIT |
| anyio | 4.15.1 | MIT |
| attrs | 26.1.0 | MIT |
| cffi | 2.1.1 | MIT-0 |
| click | 8.5.0 | BSD-3-Clause |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause |
| h11 | 0.16.0 | MIT |
| httpcore2 | 2.15.1 | BSD-3-Clause |
| httpx2 | 2.15.1 | BSD-3-Clause |
| idna | 3.20 | BSD-3-Clause |
| jsonschema | 4.26.0 | MIT |
| jsonschema-specifications | 2025.9.1 | MIT |
| mcp | 2.3.0 | MIT |
| mcp-types | 2.3.0 | MIT |
| opentelemetry-api | 1.45.1 | Apache-2.0 |
| pydantic | 2.14.1 | MIT |
| pydantic-core | 2.50.1 | MIT |
| pycparser | 3.11 | BSD-3-Clause |
| PyJWT | 2.15.1 | MIT |
| pywin32 | 312 | PSF-2.0 |
| python-multipart | 0.0.32 | Apache-2.0 |
| referencing | 0.37.0 | MIT |
| rpds-py | 2026.9.1 | MIT |
| sse-starlette | 3.5.0 | BSD-3-Clause |
| starlette | 1.9.0 | BSD-3-Clause |
| setuptools | 84.0.0 | MIT (vendored packages below) |
| truststore | 0.10.5 | MIT |
| typing-extensions | 4.16.0 | PSF-2.0 |
| typing-inspection | 0.4.4 | MIT |
| uvicorn | 0.54.0 | BSD-3-Clause |

`pydantic-core`, `rpds-py`, and `cryptography` are Rust extensions that link crates statically; those crates'
licenses are represented only by the packages' own license files.

### Vendored inside setuptools 84.0.0

| Package | Version | License |
|---|---|---|
| autocommand (inside setuptools) | 2.2.2 | LGPL-3.0 (see the first table) |
| backports.tarfile | 1.2.0 | MIT |
| importlib_metadata | 8.7.1 | Apache-2.0 |
| jaraco.context | 6.1.0 | MIT |
| jaraco.functools | 4.4.0 | MIT |
| jaraco.text | 4.0.0 | MIT |
| more-itertools | 10.8.0 | MIT |
| packaging | 26.0 | Apache-2.0 OR BSD-2-Clause |
| platformdirs | 4.4.0 | MIT |
| tomli | 2.4.0 | MIT |
| wheel | 0.46.3 | MIT |
| zipp | 3.23.0 | MIT |

## Runtime and installer components

| Component | Version | License |
|---|---|---|
| CPython | 3.12.10 | PSF-2.0, plus the Windows-build conditions in its `LICENSE.txt` |
| OpenSSL (in CPython) | 3.0.16 | Apache-2.0 |
| SQLite (in CPython) | 3.49.1 | Public domain |
| zlib (in CPython) | 1.3.1 | Zlib |
| expat (in CPython) | 2.7.1 | MIT |
| libmpdec (in CPython) | 2.5.1 | BSD-2-Clause |
| libffi, bzip2, liblzma (in CPython) | as built into CPython 3.12.10 | MIT, bzip2-1.0.6, public domain |
| Tcl/Tk | 8.6.15 | TCL (BSD-style) |
| Microsoft Visual C++ runtime | from CPython 3.12.10 | Microsoft Distributable Code terms (see the first table) |
| PyInstaller bootloader | 6.22.3 | GPL-2.0-or-later WITH Bootloader-exception (see the first table) |
| Inno Setup | 6.7.3 | Inno Setup License (permissive) |

The library versions inside CPython were read from the developer PC's CPython 3.12.10, the version the build uses.

## Build tools, not shipped

From `requirements-build.lock.txt`; they build the executables and are not copied into the app.

| Package | Version | License |
|---|---|---|
| altgraph | 0.17.5 | MIT |
| packaging | 25.0 | Apache-2.0 OR BSD-2-Clause |
| pefile | 2024.8.26 | MIT |
| pyinstaller | 6.22.3 | GPL-2.0-or-later WITH Bootloader-exception |
| pyinstaller-hooks-contrib | 2026.9 | GPL-2.0-or-later (standard hooks, run only while building); its run-time hooks are Apache-2.0 |
| pywin32-ctypes | 0.2.3 | BSD-3-Clause |
