<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# BIO CE Desktop Security Boundaries

## Data handling

- The first-run notice is shown before BIO CE creates the personal database.
- A tool in **Auto memory** can ask to save what you stated or confirmed. You can also import memories.
  BIO CE does not read host conversation files or make model calls. For policy details see
  [Auto Memory](https://github.com/stickleetoto/BIO-CE-Public/blob/main/docs/auto-memory.md).
- Personal memory and synthetic demo files use separate paths and separate SQLite stores.
- SQLite memory data is local and unencrypted at rest. Backups and MCP host-config backups are plain files; protect them with the Windows account and filesystem permissions.
- Retraction appends a tombstone and blocks application read/search. Old revision rows remain in SQLite, so retraction is not secure erase.
- Backup restore validates SQLite integrity and the expected schema before staging replacement. Restore refuses an invalid backup and detects known active-reader/WAL conflicts; it is not a transactional multi-process database migration service.

## MCP boundary

The local MCP server uses standard input and output. It has no HTTP listener. Reads use a SQLite
`mode=ro` connection with `query_only`. Writes use a separate transaction. The desktop app asks before
changing built-in client settings. A manual connection requires you to enter the settings yourself.

Each desktop connection has a random token. The server receives it in `BIO_CE_CONNECTION_TOKEN`.
The control database stores its SHA-256 digest. The server checks the connection at startup and again
on each tool call. Disconnecting or replacing a token blocks the old credential on the next call.
The program name shown on a connection card is informational and does not authenticate that program.

- New connections normally start in **Auto memory**. If automatic approval setup fails for a built-in
  client, the connection can stay **Read only**. Check the mode on its card.
- **Read only** allows operations such as search, read and history without memory writes.
  **Paused** suspends access. Legacy servers launched without a connection are read-only.
- **Auto memory** allows policy-checked writes within the connection’s grants. The server checks for
  secrets, injected instructions and information the tool identifies as coming from documents or tools.
  These filters can miss sensitive material. BIO CE relies on the client to report what you confirmed.
  Accepted writes take effect immediately. Rejected writes do not enter a review queue. Retractions
  hide memories immediately and can be undone. Limits apply to frequent writes and retractions.

Space names, projects and namespaces select a scope within the connection’s permissions.
A search without a named space combines readable project spaces and General where allowed.
Personal requires an explicit request and permission. The shared index can affect the order of
readable results. See [known limitations](https://github.com/stickleetoto/BIO-CE-Public/blob/main/docs/known-limitations.md).

A tool’s settings can contain the token in plain text. Programs running as the same Windows user
can read those settings and the SQLite files directly. Treat an entire setup snippet as sensitive.
Clipboard history and sync may keep a copy. If it may have leaked, reissue the token and replace
the settings in that tool.

BIO CE never calls an AI model. Once a host is connected, however, whatever the host reads or writes through
BIO CE's tools or hooks becomes part of that host's conversation and may be sent to the
host's model provider (for example OpenAI for Codex CLI or Anthropic for Claude Code) under that provider's
terms. The first-run notice, the Connections page, and every Connect confirmation state this before a host
is registered.

Where supported, session hooks recall relevant memories at session start and on prompts. The hook
does not save or forward the prompt. Enabling Auto memory can also allow a supported client to run
BIO CE tools without asking on each call. Other tools retain their settings. Manual connections
install no hooks, instructions or approvals.

Before changing a host config, BIO CE writes a local backup. A backup may include secrets or environment values belonging to other MCP servers. BIO CE does not print the CLI's stdout/stderr into the GUI or tests, but the backup remains unencrypted and must be handled as sensitive. On failed SDK verification, it attempts to remove only its matching `bio-ce` entry; if the config changed concurrently it refuses to overwrite the new config and retains the backup.

## Freshness and concurrency

The SQLite store checks the selected revision again in a final fresh transaction. A revision change or retraction committed before that check fails closed. The final check's first SELECT is the read linearization point; a commit after it is ordered after the read, even if the response is delivered later. Strict instant revocation is not claimed.

## Installer boundary

The installer is built with Inno Setup and runs `asInvoker` with `PrivilegesRequired=lowest`: it never
requests elevation and writes only per-user locations: program files under
`%LOCALAPPDATA%\Programs\BIO-CE` (or the folder the user picks), a Start menu shortcut, an optional desktop
shortcut, an `HKCU` uninstall entry and the per-user handoff record described below.
No PowerShell script, execution-policy change, service, scheduled
task, or machine-wide setting is involved. Setup refuses a program folder that overlaps
`%LOCALAPPDATA%\BIO-CE`, and updates replace the frozen runtime folders wholesale so no stale DLL survives.

For builds with a handoff manifest, setup verifies the installed manifest against its embedded digest.
It writes `InstallRoot`, `Version` and `ManifestSHA256` under `HKCU\Software\BIO-CE\Handoff` and reads them
back. Setup clears the previous values before installing. The uninstaller clears them when the recorded
folder matches the installation being removed. These values identify the installation and contain no
memory text. Installing version 1.2 over this version leaves these values in place.
Installing version 1.3 again replaces them. A process controlling the same account
could change both the files and these values.
Keep handoff off if you cannot verify the installation. Never edit the values to make a check pass.

Memory data remains under `%LOCALAPPDATA%\BIO-CE`. Uninstall keeps memories, settings, and configuration
backups unless the user answers **Yes** to a separate prompt whose default is **No**; silent uninstall
always keeps them. Uninstall disconnects managed integrations using this installation. It blocks
manual connection tokens but cannot edit those clients’ settings. Remove their entries yourself.
After reinstalling with retained data, reissue the token before using a manual connection again.

The GUI (`BIO-CE.exe`) and the MCP server (`MCP\BIO-CE-MCP.exe`) are separate PyInstaller programs. The MCP
host starts the server and communicates with it over stdio. Setup does not start the server.
Project review uses a separate local pipe restricted to the same interactive logon. An authenticated
connection still needs access to the current space. Only the native desktop window can accept a proposal.
BIO CE records local activity in its control
database. Protect diagnostic exports and host backups. Inno Setup writes its own install log to `%TEMP%`; it
contains file paths, not memory content.

## Signing and Windows security

The installer is **not code-signed**. Windows SmartScreen may show an unknown-publisher warning for a downloaded
installer, and Microsoft Defender scans it like any other program. BIO CE does not ask users to disable or
bypass SmartScreen, Defender, User Account Control, or any other Windows protection; verify the published
SHA-256 instead. To start the npm-installed Codex CLI wrapper (`codex.ps1`) the Connections page runs
Windows PowerShell with `-ExecutionPolicy Bypass` for that single child process only. It does not change
the user or machine execution policy.

BIO CE has no auto-update, telemetry, encryption at rest, or production incident/backup service. The test
report distinguishes source tests, synthetic host CLI/SDK checks, actual model calls, and clean-machine
install evidence. It does not treat a synthetic fixture or SDK client as proof that an AI model called a
tool.
