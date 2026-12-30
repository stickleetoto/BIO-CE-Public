<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
<p align="center"><strong>English</strong> · <a href="README.ko.md" lang="ko">한국어</a></p>

<a name="bio-community-edition"></a>
<img src="docs/brand/bio-ce.webp" width="100%" alt="BIO Community Edition — blue BIO CE logo beside a stack of memory documents">

<h1 align="center">One memory. Multiple AI agents.</h1>

<p align="center">
  <strong>BIO Community Edition</strong> lets Claude Code, Codex and the Claude desktop app share project decisions.
  BIO CE stores your memories locally in SQLite on your Windows PC.
</p>

<p align="center">
  <a href="https://github.com/stickleetoto/BIO-CE-Public/releases/latest"><strong>Download for Windows</strong></a> ·
  <a href="#setup">Install</a> ·
  <a href="#privacy">Data protection</a> ·
  <a href="LICENSE">Apache-2.0</a>
</p>

<p align="center">
  <img src="docs/brand/windows.svg" height="24" alt="Windows 11 x64">
  <img src="docs/brand/storage.svg" height="24" alt="SQLite with FTS5 search">
  <img src="docs/brand/mcp.svg" height="24" alt="MCP over stdio">
</p>

**[Latest available release · 1.2.0](RELEASE_NOTES_v1.2.0.md)** · [Connect another AI tool](#other-ai-tools) ·
[Search across spaces](#search-across-spaces) · [Update](docs/desktop-installation.md#update)

**Release status:** The 1.3.0 installer has been withdrawn. This main-branch README also describes 1.3.0 source features;
for the available 1.2.0 installer, use the [version-specific README](https://github.com/stickleetoto/BIO-CE-Public/blob/v1.2.0/README.md).
If you already installed 1.3.0, read the [downgrade precautions](#update-and-uninstall) first.

A wrong mark follows a memory through edits and moves. Only you can clear it.
Project handoff and memory replacements are off by default. Keep them off for real data until final verification.

## Try a handoff

Why did the team choose SQLite? In this fictional example, you tell Claude Code the reason and ask Codex about
it later. [Connect both tools](#connect-your-ai-tools) and create a project space called **Atlas**. Give Claude Code
permission to save there and Codex permission to read the same space.

<img src="docs/brand/memory-flow.svg" width="100%" alt="Two pixel art cats on a rooftop illustrate how Claude Code and Codex can share a project decision through BIO CE.">

1. **Tell Claude Code why you chose SQLite.** “Remember this in the Atlas space in BIO CE. We chose SQLite because the field laptops
   need to work offline.”
2. **Open Atlas in BIO CE.** Check that the saved memory includes the reason and lists Claude Code as the author.
3. **Ask Codex in a new conversation.** “Look in the Atlas space in BIO CE. Why did we choose SQLite?”

Compare the answer with the saved reason. Each tool decides when to call BIO CE. If the note is missing,
check the tool’s connection mode and space access in **Connections**.

## What BIO CE does

- <img src="docs/brand/space.svg" width="16" alt=""> **Project spaces.** Group decisions by project and link a
  working folder to its space. Tools can create project spaces and move memories. Only you can make a space
  available in every conversation or enable **Personal**. Personal is off by default and applies when you raise
  a personal topic.
- <img src="docs/brand/history.svg" width="16" alt=""> **Revision history.** See who wrote each version, restore
  one, bring back a retracted memory or undo one tool’s changes over a period. **Mark wrong** keeps a memory
  out of ordinary recall. In 1.3.0, a tool with read permission can still read it by ID or ask you about it.
- <img src="docs/brand/save.svg" width="16" alt=""> **Backups and exports.** BIO CE checks backups before restoring
  them and makes automatic backups before risky changes. You can undo an import, export memories or use
  **Copy my context** for a web chat.

### Search across spaces

- **Leave the space blank** to rank matching memories together across all spaces the connection can read,
  except Personal. Each result names its space. An empty or whitespace-only name has the same effect.
- **Name a space** to keep results there. If nothing matches, the tool can see how many matches are in other
  readable spaces. It can ask again without a space. **Personal requires an explicit request and read access.**
- Search uses a shared index. Changes in a space you cannot read can affect the order of the results
  you can read. See [what is known about ranking](docs/known-limitations.md#v12-120).
- BIO CE excludes memories marked wrong before applying the result limit. Search still matches words, gives
  titles extra weight and slightly favors recent changes.

<a name="setup"></a>
<a name="set-up-on-windows-11-x64"></a>

## Install and start (Windows 11 x64)

The currently available Windows 11 x64 installer is **1.2.0**. These steps are for fresh installations or
updates from older versions, not a downgrade from 1.3.0.

1. Download `BIO-CE-Setup-v1.2.0.exe` and `SHA256SUMS.txt` from the same
   [latest available release](https://github.com/stickleetoto/BIO-CE-Public/releases/latest).
   If the available release changes, use its own filename and checksum list.
2. Open PowerShell in the download folder and check the installer.

   ```powershell
   Get-FileHash -Algorithm SHA256 .\BIO-CE-Setup-v1.2.0.exe
   ```

   Compare the entire hash with the installer’s entry in `SHA256SUMS.txt`. **Stop if they differ.**

   The installer is **unsigned**. SmartScreen may warn about an unknown publisher. Keep Windows protections enabled.
3. Run the installer you verified. It installs for your Windows account without administrator rights or a separate
   Python or Git installation. The interface uses the Microsoft Edge WebView2 Runtime included with Windows 11.
4. Open **BIO CE** from the Start menu and read the data notice. On a new installation, Setup creates an empty
   `%LOCALAPPDATA%\BIO-CE` folder. Accepting the notice creates your settings and databases.
   Closing the notice before accepting it leaves the new folder empty.

Starting BIO CE again brings the existing window to the front. See the [installation guide](docs/desktop-installation.md)
for folder options, first start and migration from v0.4.

### Connect your AI tools

For **Claude Code, Codex and the Claude desktop app**, install the tool first. Check `claude --version` or
`codex --version` for the command-line tools. Quit the Claude desktop app completely before changing its connection.

Open **Connections** and choose **Connect** beside a tool, or **Connect all** on first start. Review the changes.
After you confirm, BIO CE backs up the tool’s settings and adds the `bio-ce` MCP entry. It adds recall hooks and
memory instructions where supported. Restart the tool. **Disconnect** removes only BIO CE’s additions.

New connections normally start in **Auto memory**. If approval setup fails for a built-in client, the
connection may stay **Read only**. Check its card. You can choose **Read only** or **Paused** for each tool.
See [Auto Memory](docs/auto-memory.md) and [Codex support](docs/codex-support.md), including hook approval.

### Other AI tools

1. In **Connections → Other AI tool → Create connection…**, name a tool that can start a local stdio MCP server.
2. Paste the matching JSON, TOML or command and environment settings into that tool. **The settings contain a
   secret token and appear only once.** Keep them out of chats and issue reports. Windows clipboard history
   or sync may keep a copy. BIO CE leaves the tool’s files to you and installs no hooks, skills or tool approvals.
3. If you lose the settings, choose **Reissue token** on the same card and replace the settings in the tool.
   The next call with the old token is refused, even by a running server. The author history stays linked to
   the same connection.

The card identifies the first program to use a connection and warns about another program using it.
A warning alone does not block access. When you disconnect, **remove the `bio-ce` entry from the tool yourself**.
See [manual setup and token replacement](docs/desktop-installation.md#connect-another-ai-tool).

### Update and uninstall

If you already installed 1.3.0, do not treat the currently available 1.2.0 installer as an update.
Read the downgrade precautions below first.

Make a backup in **Settings → Backup and restore**. Close BIO CE, its servers and your AI tools. Run the verified installer over the
existing version, then start new conversations. Installing over an existing version keeps the tokens active.
Keeping the same folder preserves the MCP server path.

**Before going back to an earlier version**

**Do not open a migrated data folder with version 1.2 or any older release.**
Updating alone leaves project handoff off. Activation changes both databases. Keep the two
pre-activation backup files together. They cannot undo activation. An older server running from
another folder can keep writing and can return a replaced memory as current. Close those servers too.

Even with projects off, finish any interrupted **Forget completely** operation in 1.3 before considering
a return to 1.2. Version 1.2 can mark deletion complete while leaving original inbox text from 0.4 in place.

After an interrupted move, BIO CE checks the history at startup, before the next managed move and
before a backup. It completes only verified history. An unresolved move blocks backups and restores.
If activation was interrupted or a move cannot be verified, close all BIO CE apps, servers and connected
tools. Copy the entire original data folder with any remaining WAL, SHM and journal files to a separate local folder.
Preserve each existing backup pair in its own local folder by date and time. Do not swap individual files. See
[Project backups and recovery](docs/project-backup-and-recovery.md).

Open **Settings → Apps → Installed apps → BIO Community Edition → Uninstall** in Windows to remove the app.
The uninstaller disconnects the built-in integrations and blocks **Other AI tool** tokens. Remove each manual
`bio-ce` entry in its own tool. The separate data deletion prompt defaults to **No**. If you keep the data,
you can reissue a token on the original card after reinstalling. Deleting the folder cannot guarantee secure erasure.

<a name="privacy"></a>
<a name="what-leaves-your-pc"></a>

## Security boundaries and known limitations

**A connected AI tool may send memories it reads or writes to its model provider as part of your conversation.**
BIO CE itself does not read your chats, call a model, upload memories or listen on a network port.

- **Local files.** Memories, backups and exports are unencrypted. Connection tokens are plain text in the tool’s
  settings. Programs running under your Windows account can read those files.
- **Access changes.** BIO CE checks the connection and token on each new call. A call already in progress may
  finish after you revoke access. BIO CE cannot take back a memory the client has already received.
- **Saving.** BIO CE accepts a tool’s save only when the tool reports that you stated or confirmed the content.
  It relies on that report. Its filters check for secrets and instructions aimed at an AI and can miss them.
  Accepted writes take effect immediately. Refusals appear on the connection card.
- **Limits on changes.** If a connection retracts three memories in ten minutes or changes five memories written
  by another author, BIO CE blocks further actions of that kind until you release the limit.
- **Removal.** Retraction keeps earlier revisions in SQLite. **Forget completely** asks for confirmation and removes
  text from the database, log and control file as far as the app can. Earlier backups, exports and copies already
  sent to a tool may still contain it.
- **Search.** SQLite FTS5 matches words. A different phrasing can miss a memory, and you decide which of two
  conflicting records to trust. The response `name_unavailable` can reveal that a project name or alias is taken.

Read the [security boundaries](docs/security-boundaries.md), [desktop security guide](docs/desktop-security.md)
and [known limitations](docs/known-limitations.md). Report vulnerabilities privately using the [security policy](SECURITY.md).
Use synthetic examples and leave out real memories, settings and tokens.

### Where your data lives

| Item | Default location |
|---|---|
| Memories | `%LOCALAPPDATA%\BIO-CE\data\memories.sqlite3` |
| Connections, spaces and AI activity | `%LOCALAPPDATA%\BIO-CE\data\control.sqlite3` |
| Settings | `%LOCALAPPDATA%\BIO-CE\settings.json` |
| Automatic backups | `%LOCALAPPDATA%\BIO-CE\data\backups` |
| 1.3.0 pre-activation backup pair (`before-projects-…`) | `%LOCALAPPDATA%\BIO-CE\backups` |
| AI tool configuration backups | `%LOCALAPPDATA%\BIO-CE\connections\backups` |
| Program files | `%LOCALAPPDATA%\Programs\BIO-CE` |

Keep the data folder out of cloud sync. Use **Settings → Backup and restore** to back up and restore your data.
Copying individual database files by hand can mix them with the wrong SQLite log.

## Release history and verification

[Changelog](CHANGELOG.md) · [All GitHub releases](https://github.com/stickleetoto/BIO-CE-Public/releases)

[v1.2.0](RELEASE_NOTES_v1.2.0.md) · [v1.1.2](RELEASE_NOTES_v1.1.2.md) · [v1.1.1](RELEASE_NOTES_v1.1.1.md) ·
[v1.1.0](RELEASE_NOTES_v1.1.0.md) · [v1.0.0](RELEASE_NOTES_v1.0.0.md) · [Public release gates](docs/audit/public-release-gates.md)

[1.3.0](RELEASE_NOTES_v1.3.0.md) · [Known limitations](docs/known-limitations.md#v13-130)

[Windows CI #45](https://github.com/stickleetoto/BIO-CE-Public/actions/runs/51912945007) · [Release Qualification #15](https://github.com/stickleetoto/BIO-CE-Public/actions/runs/51920246448)

233 automated installer steps passed. The runner lacked both CLIs, so 22 registration checks did not run. The 23 manual Windows 11 checks are separate.

| Area | Status (v1.3.0) |
|---|---|
| Windows 11 x64 | In a Home VM, five synthetic memories in three spaces survived an upgrade from 1.2.0, restart and reinstall with data retained. The upgrade preserved both CLI connection settings. |
| Upgrades and rollback | Checked before project migration with 1.2.0, 1.1.2, 1.1.1, 1.1.0 and 1.0.0, including backup recovery and reinstall. |
| Codex CLI and Claude Code | Both registered again after reinstall and passed the app’s local MCP checks. The VM used a hard link for `codex.exe`. Live model conversations were not tested. |
| A fresh install in a separate account, the approval window, exports and actual 125% and 150% display scaling | **Not verified** |
| Windows 10 | Outside the support target. Installation unverified. |
| Code signing | **Unsigned**. Check the installer against the release checksum before running it. |

- The [v1.2 limitations](docs/known-limitations.md#v12-120) document a real trial of **Other AI tool** with
  Grok Build 1.0.104 only. They also cover searches over large libraries, delays when the control file is locked
  and a case where an external database rewrite can go undetected.

## Architecture

```mermaid
flowchart LR
    User[You] --> UI[Desktop app]
    UI --> Service[Desktop service]
    Service --> DB[(memories.sqlite3)]
    Service --> Control[(control.sqlite3)]
    Host[Built-in and manually configured clients] <-->|stdio| MCP[BIO-CE-MCP.exe]
    MCP --> DB
    MCP --> Control
    Hooks[Session hooks] -->|recall| DB
```

The desktop app opens a local page in WebView2 through pywebview. It renders memories as plain text and can
call only a fixed set of Python bridge functions. The service uses SQLite with FTS5. The MCP server and supported
session hooks share the local data files. See the [temporal and revision model](docs/temporal-model.md).

## Developer setup

[Project handoff](docs/project-handoff.md) requires the
[Windows trust checks](docs/project-install-trust.md) and a user-confirmed
[backup and migration](docs/project-backup-and-recovery.md).
Keep handoff and memory replacements off for real data until final verification.

For an archived space, the owner can only withdraw the current project approval. The space stays archived.
The app offers no history view, restore or full history deletion there. If cited evidence is missing,
a deletion marker and a matching loss of entries can also result from simultaneous corruption.
The app cannot tell the two causes apart. It cannot treat that state as valid, restore it or send it to an AI.
Only the owner can explicitly withdraw the current approval without viewing its contents, and only if the
[remaining checks pass](docs/known-limitations.md#v13-130). This grants no new permissions.

Use the official python.org CPython 3.12 x64 build. Builds and tests use 3.12.10. Start a fresh PowerShell session
at the repository root.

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

Run the CLI demo and prepare a fresh MCP database with synthetic memories.

```powershell
.\.venv\Scripts\python.exe -m bio_ce demo
.\.venv\Scripts\python.exe -m bio_ce seed-synthetic-mcp-demo --db .test-tmp\mcp-demo.sqlite3
```

The seed command refuses an existing path and leaves the desktop user’s memory database alone.

To build the Windows executables and installer, install [Inno Setup](https://jrsoftware.org/inno-setup) 6.7
and the pinned build tools. The build script downloads the pinned SQLite DLL from sqlite.org and checks its hash.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-build.lock.txt
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\packaging\build_windows.ps1
```

The installer and `SHA256SUMS.txt` go to `dist\<version>`. PyInstaller output and the per-file
`build-manifest.json` go to `build\<version>`. Git ignores both folders. `packaging\verify_release.py` checks
the payload against the manifest, the SQLite version, license notices, the absence of setuptools, the screens
and their runtime.

## MCP integration

BIO CE checks the connection and its token on every tool call. A grant determines which spaces the tool can read.
For `bio_memory_search`, omitting a space returns one ranking with `space_resolution` set to `all_readable`.
Each hit names its space. An explicit space, including the older `project` and `namespace`
arguments, limits the search to that space. With no hits there, `matches_in_other_spaces` reports a count.
See the [v1.2.0 search contract](RELEASE_NOTES_v1.2.0.md#search).

BIO CE applies its memory policy to each write in a revision-checked transaction. A refusal includes a code
and the next step. Other processes running as the same Windows user can open the SQLite files directly.

[MCP integration](docs/mcp-integration.md) · [Auto Memory](docs/auto-memory.md) · [Codex support](docs/codex-support.md)

## Tests and benchmarks

Run window and timing tests serially and the rest in parallel.

```powershell
.\.venv\Scripts\python.exe -m pytest -m "not ui and not timing" --numprocesses=8 --dist=load tests
.\.venv\Scripts\python.exe -m pytest -m "timing and not ui" tests
.\.venv\Scripts\python.exe -m pytest -m ui tests
```

Use `-m data_safety` to select tests for data loss and overwriting (see `tests/bundles.py`). For a Git worktree,
give it its own environment and start pytest with that environment’s interpreter. Replace the worktree path below.

```powershell
$worktree = (Resolve-Path '..\my-worktree').Path
powershell -File scripts\new-worktree-venv.ps1 -Worktree $worktree
Set-Location -LiteralPath $worktree
.\.venv\Scripts\python.exe -m pytest -q tests
```

Avoid copied launchers such as `pytest.exe`. They may still point to another checkout’s interpreter.
`tests/worktree_guard.py` stops such runs. Tests use sandboxed user folders and synthetic data
(`tests/unit/test_test_sandbox.py`). Read the [repository rules](AGENTS.md) before running tests.

The 1k and 10k FTS5 CPU benchmarks use synthetic data in one local process. They exclude MCP framing, host
scheduling and model inference. See the [CPU benchmark methodology](docs/benchmark-methodology.md).

## License

The code is licensed under Apache-2.0; the license does not grant permission to use the "BIO CE" name or logo.
Open [LICENSE](LICENSE) and [NOTICE](NOTICE) in the app’s **Settings**. Contributions use the same license.
See [Contributing](CONTRIBUTING.md) and the [source provenance audit](docs/audit/source-provenance.md).
The audit records the owner’s rights statement and provides no independent legal verification.

The [third-party notices](THIRD_PARTY_NOTICES.md) list bundled components, versions and licenses. The installed
`THIRD_PARTY_NOTICES` also includes license texts for Python packages, pywebview, the WebView2 SDK files,
CPython and its libraries, SQLite, the Visual C++ runtime, the PyInstaller bootloader exception and Inno Setup.
See the [third-party license inventory](docs/THIRD_PARTY_LICENSES.md).
