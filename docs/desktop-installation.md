<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# BIO CE Desktop Installation

## Status

Use the [latest published Windows installer](https://github.com/stickleetoto/BIO-CE-Public/releases/latest).
Download `BIO-CE-Setup-v1.2.0.exe` and `SHA256SUMS.txt` from the same
[v1.2.0 release](https://github.com/stickleetoto/BIO-CE-Public/releases/tag/v1.2.0).
Read the [release notes](../RELEASE_NOTES_v1.2.0.md) for upgrade and rollback coverage.
This version includes the [v1.1.2 security fixes](../RELEASE_NOTES_v1.1.2.md).

BIO CE targets Windows 11 x64. The automated installer checks ran on Windows Server 2025.
A clean PC without Python and Git and actual client registration remain unverified.
Windows 10 is outside the support target.

The installer and programs are **not code-signed**. When the installer is downloaded from the internet,
Windows SmartScreen may warn that the publisher is unknown. BIO CE never asks you to turn off SmartScreen,
Microsoft Defender, or any other Windows security feature. If you are not sure the file is genuine, do not
run it; compare its SHA-256 with the `SHA256SUMS.txt` published with the release first:

```powershell
Get-FileHash -Algorithm SHA256 .\BIO-CE-Setup-v1.2.0.exe
```

The v1.2.0 installer is 31,237,835 bytes. Its SHA-256 is

```text
6b3e5ad9136a184e83951aa544adf91501c7e097ff463293dde4ff36fe0418d0
```

If the complete value differs, do not run the installer. Back up existing memories before upgrading.

## Install

1. Double-click `BIO-CE-Setup-v1.2.0.exe`. No administrator rights are requested, and no separate Python or Git
   installation is required. The desktop interface uses the Microsoft Edge WebView2 Runtime. The wizard is shown in Korean on Korean Windows and in English otherwise.
2. Keep the default folder or choose another one. The default is:

   ```text
   %LOCALAPPDATA%\Programs\BIO-CE
   ```

   Folders with spaces or Korean characters work. Setup refuses a folder inside the BIO CE data folder
   (`%LOCALAPPDATA%\BIO-CE`) so that program files and personal data never mix.
3. Optionally tick **Create a desktop shortcut**, then select **Install**.
4. Leave **Start BIO CE** ticked on the last page, or start it later from **Start → BIO CE**.

Setup installs only program files: the desktop app `BIO-CE.exe`, the separate MCP server
`MCP\BIO-CE-MCP.exe`, license files, and these documents. It registers a per-user uninstall entry
(**Settings → Apps → Installed apps → BIO Community Edition**). It does not create the memory database.

## First start

BIO CE first explains how your data is handled. Accept it to create your data folder and database; closing the
window creates no file. The screens need the Microsoft Edge WebView2 Runtime, which is part of Windows 11. BIO CE
never records conversations. Memories are saved by a connected AI tool when you stated or confirmed them, under BIO
CE's rules, or by an import; the app itself has no Add or Edit.

- **Memories**: the spaces on the left, one line per memory, one search box. Selecting a memory opens a drawer:
  versions and going back, moves, authors, Mark wrong, move to another space, undo what one tool wrote, Forget
  completely.
- **Connections**: one card per AI tool (Codex, Claude Code, the Claude app): connect or disconnect, refusals in the
  last 7 days, brakes and the hourly write limit (released there), and update notices.
- **Settings**: space details, Personal, language, backups and restore, export, import, copy my context, what
  v0.4 left (with undo), diagnostics, licenses.

Upgrading from v0.4: the first start lists what v0.4 left (waiting reviews, inbox items, suggestions, conversation
candidates) and asks once what to do with it, after writing all of it to a file.

## Where your data is stored

| Item | Location |
|---|---|
| Personal memory database | `%LOCALAPPDATA%\BIO-CE\data\memories.sqlite3` |
| BIO CE settings | `%LOCALAPPDATA%\BIO-CE\settings.json` |
| AI host configuration backups | `%LOCALAPPDATA%\BIO-CE\connections\backups` |
| Connection grants, AI activity log, spaces | `%LOCALAPPDATA%\BIO-CE\data\control.sqlite3` |
| Backups you create | Wherever you choose in **Settings → Create backup…** (two files: `X.sqlite3` and `X.control.sqlite3`; keep them together) |

The database is not encrypted. Retraction hides a memory from BIO CE and from AI hosts but keeps earlier
revisions inside the SQLite file; it is not secure deletion.

**Don't copy or replace the files in `data` by hand, and don't keep the folder in a cloud sync folder (OneDrive,
Dropbox, Google Drive).** SQLite applies the `memories.sqlite3-wal` beside the database whatever file it came from;
one left by a copy or a sync program can be laid over your memories. Use **Settings → Create backup…** and
**Restore** instead. BIO CE refuses to open a data file over a `-wal` it didn't write for that file and explains what
to do; the first step is always to copy the whole data folder somewhere else.

## Update

Run a newer BIO CE installer. Setup finds the existing installation, offers to close BIO CE (and any
`BIO-CE-MCP.exe` started by an AI host) if it is running, replaces the program files, and leaves everything
under `%LOCALAPPDATA%\BIO-CE` untouched. Installing into the same folder keeps existing Codex/Claude
connections valid because the MCP server path does not change.

**After an update, start new conversations in Codex and Claude Code.** Setup closes the BIO CE MCP servers that
AI hosts are running (it asks first; a silent install closes them and records it in its log). Codex does not
start BIO CE again inside a conversation that was open during the update, so memory tools fail there; a new
conversation works. To avoid this, close Codex and Claude Code before you update.

### Going back to an earlier version, and up again

Install the earlier version's installer the same way; your data stays. **Before you install the newer version
again, close the earlier one normally**: quit the BIO CE app and end the Codex and Claude Code sessions that use BIO
CE. Setup closes a BIO CE server that is still running by force, and if v0.4.4 is stopped while it has unsaved
changes in `memories.sqlite3-wal`, the newer version can't tell that file is BIO CE's own (v0.4.4 doesn't record it)
and refuses it; moving it aside, as the app then explains, loses those last changes.

## Uninstall

1. Open **Settings → Apps → Installed apps → BIO Community Edition → Uninstall**. Since v0.4.5 the uninstaller
   first disconnects every AI tool that starts this installation, as **Disconnect** on the Connections page does
   (only what BIO CE added is taken out); if a tool's settings can't be changed, it says which and lets you cancel.
2. Confirm removal. Setup then asks separately whether to delete your local BIO CE data. The default
   answer is **No**, which keeps memories, settings, and configuration backups so that a later reinstall
   picks them up again. A silent uninstall (`unins000.exe /VERYSILENT`) always keeps data.

## Connect Codex CLI or Claude Code

Install the host first and confirm `codex --version` or `claude --version` works in a new terminal. A host
that is not installed is shown as **Not installed** and can simply be skipped; BIO CE works without one.

On **Connections**, select **Connect** for a host (the first start offers **Connect all** for the tools it finds)
and read the confirmation. When you confirm, BIO CE:

1. backs up the host's settings to `%LOCALAPPDATA%\BIO-CE\connections\backups`;
2. creates a connection with its own token and adds one stdio entry named `bio-ce` that starts
   `MCP\BIO-CE-MCP.exe` for your personal database, plus the recall hooks and the memory instructions where the
   host supports them;
3. starts that server once with the official MCP SDK and runs a read-only search/read check. If any step
   fails, everything it added is taken out again.

A new connection is in **Auto memory**: the host may search and read your active memories and save what you stated
or confirmed; secrets, document content and anything you didn't state or confirm are refused, nothing waits for
review, and a retraction can be brought back. You can switch it to **Read only** or **Paused**, and turn its
session hooks off. For Codex's code mode, see [Codex support](codex-support.md). Memories a host
reads or writes become part of your conversation and **may be sent to the AI model provider that host uses**
(for example OpenAI for Codex CLI or Anthropic for Claude Code) under that provider's terms. BIO CE itself
never calls an AI model. **Disconnect** revokes the connection and removes only BIO CE's entries, after another
backup.

## Developer build

Requirements: Windows 11 x64, the official python.org CPython 3.12 x64 installer build, and
[Inno Setup](https://jrsoftware.org/isinfo.php) 6.7 (per-user or per-machine install). The qualification
workflow uses CPython 3.12.10 and Inno Setup 6.7.3. The screens' packages come from `requirements-webview.lock.txt`.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-mcp.lock.txt -r requirements-test.lock.txt -r requirements-build.lock.txt
.\.venv\Scripts\python.exe -m pip install --no-build-isolation --no-deps -r requirements-webview.lock.txt
.\.venv\Scripts\python.exe -m pip install --no-build-isolation --no-deps -e .
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m pytest -q tests
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\packaging\build_windows.ps1
```

`build_windows.ps1` runs PyInstaller with a minimal `PATH`, refuses to package Universal CRT DLLs picked up
from the build machine, generates the icon and version resources, collects third-party notices, compiles
`packaging\BIO-CE.iss`, and writes the installer, `SHA256SUMS.txt`, and a per-file `build-manifest.json`.
Use `-Python`, `-BuildRoot`, and `-DistRoot` to build from a separate environment or folder.
