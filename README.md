<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# BIO Community Edition

BIO CE is a local memory for your AI tools on Windows. Claude Code, Codex, and the Claude desktop app connect to it
through a local stdio MCP server: they recall what you told them before, and they save what you state or confirm,
into spaces you can see and manage. BIO CE keeps the memories in SQLite files in your Windows user folder; the
desktop app shows them, who wrote each version, and lets you go back, mark a memory wrong, move it, or forget it
completely.

**v1.1.2** is the current release. It is a security release: if you use 1.1.1, 1.1.0 or 1.0.0, please update. What it
fixes, how to update, and what is and isn't verified: [v1.1.2 release notes](RELEASE_NOTES_v1.1.2.md) and
[Known limitations](docs/known-limitations.md). What v1.1 changed is in the [v1.1.0](RELEASE_NOTES_v1.1.0.md) and
[v1.1.1](RELEASE_NOTES_v1.1.1.md) release notes; the changes of v1.0.0 are in the
[v1.0.0 release notes](RELEASE_NOTES_v1.0.0.md).

This branch prepares **v1.2.0**. The [1.2.0 notes](RELEASE_NOTES_v1.2.0.md) describe connections for
other stdio MCP clients, changes to search across spaces, and the checks still pending. For installation,
use the [latest published release](https://github.com/stickleetoto/BIO-CE-Public/releases/latest).

| Area | Status (v1.1.2) |
|---|---|
| Windows versions actually exercised | v1.1.2: the installer and the installed app on a GitHub-hosted Windows Server 2025 runner, unattended; source tests there and on a Windows 10 Pro PC. Earlier releases: Windows 11 Home x64, build 26200, Korean locale, 100% display scale |
| Automated tests (official CPython 3.12.10, sandboxed) | PASS on the owner's PC; numbers in each candidate report |
| Installer upgrade from v1.1.1, v1.1.0 and v1.0.0, rollback to each, uninstall, reinstall on a GitHub-hosted runner | PASS (the release build's run; numbers in the release notes) |
| A clean Windows PC or account without Python and Git | **NOT VERIFIED** |
| Windows 10, 125%/150% display scaling | **NOT VERIFIED** |
| Code signing | **Not signed** |

Release gates (source publication and installer pre-release are approved separately):
[Public Release Gates](docs/audit/public-release-gates.md).

## What BIO CE does

- **Memories only.** An AI tool's save is kept at once when the tool says you stated or confirmed it; anything else
  is refused, and the tool is told to ask you first. Nothing waits in a queue.
- **Spaces** sort memories: *always* (recalled in every conversation), *project* (recalled when it fits, or when the
  working folder is linked), and *Personal* (only when you raise a personal matter, off until you turn it on). AI
  tools name the space of each save, may create project spaces and move memories; only you change Personal or make a
  space *always*.
- **Every version records its author.** You can go back to an earlier version, bring back a retracted memory, undo
  what one tool wrote in a period, mark a memory wrong (no tool recalls it until the next conversation asks you), or
  forget it completely (Windows asks you to confirm).
- **Brakes.** A connection that retracts 3 memories in 10 minutes, or changes 5 memories another author wrote, is
  stopped from doing it again until you release it. Refusals are counted on each connection's card.
- Backups with validated restore, automatic backups before risky steps, import with undo, export, and "copy my
  context" for web AI chats.
- Runs locally and CPU-first. BIO CE itself does not read your conversations, call a model, upload memory, or start
  a network listener. **Memories a tool reads or writes become part of that conversation** and may be sent to the
  tool's model provider.

Retraction keeps earlier rows in SQLite; **Forget completely** erases a memory's text from the database, its log and
the control file as far as the app can, but **backups and exports made earlier still contain it**. Database and
host-configuration backups are not encrypted.

## Architecture

```mermaid
flowchart LR
    User[You] -->|read, go back, mark wrong, move, forget| UI[Desktop app: WebView2 page + Python bridge]
    UI --> Service[Desktop service]
    Service --> DB[(memories.sqlite3: SQLite + FTS5)]
    Service --> Control[(control.sqlite3: connections, spaces, moves, AI activity)]
    Host[Claude Code, Codex, Claude app] <-->|stdio; per-connection token| MCP[BIO-CE-MCP.exe]
    MCP -->|reads; policy-checked writes| DB
    MCP --> Control
    Hooks[Session hooks] -->|recall at session start and per prompt| DB
```

The page is a local file in a WebView2 window (pywebview): no web server, nothing loaded from outside the app, memory
text shown as text only, and the page can call only a fixed list of the bridge's functions. The installed user
database is `%LOCALAPPDATA%\BIO-CE\data\memories.sqlite3`. App files install under `%LOCALAPPDATA%\Programs\BIO-CE`,
outside the data folder, so updating or removing the app does not remove your memories.

## Install and start (Windows 11 x64)

1. Check the download: `Get-FileHash -Algorithm SHA256 .\BIO-CE-Setup-v<version>.exe` must match `SHA256SUMS.txt`.
   The installer is not code-signed, so Windows SmartScreen may show an unknown-publisher warning. BIO CE never
   asks you to turn off SmartScreen or any other Windows protection.
2. Run the installer. No administrator rights and no Python are needed. The default folder is
   `%LOCALAPPDATA%\Programs\BIO-CE`; you may pick another one (spaces and Korean characters work).
3. Start **BIO CE** from the Start menu. The screens need the Microsoft Edge WebView2 Runtime, which is part of
   Windows 11.
4. Read the first-run data notice. Setup makes the empty data folder (`%LOCALAPPDATA%\BIO-CE`); accepting the
   notice creates your settings and memories in it; closing the window creates nothing.
5. Upgrading from v0.4: the first start lists what v0.4 left (waiting reviews, inbox items, suggestions,
   conversation candidates) and asks once what to do with it, after writing all of it to a file.

Only one BIO CE window runs at a time; starting it again brings the open window to the front.

### Where your data lives

| Item | Location |
|---|---|
| Memories (SQLite) | `%LOCALAPPDATA%\BIO-CE\data\memories.sqlite3` |
| Connections, spaces, AI activity | `%LOCALAPPDATA%\BIO-CE\data\control.sqlite3` |
| Settings | `%LOCALAPPDATA%\BIO-CE\settings.json` |
| Automatic backups | `%LOCALAPPDATA%\BIO-CE\data\backups` |
| AI tool configuration backups | `%LOCALAPPDATA%\BIO-CE\connections\backups` |
| Program files | `%LOCALAPPDATA%\Programs\BIO-CE` (or the folder you chose) |

Don't copy the data files by hand while BIO CE or an AI tool runs, and don't let a sync tool manage the data folder;
restore through **Settings → Backups**.

### Connect your AI tools

Install the tool first (`claude --version` / `codex --version` must work; the Claude desktop app is found where it
installs). In BIO CE open **Connections** and select **Connect** (the first start offers **Connect all**). After your
confirmation BIO CE backs up the tool's settings, then adds the `bio-ce` MCP entry, the recall hooks and the memory
instructions where the tool supports them. **Disconnect** takes out only what BIO CE added. See
[Auto Memory](docs/auto-memory.md) and [Codex support](docs/codex-support.md).

### Update and uninstall

Run a newer installer over the existing one; Setup closes BIO CE and its MCP servers if needed and keeps your data.
Uninstalling (**Settings → Apps → Installed apps → BIO Community Edition → Uninstall**) disconnects every AI tool
first and asks separately whether to delete `%LOCALAPPDATA%\BIO-CE`; the default is **No** (keep). Deleting the folder
is not a secure erase.

See [Desktop Installation](docs/desktop-installation.md) and [Desktop Security](docs/desktop-security.md).

## Developer setup

The developer path uses the official python.org CPython 3.12 x64 build (builds and tests use 3.12.10). From a fresh
PowerShell session at the repository root:

```powershell
New-Item -ItemType Directory -Force .test-tmp\temp | Out-Null
$bioCeTemp = (Resolve-Path .test-tmp\temp).Path
$env:TEMP = $bioCeTemp
$env:TMP = $bioCeTemp
$env:TMPDIR = $bioCeTemp
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-mcp.lock.txt -r requirements-test.lock.txt
.\.venv\Scripts\python.exe -m pip install --no-build-isolation --no-deps -r requirements-webview.lock.txt
.\.venv\Scripts\python.exe -m pip install --no-build-isolation --no-deps -e .
.\.venv\Scripts\python.exe -m pip check
```

Run the synthetic-only CLI demo and prepare a fresh synthetic MCP database:

```powershell
.\.venv\Scripts\python.exe -m bio_ce demo
.\.venv\Scripts\python.exe -m bio_ce seed-synthetic-mcp-demo --db .test-tmp\mcp-demo.sqlite3
```

The seed command refuses an existing path. Its fixture contains synthetic memories only. It does not populate the
desktop user's memory database.

To build the Windows executables and the installer, install the pinned build tools and
[Inno Setup](https://jrsoftware.org/isinfo.php) 6.7, then run the build script (it downloads the pinned SQLite DLL
from sqlite.org and checks its hash):

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-build.lock.txt
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\packaging\build_windows.ps1
```

This emits `BIO-CE-Setup-v<version>.exe` and `SHA256SUMS.txt` under ignored `dist\<version>`, plus the PyInstaller
output and a per-file `build-manifest.json` under ignored `build\<version>`. `packaging\verify_release.py` checks a
build (payload against the manifest, SQLite version, license notices, no setuptools, the screens and their runtime).

## MCP integration

The server serves one project scope per connection. A connection made by the desktop app authenticates with its own
token and takes its scope from its grant. Writes run as one revision-checked transaction each and pass BIO CE's
memory policy; a refusal carries a code and the next step. None of this protects against another process running
as the same Windows user, which can open the SQLite files directly. Details: [MCP Integration](docs/mcp-integration.md),
[Auto Memory](docs/auto-memory.md), [Codex support](docs/codex-support.md).

## Tests and benchmarks

Run the Windows regression suite (window tests and tests with a time limit one at a time, the rest side by side):

```powershell
.\.venv\Scripts\python.exe -m pytest -m "not ui and not timing" --numprocesses=8 --dist=load tests
.\.venv\Scripts\python.exe -m pytest -m "timing and not ui" tests
.\.venv\Scripts\python.exe -m pytest -m ui tests
```

`-m data_safety` runs the tests that guard against data loss and overwriting (see `tests/bundles.py`). In a git
worktree, give it its own environment first and always start the tests as `python -m pytest` with that environment's
interpreter:

```powershell
powershell -File scripts\new-worktree-venv.ps1 -Worktree <worktree folder>
<worktree folder>\.venv\Scripts\python.exe -m pytest -q tests
```

Don't run `pytest.exe` or any other program from `.venv\Scripts`: a copied launcher still names the interpreter it
was made for, so it would test another checkout's code. The tests stop at once when that happens
(`tests/worktree_guard.py`). Tests never touch real user data: they point the user folders at a sandbox
(`tests/unit/test_test_sandbox.py`).

The 1k/10k FTS5 CPU measurements are synthetic, local, in-process measurements; they exclude MCP framing, host
scheduling, and model inference. Methodology: [CPU Benchmark Methodology](docs/benchmark-methodology.md).

## Security boundaries and known limitations

- AI writes pass BIO CE's memory policy (secrets, instructions aimed at an AI, and anything you didn't state or
  confirm are refused) and are recorded in the AI activity log. BIO CE takes the tool's word for "you stated it".
- MCP is stdio-only. Each connection has its own token and mode (Auto memory, Read only, Paused); the grant is
  re-checked on every call. Changing an AI tool's settings needs your confirmation and makes a backup first.
- Tokens sit in the AI tool's user configuration in plain text. Memories, backups and configuration backups are
  plain local files, not encrypted; other programs running as your Windows user can read them.
- FTS5 search is lexical. BIO CE does not decide which source is true or resolve conflicting claims.
- A clean Windows account or VM, Windows 10, real 125%/150% display scaling, and code signing remain open. Report
  vulnerabilities as described in the [Security policy](SECURITY.md).
- Source provenance: **PASS** (2026-10-25); the owner's rights statement is recorded but is not independent legal
  verification.

More detail: [Security Boundaries](docs/security-boundaries.md), [Temporal and Revision Model](docs/temporal-model.md),
[Known Limitations](docs/known-limitations.md), and [Source Provenance Audit](docs/audit/source-provenance.md).

## License

The code is licensed under Apache-2.0; the license does not grant permission to use the "BIO CE" name or logo.

- License text: [LICENSE](LICENSE) (the Apache License 2.0, unchanged). Copyright notice: [NOTICE](NOTICE). Both are
  installed beside the app and open from **Settings**.
- Contributions are provided under the same license: [Contributing](CONTRIBUTING.md).
- Every component bundled in the installer, with its version and license: [third-party notices](THIRD_PARTY_NOTICES.md).

The installed `THIRD_PARTY_NOTICES` file starts with the same table and contains the license texts of the bundled
Python packages (including pywebview and the WebView2 SDK files it carries), CPython 3.12.10 and the libraries built
into it, SQLite, the Microsoft Visual C++ runtime conditions, the PyInstaller bootloader exception, and Inno Setup.
See the [Third-Party License Inventory](docs/THIRD_PARTY_LICENSES.md).
