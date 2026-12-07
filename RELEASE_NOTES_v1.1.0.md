<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# BIO CE v1.1.0 — Release Notes

v1.1 gives AI tools without session hooks what the hooks give, tells every AI tool how old a memory is, and makes the
answers smaller. Your data files keep their format: BIO CE 1.0.0 still opens, reads, searches and writes what v1.1
wrote. These notes cover everything since v1.0.0. The installer is the one the release-qualification workflow built
and tested; its run and SHA-256 are in the GitHub release.

## After upgrading: press "Update guidance" once for each AI app

BIO CE adds two tools, `bio_memory_start` and `bio_memory_list`. An AI app you connected with 1.0.0 still asks before
each call of a new tool until you update it: on the **Connections** page, the card says "The tool approvals are out of
date" and "The guidance is out of date". Press **Update guidance** on that card once. It installs the new guidance
(skill version 7) and adds the new tools to the tools the AI app may call without asking; BIO CE backs up the AI app's
settings first. Nothing changes until you press it.

## Going back to 1.0.0

Run the 1.0.0 installer over v1.1. Your memories, spaces, connections and settings stay, and 1.0.0 opens, reads,
searches and changes what v1.1 wrote. 1.0.0 does not know the v1.1 guidance (skill version 7), so it takes the
guidance file of each connected AI app for one you edited yourself: on the connection card it asks before it replaces
that file, once. Answer as you like; nothing else is lost either way.

## New

- **`bio_memory_start`**: what an AI app without session hooks (for example the Claude app) needs at the start of a
  conversation — today's date, the memories of the spaces recalled in every conversation (General and your other
  "always" spaces, never Personal), the spaces, the one question waiting for you, and a short guide. The session-start
  hook of Claude Code and Codex already gives the same and says so, so those don't call it.
- **`bio_memory_list`**: a space's memories without a search word, the most recently changed first, by day ("the
  last 7 days", "since 2026-11-01"). A move between spaces does not make a memory "recent".
- **Dates**: every result says when the memory was first saved, when its text last changed, and how many days ago;
  each answer says today's date. The hooks start with today's date and end each memory line with "(N days ago)".
- A search that finds nothing says what to try next: other words, another spelling, or the list.
- Search and list results name the memory's category (preference, decision, ...) when BIO CE can trust it: from
  the memory's first save, or from a change saved with v1.1. Earlier changes could overwrite it, so those show none.

## Fixed

- **The same new memory saved by two AI apps at the same moment is stored once** (D-164). The check for the same
  text and the save were two steps, so two apps saving at once could both store it; the other app now gets
  "already exists". 1.0.0 has this too. The search for similar memories still runs before the save, so a save
  holds the database only for a few milliseconds, also with 100,000 memories.
- **`bio_memory_update` and `bio_memory_retract` say where the revision id comes from**: `bio_memory_read`. Search
  results have no revision id since v1.1, but the update tool still said "from the latest read or search".
- **A hook never shows a memory cut off in the middle.** When the session-start or message context is full, the
  memories that do not fit whole are left out and one line says how many, and that `bio_memory_list` shows them.

## Changed

- **Smaller answers**: search results keep the memory's id, rank, title, preview, space, author and dates; the
  revision id, source, score and timestamps are in `bio_memory_read` and `bio_memory_history`. The text is compact
  JSON. A 10-result search is less than half its 1.0.0 size, and the tool definitions are smaller than 1.0.0's
  although there are two more tools.
- **An argument a tool does not have is refused** and named (a typo such as `spcae` used to be dropped silently, and
  the call ran in General). `project` and `namespace` are still accepted.
- A memory read without its space is found in the other spaces you allowed; a change sent to the wrong space is not
  made, and the answer names the right space.
- Memories written before authors were recorded show the AI app that wrote them, marked as estimated.
- The memory screens retry once when another program changed the data while they read it, then ask you to try again.

## Known limitations

The v1.1 items are under "v1.1" in [Known limitations](docs/known-limitations.md). In short:

- Only the **same** text is checked inside the save. Two AI apps saving two *similar* (not the same) memories at the
  same moment can both store theirs; the duplicate check by similarity runs before the save, as in 1.0.0.
- When BIO CE is ended by force (Task Manager, a crash, turning the PC off), it can leave small files behind: about
  6 MB of WebView2 browser data in `%TEMP%` (D-166) and empty-of-memories `.tmp` files in
  `%LOCALAPPDATA%\BIO-CE\data\runtime\db-sessions` (D-165). Closing the window normally leaves neither.
- Windows' Storage Sense and Disk Cleanup can delete files in `%TEMP%`. Don't keep a backup or an export there.
- Another AI tool that also reads Claude Code's settings (Grok Build, for example) uses Claude Code's connection as
  it is, so the memories that tool saves name Claude Code as their author.

## Verified

Checked for 1.1.0 (the release build's own run numbers and SHA-256 are in the GitHub release):

| What | How | Result |
|---|---|---|
| Unit, integration and data-safety tests | the owner's PC, sandboxed, SQLite 3.54.1 and 3.49.1 | PASS (numbers in the candidate report) |
| Time one save holds the database | synthetic data, 24,000 and 100,000 memories | about 8 ms (1.0.0: 0.5 s and 3 s) |
| The same new memory saved at once by three AI apps | three MCP servers over stdio, 100 rounds | stored once every round |
| Data and connections made by 1.0.0, then v1.1, "Update guidance", back to 1.0.0 | 1.0.0's and v1.1's code in sandboxed user folders, without installing | PASS |
| Reopening after the PC was turned off during heavy writing | a copy of an endurance run's data cut by a shutdown | every acknowledged write kept, backup and restore equal |
| A connection without session hooks, with a real model | Claude on the installed 1.1.0rc1 | PASS: one `bio_memory_start` gave today's date, the 3 "always" memories and the 7 spaces; `bio_memory_list` gave 71 memories, newest first; a search with no result says what to try; search results have no `revision_id`, `project`, `namespace` or `client_matches` |
| Upgrade from the v1.0.0 installer, roll back to v1.0.0, uninstall, reinstall | release qualification on a GitHub-hosted runner, the release build | see the GitHub release |

## Not verified

- A clean Windows PC without Python and Git.
- AI apps without session hooks other than Claude calling `bio_memory_start` by themselves.
- A 4-hour endurance run on the release build itself: it was run on 1.1.0.dev4, which has the same product code, and
  was cut off by a PC shutdown after 22 of 24 cycles (221 minutes) with no failure, no "database is locked" and 103%
  of 1.0.0's operations per minute; the data it left reopened with every acknowledged write kept.
- Use of 1.1 over weeks.
- 125% and 150% display scaling.
