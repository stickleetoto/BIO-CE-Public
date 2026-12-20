<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# BIO CE v1.2.0 — Release notes (unreleased)

This candidate adds support for other stdio MCP clients and changes how search combines results
across spaces. It includes the 1.1.2 security changes and keeps the existing database schema.

The current public release is [1.1.2](RELEASE_NOTES_v1.1.2.md). The expected Windows installer name
for this version is `BIO-CE-Setup-v1.2.0.exe`. After publication, compare its SHA-256 with the entry
in `SHA256SUMS.txt` from the same release before running it. Keep your Windows protections enabled.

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

- **Without a space, every space is ranked together.** An AI tool that searches without naming a space now gets one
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

- The database format is unchanged. Keep a backup before upgrading. Installer rollback still needs verification.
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

## Source checks

On a developer PC, sandboxed source tests with synthetic data checked structured refusals for name
collisions, paused writes, and session guidance for both visible and hidden folder links. The checks
included the general non-UI suite, time-sensitive tests and data-safety tests on SQLite 3.49.1.
These are developer checks. Final build qualification and independent review are separate.

## Still to verify

- Independent security review of the final source, including permission changes during a request.
- Desktop screens, exports, the packaged application, upgrades, rollback, uninstall and reinstall.
- Upgrade and rollback with the pinned installers for v1.1.2, v1.1.1, v1.1.0 and v1.0.0.
- Real AI clients, extended endurance testing and a clean Windows PC without Python or Git.
- Performance and search quality for the final candidate. Earlier measurements do not qualify this build.
