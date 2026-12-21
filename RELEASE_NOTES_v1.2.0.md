<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# BIO CE v1.2.0 — Release notes

Release date **2026-12-21**

Version 1.2.0 adds support for other stdio MCP clients and changes how search combines results
across spaces. It includes the 1.1.2 security changes and keeps the existing database schema.

Download `BIO-CE-Setup-v1.2.0.exe` (31,228,602 bytes) and `SHA256SUMS.txt` from the
[same release](https://github.com/stickleetoto/BIO-CE-Public/releases/tag/v1.2.0).
The installer is **unsigned**. Keep Windows protections enabled. Before running it, follow the
[verification steps](docs/desktop-installation.md) and compare the entire SHA-256 value.

```text
24eb98f89baa88260734cb885ae4a968349ced800da45e5d67425a6dbb143d16
```

If the values differ, do not run the file. For the security update that this release includes, see
[1.1.2](RELEASE_NOTES_v1.1.2.md).

## Security (the same fix as 1.1.2)

- **The "marked wrong" question follows each connection's read access.** Before, a memory you marked wrong was offered
  to every connected AI tool as its one question (in `bio_memory_start`, `bio_memory_pending` and both hooks), with
  its title, text and ID, even when that connection may not read its space: a Personal memory for a connection
  without Personal access, a project space for a connection with "all project spaces" off, or an archived space. Now
  the marked memories are narrowed to the spaces the connection may read before one is chosen; a memory it may not
  read is never offered, is not noted as asked, and does not use up the conversation's one question. If BIO CE cannot
  tell what a connection may read, it asks nothing.
- **A move history lists a move only when the connection may read both spaces**; any other move is left out entirely.
- Active connections get the same lookup refusal for an unreadable project and an unknown project.
  Suggestions include only readable spaces. A mark outside the connection's scope is treated as absent.
  The built-in General and Personal spaces retain their own access messages.
- Paused connections receive a pause notice before a write looks up a project. These requests cannot
  change memories or fall back to General.
- Session start considers only readable project links. With no visible link, it gives the same General
  guidance as an unlinked folder. Hidden links cannot make a visible folder choice ambiguous.
- **The start of a conversation and the message hook recall the connection's own space only when it may read it**
  (before, a connection not allowed to read General still got General's memories there; the app cannot set this up,
  only a control file edited by hand could).
- A memory marked wrong is still left out of every connection's recall until you resolve it.

## Other AI tools

- **Connections → Other AI tool.** Name the tool; BIO CE makes a connection and shows, once, what to paste into that
  tool's own settings: a JSON snippet (`mcpServers`), a TOML snippet (`[mcp_servers.bio-ce]`) and a command line. The
  token is in `BIO_CE_CONNECTION_TOKEN`. BIO CE never writes the other tool's files (no hooks, no skill, no approvals).
- The connection's card shows the first program that used it, and warns when another program uses it. A lost token is
  reissued on the same connection; the old one is refused at once, also by a server that is already running.
- A built-in connection (Claude Code, Codex, the Claude app) used by a program whose name does not fit says so on its
  card ("another program: …"). Nothing is refused.
- Every tool call of every connection first checks that the connection is still connected and its token still
  current. A disconnected connection or a replaced token is refused on the very next call. A control file that stays
  locked is retried for up to 2 seconds and then refused as busy ("try again in a moment").

## Uninstall

- Uninstalling blocks the tokens of "Other AI tool" connections, because BIO CE cannot remove the entry it never wrote
  in those tools' settings. The connection, its name and the author of what it wrote stay; the uninstaller names those
  tools and says their settings still have a `bio-ce` entry to remove by hand. After reinstalling, "Reissue token" on
  the card makes the tool work again.
- Installing over an installation (an upgrade, or going back to an earlier release) never blocks a token; only the
  uninstall does. A silent uninstall shows no message box and writes the names to the uninstall log.

## Search

- **A search without a space ranks readable project spaces and General together.** An AI tool that searches without naming a space now gets one
  ranking over General and every other space its connection may read, by the same score as before (keyword match,
  title counted more than the text, a small boost for recent changes). Before, results were filled space by space:
  General first, then the "always" spaces, then the others by name, so a better match in a later space could be left
  out. Personal is still searched only when the AI names it; spaces a connection may not read are never searched.
  Each result names its space, and the answer no longer says it searched General: its `space` is empty and
  `space_resolution` is `all_readable`.
- **With a space, only that space.** A search that names a space (also the older way, with `project` and
  `namespace`) searches only that space. Before, a search in one space went on into other spaces when it found fewer
  results than asked for. Now it stays in that space. When nothing matches there, the answer contains nothing from
  other spaces, only how many memories in the other spaces match (`matches_in_other_spaces`), so the AI can search
  again without a space.
- An empty space name, or one of spaces only, counts as no space. A connection that may not read General still
  searches, without a space, every space it may read; it is refused only when it may read none.
- **Memories you marked wrong never take a place.** They were already left out of what AI tools see; now they are left
  out before the number of results is counted, so many marked memories no longer push the others out. This also
  holds for what the conversation-start and message hooks recall; with very many marked memories those hooks could
  fail before.
- Unchanged: the default of 10 results and the maximum of 50, how a single memory is scored, and the order of spaces
  the message hook recalls from (the folder's space, then the "always" spaces).

## Smaller changes

- An AI tool's BIO CE server notes which program uses its connection without waiting for the control file when
  another BIO CE process holds it; it notes it on a later call instead. Before, the first call could wait twice as long
  before it got an answer.

## Coming from 1.1.2 or 1.1.1

- The database format is unchanged. Make a backup before upgrading. See the checks below for rollback coverage.
- An AI tool that searched without a space may now get results from more spaces, in a different order; one that
  searched in a space now gets only that space.
- The 1.1 series uses its earlier search order. Only 1.2 has the dedicated Other AI tool card.

## Known limitations

The v1.2 items are under "v1.2" in [Known limitations](docs/known-limitations.md). In short:

- As in 1.1.1 (see its notes): while the record of a data file still shows an interrupted fold, a program other than
  BIO CE that rewrites that file in place with a later modified time is not noticed.
- When the control file is locked by another BIO CE process, some records that go with a refusal or a question (for
  example "a question was asked") still wait up to busy_timeout before the answer goes out.
- Creating a space with a name or alias already used by a hidden project returns `name_unavailable`.
  This reveals that the requested name is taken. See [Known limitations](docs/known-limitations.md).
- A shared index can change the order of readable results when other spaces change. The effect on
  ranking in practice and any inference about restricted content have not been established.
- Clipboard history or sync may retain copied connection tokens. If you suspect exposure, reissue
  the token and replace the client settings.

## Source checks

Local tests on SQLite 3.49.1 and 3.54.1 covered restricted access, paused writes, folder links
and recovery. Claude independently reviewed the product code, access checks and compatibility before
the bundled guides and their tests changed. The product code stayed the same. The rebuilt installer
and final documentation were checked separately. The local endurance test used synthetic data and
was not independently repeated.

## Installer checks

On Windows Server 2025, both the packaged app and MCP server used SQLite 3.54.1.

- The test suite recorded **1,195 passed** and **13 skipped**, plus 3,443 passing subtests.
  JUnit listed 1,208 test cases. Its total of 4,651 includes subtests. There were no failures or errors.
- All **16 payload checks** passed. The packaged MCP executable passed its separate test.
- A clean installation passed 8 of 10 steps. The 752 installed payload files matched the manifest.
  Both installed guides also matched their source files byte for byte.
- Upgrades from 1.1.2, 1.1.1, 1.1.0 and 1.0.0 each passed 45 of 49 steps. These checks included
  rollback, backup recovery, uninstall and reinstall.
- Installer scenarios recorded **188 passed, 0 failed, 18 NOT RUN**. The two omitted steps on a
  fresh install and four per upgrade required real Claude Code or Codex registration.

<a name="still-to-verify"></a>
## What remains unverified

- Real client registration, reconnection and model-driven use in each supported AI tool.
- A clean Windows 11 PC without development tools, manual checks of the installed desktop screens
  and exports, and actual 125% and 150% display scaling. Windows 10 installation is unverified and
  outside the support target.
- The independent review inspected permission changes during a request in the source only.
  The local endurance run has no independent repetition. The installer is unsigned.

See [known limitations](docs/known-limitations.md).
