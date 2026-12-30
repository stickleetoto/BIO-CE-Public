<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# BIO CE Desktop Installation

[Overview](https://github.com/stickleetoto/BIO-CE-Public) · [Manual MCP setup](#connect-another-ai-tool) · [Update](#update) ·
[Uninstall](#uninstall) · [Data protection](#where-your-data-is-stored)

## Status

BIO Community Edition targets **Windows 11 x64**. Windows 10 is outside the support target.
The installer includes BIO CE and its local MCP server. You can connect supported built-in tools
or configure another client that supports local stdio MCP servers. See the
[release notes and downloads](https://github.com/stickleetoto/BIO-CE-Public/releases/latest)
for the published version, verified upgrade paths and remaining gaps. Automated installer checks on
Windows Server do not establish compatibility with every Windows 11 PC or AI client.

The currently available public installer is **1.2.0**; the 1.3.0 installer has been withdrawn.
This main-branch guide also describes 1.3.0 source features. For 1.2.0, see its
[version-specific installation guide](https://github.com/stickleetoto/BIO-CE-Public/blob/v1.2.0/docs/desktop-installation.md).
If you already installed 1.3.0, read the [downgrade precautions](#going-back-to-an-earlier-version-and-up-again) first.

### Download and verify

1. Download the Windows installer and `SHA256SUMS.txt` from the **same**
   [GitHub release](https://github.com/stickleetoto/BIO-CE-Public/releases/latest).
   If the downloaded filename differs from the example below, use the name on that release.
2. Open PowerShell in the download folder and run this command.

   ```powershell
   Get-FileHash -Algorithm SHA256 .\BIO-CE-Setup-v1.2.0.exe
   ```

3. Compare all of the **Hash** value with the line for that installer in `SHA256SUMS.txt`. Uppercase and
   lowercase letters are equivalent. **If they differ or you are unsure of the source, do not run the file.**

Check the release page for the signing status. If the installer is unsigned, Windows SmartScreen may
warn about an unknown publisher. Keep Windows protections enabled. A checksum alone cannot prove who published a file.

## Install

1. Double-click the installer whose SHA-256 you just verified. Setup installs for your account without
   administrator rights. You do not need to install Python or Git separately. The desktop interface requires
   Microsoft Edge WebView2 Runtime, included with Windows 11.
2. Keep the default `%LOCALAPPDATA%\Programs\BIO-CE` folder or choose another location. Paths may contain
   spaces and Korean characters. Setup refuses locations inside the data folder, `%LOCALAPPDATA%\BIO-CE`.
3. Select **Create a desktop shortcut** if you want one, then **Install**. The wizard uses Korean on Korean
   Windows and English otherwise.
4. Leave **Start BIO CE** selected on the last page or open **BIO CE** later from the Windows Start menu.

Setup installs the desktop app `BIO-CE.exe`, the separate MCP server `MCP\BIO-CE-MCP.exe`, licenses and
documentation. It registers **BIO Community Edition** under **Settings → Apps → Installed apps** for your
account. On a new installation it creates an empty data folder. The databases are created on first use.

## First start

Read the data notice. Accept it to create your settings and databases. Closing the notice before accepting it
leaves a new data folder empty. Open BIO CE once before connecting any AI tools. Starting it again brings the
existing window to the front.

BIO CE does not record conversations. Memories come from a connected tool reporting what you stated or
confirmed, or from an import. The desktop app has no **Add** or **Edit** command for memories.

- **Memories** lets you browse spaces and search. Select a memory to see versions, authors and moves.
  You can restore a version, mark a memory wrong, move it, undo a tool’s changes or choose **Forget completely**.
- **Connections** shows each tool’s status, refusals over the past seven days, limits and update notices.
  You can connect or disconnect, change modes and release a limit here.
- **Settings** includes space details, Personal, language, backups, restore, export, import, **Copy my context**,
  diagnostics and licenses.

On the first start after upgrading from v0.4, BIO CE saves the old waiting reviews, inbox items, suggestions
and conversation candidates to a file. It lists them and asks once what to do with them. You can undo that
choice in **Settings**.

## Connect Codex CLI or Claude Code

Install the tool first. Check that `codex --version` or `claude --version` works in a new terminal. You can
skip a tool marked **Not installed** and use BIO CE without it.

Open **Connections** and select **Connect** beside a tool, or **Connect all** on first start. Review the proposed
changes. After you confirm, BIO CE takes these steps.

1. It backs up the tool’s settings in `%LOCALAPPDATA%\BIO-CE\connections\backups`.
2. It creates a connection with its own token and adds a local stdio MCP entry called `bio-ce`. The entry
   starts `MCP\BIO-CE-MCP.exe`. BIO CE adds recall hooks and memory instructions where supported.
3. It starts the server once with the official MCP SDK and runs a read-only search and read check. If the
   connection fails, BIO CE tries to remove its own entries without overwriting unrelated changes.

Restart the tool and open a new conversation. For Codex, review new or changed hooks using `/hooks`.
See [Codex support](https://github.com/stickleetoto/BIO-CE-Public/blob/main/docs/codex-support.md) for code mode and [Auto Memory](https://github.com/stickleetoto/BIO-CE-Public/blob/main/docs/auto-memory.md) for tool-specific setup.

### Connect the Claude desktop app

Quit the Claude desktop app completely before connecting or disconnecting it. Make the change in BIO CE under
**Connections**, then reopen Claude so it reads the new settings. An open Claude app may overwrite the changes
when it quits. The Claude desktop app has no session hooks.

## Connect another AI tool

Use this path if the client lets you configure a local server that speaks MCP over standard input and output.
You control that client’s settings. BIO CE does not edit its files, add session hooks, install a memory skill
or approve tool calls for you.

1. In BIO CE, open **Connections → Other AI tool → Create connection…**. Name the connection and select **Create**.
2. Choose the format your client uses. Paste the JSON `mcpServers` entry, the TOML `[mcp_servers.bio-ce]` entry,
   or the command and its `BIO_CE_CONNECTION_TOKEN` environment variable into that client’s configuration.
   Keep the server name `bio-ce`. For the command option, set the variable for that server in the client.
3. **The token is shown only once.** Finish pasting before closing the window. Treat the whole snippet as
   sensitive. Keep it out of chat, issue reports, screenshots and shared configuration files.
   The Copy button uses the Windows clipboard. Clipboard history or sync may retain the token. If it
   may have been shared, reissue the token and update the client.
4. Reload the client’s settings and ask it to read a fictional memory. Check the connection card for the first
   program that used it. A warning about a different program is informational. It does not block the program.

Support for a configuration format does not establish that a particular client or model will use BIO CE.

### Replace a token or disconnect

- **Lost settings, suspected exposure or a changed install folder.** Select **Reissue token** on the same
  connection card and replace the settings in that tool. A running server refuses the old token on the next
  call. The connection keeps its identity and the author history of memories it wrote.
- **Disconnect.** Revoke the connection in BIO CE, then remove the `bio-ce` entry and its token from the
  other tool’s settings yourself. BIO CE cannot remove a manual entry for you.

Changing access cannot guarantee that a request already in progress will stop. The client may also retain
information it received before you revoked access.

### Choose a connection mode

New connections normally start in **Auto memory**. If built-in approval setup fails, the connection can
stay **Read only**. Check the mode on its card. Auto memory allows reads and saves in permitted spaces.
BIO CE relies on the tool to report that you stated or confirmed a memory. It checks for secrets and instructions
aimed at an AI. Filters can miss sensitive content. Accepted saves take effect immediately. Refused saves do
not enter a review queue.

Choose **Read only** to allow reads without writes or **Paused** to suspend access. You can turn off session
hooks where supported. For built-in integrations, **Disconnect** backs up the tool’s settings, revokes the
connection and removes the entries BIO CE added.

**Anything a tool reads or writes may be sent to its model provider in your conversation.** BIO CE itself
does not call an AI model. Review the [security boundaries](https://github.com/stickleetoto/BIO-CE-Public/blob/main/docs/security-boundaries.md) and
[desktop security guide](https://github.com/stickleetoto/BIO-CE-Public/blob/main/docs/desktop-security.md) before adding sensitive information. Report vulnerabilities
privately through the [security policy](https://github.com/stickleetoto/BIO-CE-Public/blob/main/SECURITY.md) using synthetic examples only.

### Check the search scope

Try a fictional note in a project space the tool can read. A search with that space named stays there,
including when the client uses the older `project` and `namespace` arguments. If the search finds no matches,
`matches_in_other_spaces` reports a count from other readable spaces. Results from those spaces stay out of
the response.

Omit the space or leave it blank to rank all readable spaces together except Personal. A connection can
search its allowed spaces even if it cannot read General. Each match identifies its space. **Personal must be
named explicitly and the connection must have access.** BIO CE excludes memories marked wrong before counting
results. See [known limitations](https://github.com/stickleetoto/BIO-CE-Public/blob/main/docs/known-limitations.md) for details about ranking.

## Where your data is stored

| Item | Location |
|---|---|
| Memories | `%LOCALAPPDATA%\BIO-CE\data\memories.sqlite3` |
| Connection grants, spaces and AI activity | `%LOCALAPPDATA%\BIO-CE\data\control.sqlite3` |
| Settings | `%LOCALAPPDATA%\BIO-CE\settings.json` |
| Automatic backups | `%LOCALAPPDATA%\BIO-CE\data\backups` |
| Pre-activation pair for project handoff (`before-projects-…`) | `%LOCALAPPDATA%\BIO-CE\backups` |
| AI tool configuration backups | `%LOCALAPPDATA%\BIO-CE\connections\backups` |
| Manual backups | The folder you choose in **Settings → Backup and restore** |

Memories, backups and exports are unencrypted. Connection tokens are plain text in each tool’s settings.
Other programs running under your Windows account can read these files. Retraction keeps earlier revisions
in SQLite. **Forget completely** removes text as far as the app can, and earlier backups and exports may
still contain copies. BIO CE cannot recall information a tool has already received.

### Back up and restore safely

Use **Settings → Backup and restore** to create or restore a backup. Keep `X.sqlite3` and `X.control.sqlite3` together.
Choose a durable folder outside `%TEMP%`, where Windows cleanup tools can delete files.

Keep the pair created before project activation separate. It is outside the normal automatic backup
rotation. No backup made before activation can be restored over an enabled store. Keep both files
for recovery assistance. See [project handoff](https://github.com/stickleetoto/BIO-CE-Public/blob/main/docs/project-handoff.md)
and [project backups and recovery](https://github.com/stickleetoto/BIO-CE-Public/blob/main/docs/project-backup-and-recovery.md).

**Keep the live data folder out of cloud sync and avoid copying individual database files by hand.**
A leftover `memories.sqlite3-wal` can apply changes from another copy to your database.
After an interrupted project move, BIO CE checks the history at startup, before the next managed move
and before a backup. It can complete only a verified history entry. If verification fails, manual and
automatic backups and restores are blocked.

If a move remains unresolved or the app cannot match a database to its log, close all BIO CE apps,
servers and connected tools. Copy the entire original `%LOCALAPPDATA%\BIO-CE` folder, including any
remaining WAL (`-wal`), SHM (`-shm`) and journal files, to a separate local folder. Preserve each existing
backup pair in its own local folder by date and time. Do not swap individual files or overwrite the
originals. Seek recovery help before resuming.

## Update

If you already installed 1.3.0, do not treat the currently available 1.2.0 installer as an update.
Read the [downgrade precautions](#going-back-to-an-earlier-version-and-up-again) first.

**Leave project handoff and memory replacements off for real data.** Updating the program leaves
these features off unless you already enabled them. Starting activation changes both databases.
The app cannot undo it.

1. Make a backup in **Settings → Backup and restore** and [verify the new installer](#download-and-verify).
2. Close every BIO CE app and server, including any running from another folder, and all connected AI tools.
   Older servers can continue writing even after you update. Run the installer over the existing version.
   Using the same folder keeps the MCP server path unchanged.
3. Reopen BIO CE and **start new conversations in Codex and Claude Code**. If you changed the installation
   folder, update each manually configured client using [Reissue token](#replace-a-token-or-disconnect).

Setup can offer to close programs that use files it needs to replace. Check other installations
yourself. Codex does not restart a stopped MCP server in an existing conversation. If memory calls
fail after an update, open a new conversation.

An in-place update keeps manual connection tokens active. [Uninstalling](#uninstall) blocks
them. An update cannot take back information a tool already received. If you are concerned about
previous access to a restricted space, check the connected tool’s conversation history and its provider’s data settings.

### Going back to an earlier version, and up again

**Do not open a migrated data folder with version 1.2 or any older release.**
Older servers can keep writing and return replaced memories as current. Do not use an older app to
restore a backup made before project activation.

**If activation was interrupted or you are unsure, stop.** Close all BIO CE apps, servers and connected
tools. Follow the [file preservation steps](#back-up-and-restore-safely) before seeking recovery help.
Do not repeat activation or swap individual files.

If an older app stopped during a permanent deletion, preserve the entire folder first.
In a verified installation, BIO CE may offer to keep a single remaining memory and mark its
current revision wrong. Choose **No** if you are unsure. Confirming the choice cancels any
pending deletion of that memory. It cannot restore material already erased. Restart BIO CE
after confirmation. A new deletion requires a separate decision in the app.

Consider an earlier installer **only if project activation has never started** on this data folder.
Even with projects off, finish any interrupted **Forget completely** operation in version 1.3
before considering a downgrade. Version 1.2 can report completion while leaving original text
from the old inbox in the database. Reinstalling version 1.3 may leave that text in place.
Back up both files and close BIO CE and connected tools first. Older versions can lack security fixes,
use a different search order or lack settings for manually configured tools. Read the
[release history](https://github.com/stickleetoto/BIO-CE-Public/releases) before downgrading.

**Before updating again, close the older version normally.** Quit BIO CE and end sessions that use its MCP
server. In particular, a forced stop of an early release (0.4.4) can leave unsaved changes in `memories.sqlite3-wal`.
That version did not record ownership of the log, so a newer version may refuse to open it. Moving it aside
loses those last changes.

## Uninstall

1. Open **Settings → Apps → Installed apps → BIO Community Edition → Uninstall** in Windows.
   The uninstaller disconnects the built-in integrations that use this installation. If a tool’s settings
   cannot be changed, it identifies the tool and lets you cancel.
2. For **Other AI tool** connections, the uninstaller blocks the tokens and lists the affected tools.
   **Remove the `bio-ce` entry and token from each tool’s settings yourself.** A silent uninstall records
   the names in its log.
3. Setup asks separately whether to delete `%LOCALAPPDATA%\BIO-CE`. The default **No** keeps your local data,
   including connection names and author history. A silent uninstall (`unins000.exe /VERYSILENT`) always
   keeps the data. Deleting the folder does not guarantee secure erasure.

If you kept your data, you can use the original **Other AI tool** card after reinstalling. Select
**Reissue token** and paste the new settings into the client. The old token stays blocked.

## Developer build

Use Windows 11 x64, the official python.org CPython 3.12 x64 build and
[Inno Setup](https://jrsoftware.org/inno-setup) 6.7. Release builds use CPython 3.12.10 and Inno Setup 6.7.3.
The desktop dependencies are pinned in `requirements-webview.lock.txt`. Follow the
[repository rules](https://github.com/stickleetoto/BIO-CE-Public/blob/main/AGENTS.md) and use a fresh PowerShell session at the repository root.

```powershell
New-Item -ItemType Directory -Force .test-tmp\temp | Out-Null
$bioCeTemp = (Resolve-Path .test-tmp\temp).Path
$env:TEMP = $bioCeTemp
$env:TMP = $bioCeTemp
$env:TMPDIR = $bioCeTemp
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-mcp.lock.txt -r requirements-test.lock.txt -r requirements-build.lock.txt
.\.venv\Scripts\python.exe -m pip install --no-build-isolation --no-deps -r requirements-webview.lock.txt
.\.venv\Scripts\python.exe -m pip install --no-build-isolation --no-deps -e .
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m pytest -q tests
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\packaging\build_windows.ps1
```

`build_windows.ps1` runs PyInstaller with a minimal `PATH`, refuses Universal CRT DLLs picked up from the build
machine, generates icon and version resources, collects third-party notices and compiles `packaging\BIO-CE.iss`.
It writes the installer, `SHA256SUMS.txt` and a per-file `build-manifest.json`. Use `-Python`, `-BuildRoot`
and `-DistRoot` for a separate environment or folder. See [developer setup](https://github.com/stickleetoto/BIO-CE-Public/blob/main/README.md#developer-setup)
and [tests and benchmarks](https://github.com/stickleetoto/BIO-CE-Public/blob/main/README.md#tests-and-benchmarks).
