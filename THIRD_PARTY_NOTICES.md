<!-- Copyright 2026 stickleetoto | Apache-2.0 for BIO CE annotations; each component keeps its own license -->
# Third-party notices

BIO CE is licensed under Apache-2.0 ([LICENSE](LICENSE), [NOTICE](NOTICE)). The installer also carries the
components below; each keeps its own license, and BIO CE does not relicense them. The full license texts are in
the `THIRD_PARTY_NOTICES` file installed beside the app (**Settings → Third-party notices**), which starts with the
same table, built from the installed packages at build time. More detail (sources, how the build collects the
texts): [Third-party license inventory](docs/THIRD_PARTY_LICENSES.md).

Checked 2026-11-22 against `requirements-mcp.lock.txt`, `requirements-build.lock.txt`, the installed package
metadata, and the file list of the 0.4.5-dev9 build (release qualification run 44973624070). Since 2026-11-24
(owner's decision) **setuptools is left out of the executables**: it carried LGPL-3.0 (`autocommand`) and MPL-2.0
(validate-pyproject) files, and nothing BIO CE runs imports it. The release check fails if it, or any of those
files, is found in a build.

## Licenses that are not permissive, listed first

None of these was changed. Whether they fit how BIO CE is distributed is the owner's call.

| Component | Version | License | Where it is | What it means |
|---|---|---|---|---|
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
| truststore | 0.10.5 | MIT |
| typing-extensions | 4.16.0 | PSF-2.0 |
| typing-inspection | 0.4.4 | MIT |
| uvicorn | 0.54.0 | BSD-3-Clause |

`pydantic-core`, `rpds-py`, and `cryptography` are Rust extensions that link crates statically; those crates'
licenses are represented only by the packages' own license files.

## Runtime and installer components

| Component | Version | License |
|---|---|---|
| CPython | 3.12.10 | PSF-2.0, plus the Windows-build conditions in its `LICENSE.txt` |
| OpenSSL (in CPython) | 3.0.16 | Apache-2.0 |
| SQLite (`sqlite3.dll`, the official build from sqlite.org, in place of CPython's 3.49.1 since 2026-11-29; pinned in `packaging/sqlite-dll.lock.json`) | 3.54.1 | Public domain |
| zlib (in CPython) | 1.3.1 | Zlib |
| expat (in CPython) | 2.7.1 | MIT |
| libmpdec (in CPython) | 2.5.1 | BSD-2-Clause |
| libffi, bzip2, liblzma (in CPython) | as built into CPython 3.12.10 | MIT, bzip2-1.0.6, public domain |
| Tcl/Tk | 8.6.15 | TCL (BSD-style) |
| Microsoft Visual C++ runtime | from CPython 3.12.10 | Microsoft Distributable Code terms (see the first table) |
| PyInstaller bootloader | 6.22.3 | GPL-2.0-or-later WITH Bootloader-exception (see the first table) |
| Inno Setup | 6.7.3 | Inno Setup License (permissive) |

The library versions inside CPython were read from the developer PC's CPython 3.12.10, the version the build uses.
SQLite is the exception: both executables carry the official sqlite.org `sqlite3.dll` named above (its SHA3-256 checked
against the value sqlite.org publishes), and the release check fails on any other file or on a version before 3.51.3.

## The v0.5 webview screens (in `BIO-CE.exe` since 0.5.0-dev4)

The owner chose pywebview 6.2.1 for the v0.5 screens (2026-11-29). These components are in `BIO-CE.exe` only (not in
`BIO-CE-MCP.exe`), pinned with hashes in `requirements-webview.lock.txt`. The installed notices file carries their
texts; for proxy_tools and the WebView2 SDK it uses the copies in `packaging/notices`. pywebview's files for other
systems (Android, 32-bit and ARM Windows) are left out of the build.

| Component | Version | License | Note |
|---|---|---|---|
| pywebview | 6.2.1 | BSD-3-Clause | Copyright (c) 2014-2017, Roman Sirokov |
| pythonnet | 3.2.1 | MIT | |
| clr_loader | 0.3.1 | MIT | |
| bottle | 0.13.4 | MIT | pywebview needs it installed; BIO CE loads its screens as files, without a server |
| proxy_tools | 0.1.0 | MIT (package), code adapted from Werkzeug (BSD-3-Clause) | Ships no license file; both texts are below |
| typing_extensions | 4.16.0 | PSF-2.0 | Already bundled (table above) |
| Microsoft WebView2 SDK (`Microsoft.Web.WebView2.Core.dll`, `…WinForms.dll`, `WebView2Loader.dll`, inside pywebview) | 1.0.3856.49 | Microsoft's BSD-style license (the package's LICENSE.txt, with its NOTICE.txt) | The WebView2 runtime itself is part of Windows and is not shipped |
| domJSON (`dom_json.js`, inside pywebview) | 0.1.2 | MIT | Copyright (c) 2013 Alex Zaslavsky |
| polyfill.js (inside pywebview) | — | MIT (its parts name their authors) | |

**proxy_tools 0.1.0** — the package declares MIT and names Jonathan Tushman as author; its only module says it was
"extracted from Werkzeug", (c) 2013 Armin Ronacher, license BSD. The source archive has no LICENSE file, so these are
the standard texts with the copyright lines the package itself gives:

```
MIT License

Copyright (c) 2014 Jonathan Tushman

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation the
rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit
persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the
Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE
WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR
COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR
OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```

```
Werkzeug (the code proxy_tools was adapted from)

Copyright (c) 2013 by Armin Ronacher and contributors.

Redistribution and use in source and binary forms, with or without modification, are permitted provided that the
following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this list of conditions and the following
   disclaimer.
2. Redistributions in binary form must reproduce the above copyright notice, this list of conditions and the following
   disclaimer in the documentation and/or other materials provided with the distribution.
3. Neither the name of the copyright holder nor the names of its contributors may be used to endorse or promote
   products derived from this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES,
INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY,
WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

## Build tools, not shipped

From `requirements-build.lock.txt`, and setuptools from `requirements-mcp.lock.txt` (the package's build backend);
they build the executables and are not copied into the app.

| Package | Version | License |
|---|---|---|
| setuptools | 84.0.0 | MIT; vendors autocommand 2.2.2 (LGPL-3.0) and validate-pyproject code (MPL-2.0). Left out of the executables since 2026-11-24 |
| altgraph | 0.17.5 | MIT |
| packaging | 25.0 | Apache-2.0 OR BSD-2-Clause |
| pefile | 2024.8.26 | MIT |
| pyinstaller | 6.22.3 | GPL-2.0-or-later WITH Bootloader-exception |
| pyinstaller-hooks-contrib | 2026.9 | GPL-2.0-or-later (standard hooks, run only while building); its run-time hooks are Apache-2.0 |
| pywin32-ctypes | 0.2.3 | BSD-3-Clause |
