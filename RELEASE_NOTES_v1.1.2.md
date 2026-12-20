<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# BIO CE v1.1.2 — Security Release Notes

v1.1.2 is a security release. It corrects how BIO CE applies each AI connection's read access. It adds no features and
changes neither the data files' format nor the search. Your data files keep their format; 1.1.1, 1.1.0 and 1.0.0 still
open what 1.1.2 writes.

**Who should update:** everyone who uses 1.1.1, 1.1.0 or 1.0.0. It matters most if you use Personal, if you turned
"all project spaces" off for a connection, or if you archived a space, and you have marked a memory wrong.

**Which versions are affected:** 1.1.1 (shown by test), and 1.1.0 and 1.0.0 (they contain the same code; not run again
for this release).

## What was wrong

1. **The "marked wrong" question ignored the connection's read access.** When you marked a memory wrong, BIO CE offered
   it as the one question for the next conversation to every connected AI tool, at the start of a conversation
   (`bio_memory_start`, the session-start hook), in `bio_memory_pending`, and in the message hook. It did so even when
   that connection was not allowed to read the space the memory is in: for example a Personal memory, for a connection
   that was never given Personal access; a memory in a project space, for a connection with "all project spaces" off;
   or a memory in an archived space. The question includes the memory's title and text (the MCP tools the whole text,
   the hooks the first 220 characters) and its ID. Depending on the host, these details could reach its
   model provider. BIO CE also noted that connection as having asked about it.
2. **A memory's move history showed moves from or to spaces the connection may not read**, with those spaces' names.
3. **The start of a conversation recalled General even for a connection not allowed to read it.** The app cannot set
   this up; it could only happen with a control file edited by hand.
4. **Some answers told a connection about spaces it may not read.** Resolving a mark (`bio_memory_resolve_flag`) on a
   memory in such a space named that space; a space name that matched nothing suggested such spaces' names; creating a
   space named or listed similar ones among them; and naming such a space (by its name, id or project value) was
   refused differently from a space that does not exist, which showed that it exists (and, through the project value,
   its name).
5. **A paused connection's write, and the folder hint at the start of a conversation, could show that a project space
   exists.** A paused connection that named a space in a write was told "paused" for a space that exists and "unknown"
   for one that does not. And when the working folder was linked to a space the connection may not read, the first
   lines of the conversation differed from those for a folder with no link.

## What 1.1.2 changes

- A connection is asked only about a memory it may read the ordinary way. BIO CE narrows the marked memories to the
  spaces that connection may read before it chooses one, so a memory it may not read is never offered, is not noted as
  asked, and does not use up the conversation's one question. If BIO CE cannot tell what a connection may read, it
  asks nothing.
- A move history lists a move only when the connection may read both spaces; any other move is left out entirely.
- The start of a conversation and the message hook recall the connection's own space (General for most) only when
  that connection may read it.
- Active connections get the same lookup refusal for an unreadable project and an unknown project.
  Suggestions include only readable spaces. A mark outside the connection's scope is treated as absent.
  The built-in General and Personal spaces retain their own access messages.
- Paused connections receive a pause notice before a write looks up a project. These requests cannot
  change memories or fall back to General.
- Session start considers only readable project links. With no visible link, it gives the same General
  guidance as an unlinked folder. Hidden links cannot make a visible folder choice ambiguous.
- A memory marked wrong is still left out of every connection's recall until you resolve it, as before.

## How to update

1. Download `BIO-CE-Setup-v1.1.2.exe` and `SHA256SUMS.txt` from this release and check the file:
   `Get-FileHash -Algorithm SHA256 .\BIO-CE-Setup-v1.1.2.exe` must print the value in `SHA256SUMS.txt`.
2. Run the installer over your current version. Setup closes BIO CE and its MCP servers if needed. No administrator
   rights are needed.

The installer is **not code-signed**, so Windows SmartScreen may show an unknown-publisher warning. BIO CE never asks
you to turn off SmartScreen or any other Windows protection.

Your memories, spaces, connections and marks stay as they are. If you like, make a backup first in
**Settings → Backups**. Going back to 1.1.1, 1.1.0 or 1.0.0 opens what 1.1.2 wrote, but those versions do not have
this fix.

## What BIO CE cannot take back

What an AI tool already received in an earlier conversation cannot be taken back by BIO CE. If you marked a Personal
memory wrong (or one in a space a connection may not read) while that tool was connected, you can review that tool's
conversation history and its provider's data settings.

## Known limitations

- Creating a space with a name or alias already used by a hidden project returns `name_unavailable`.
  This reveals that the requested name is taken. See [Known limitations](docs/known-limitations.md).

## Checked for 1.1.2

The release build comes from a release qualification run on a GitHub-hosted Windows runner (commit 2dc3d3c, every step
passed), made in private before the fix was public: `BIO-CE-Setup-v1.1.2.exe`, 31,199,424 bytes, SHA-256
`252b94af0bc781ac0baefe5d6e47259c3d71979852227a8fa374b30508cf885b`.

| What | How | Result |
|---|---|---|
| Unit, integration and data-safety tests | the release qualification runner | 1,101 passed, 13 skipped, 3,329 subtests passed; 0 failed |
| Clean install of the release build, unattended | the release qualification runner | 10 checks, 0 failed (2 not run: no Claude or Codex app on the runner) |
| Upgrade from the published v1.1.1, v1.1.0 and v1.0.0 installers, roll back to each, uninstall, reinstall | the release qualification runner, synthetic data | 39 checks for each, 0 failed (4 not run for each, same reason) |
| The installer's contents: hashes, no private data, licenses, no test code | the release qualification runner | 16 of 16 passed; SQLite 3.54.1 in both programs |
| Each defect above, for connections with and without access (the 13 MCP tools and both hooks) | an independent review of the final source, sandboxed, synthetic data, SQLite 3.54.1 and 3.49.1 | 452 of 452 checks passed, registered before the runs (226 on each SQLite version) |
| A space the connection may not read against the same data without that space: every tool, every way of naming it, paused connections, folder links | the same review | no answer differed |
| Data and connections made by 1.1.1, then 1.1.2, then 1.1.1 again | each version's code in sandboxed user folders, without installing | every memory found, file formats unchanged |

Not checked:

- The installed release build together with Claude Code, Codex or the Claude desktop app (the runner has none of them;
  connecting was checked from source with the Codex CLI only).
- The desktop app's screens and its export on the release build, by a person.
- A clean Windows PC without Python and Git, and Windows 10.
- Data made by 1.1.0 and 1.0.0 from source (their installers' upgrade and rollback were run, above).
- A connection paused, or its access changed, at the very moment one of its requests is being handled.
