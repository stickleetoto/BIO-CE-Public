<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# BIO CE v1.0.0 — Release Notes (release candidate 1.0.0-rc3, not released)

**Status: release candidate 1.0.0-rc3, not released.** v1.0.0 is what was being prepared as v0.5.0: there is no final
v0.5.0 (owner 2026-12-04). The last published version is the pre-release v0.5.0-rc3; these notes cover everything
since v0.4.4-rc4 (v0.4.5 was never released), and "Since v0.5.0-rc3" lists what changed after that pre-release. The candidate installer is the one the release-qualification workflow builds and tests;
its run and SHA-256 go in the "Verified" table.

## Since v0.5.0-rc3

- **A refused undo of a move says why**: the memory was moved again or deleted since, the move was undone already,
  or BIO CE can't find it (it said only "That didn't work").
- **Disconnect lists the files another program changed meanwhile**: in those, BIO CE took out only its own items and
  kept the rest.
- **Korean texts use the particle that fits the name** ("Codex가" instead of "Codex이(가)"), and the CLI-missing
  message names the tool ("Codex CLI").
- **A button pressed right after the screens blocked a page from opening no longer fails** with an error notice: the
  blocked page made the window load its app functions again, and a call made in that moment got no answer.
- **An AI app's BIO CE connection never makes the data folder again** (1.0.0-rc2). If `%LOCALAPPDATA%\BIO-CE` was
  removed while an AI app kept BIO CE running (for example by uninstalling with the data), the next memory call made an
  empty data folder again. An AI app packaged for the Microsoft Store (the Claude app, the Codex app) keeps such a
  folder in its own private storage, so its memories would have split from everyone else's. Now the connection
  writes nothing and tells the AI tool what to ask you: open the BIO CE app and accept its first-run notice, connect
  that AI app again, and restart it. Setup makes the empty folder; the app makes your data when you accept the notice
  (closing it still creates nothing).
- **An AI app whose connection was lost with the data folder can be connected again.** Its old BIO CE entry was shown
  as "Another bio-ce entry exists" with no button, and only editing the AI app's settings by hand fixed it. Now the
  Connections page shows it as disconnected, and **Connect again** replaces the entry after a backup.
- **Until it is connected again, the session hooks tell the AI tool why** (1.0.0-rc3): one line, code
  `connection_unknown`, with the next step. A connection you paused or disconnected, and "Pause all AI access", still
  say nothing.
- **A failed Connect again keeps backups of the AI tool's settings as they were** (1.0.0-rc3), in
  `connections\backups`; the tool ends up "Not connected" with no BIO CE entry, and Connect works again.
- No new features, and the data files are the same as in v0.5.0-rc3: going back to it keeps working.

## Before you install

- **This is a pre-release for testing, not a finished product.** Keep a backup (Settings → Backup) and expect
  changes.
- **The installer and the programs are not code-signed.** Windows SmartScreen may warn. Check the SHA-256 against
  `SHA256SUMS.txt`; BIO CE never asks you to turn any Windows protection off.
- **Your memories are not encrypted.** They are plain SQLite files in your Windows user folder
  (`%LOCALAPPDATA%\BIO-CE`). Any program running as your Windows user can read them.
- **What an AI tool reads from BIO CE becomes part of that conversation** and may be sent to the tool's model
  provider (for example Anthropic or OpenAI). Keep what you would not send there out of BIO CE, or in the Personal
  space with its access off for that tool.
- **AI tools write your memories.** BIO CE saves only what a tool says you stated or confirmed; it can't check that
  claim. Every save shows its author, and you can go back to an earlier version, undo what one tool wrote, or mark a
  memory wrong.
- **The upgrade asks you once about what v0.4 left** (waiting reviews, inbox items, suggestions, conversation-capture
  candidates). It writes all of it to a file first; see [Upgrading from v0.4](#upgrading-from-v04).
- **The screens need the Microsoft Edge WebView2 Runtime**, which is part of Windows 11. Without it BIO CE says so and
  closes.
- **Installing on a new PC:** follow the [new-PC install check](docs/new-pc-install-check.ko.md) (Korean, nine
  steps). Connecting the Claude app from the Microsoft Store on a newly set-up PC is **not verified** (D-163, see
  [known limitations](docs/known-limitations.md)); if its memories don't show in BIO CE, please open an issue.

## The model changed: memories only

- **There is one kind of saved thing: a memory.** The review queue, the inbox, cleanup suggestions, conversation
  capture, saving modes, and low-confidence saves are gone.
- **An AI tool's write is saved at once or refused.** A memory the tool says you stated or confirmed is saved (as a
  new version); anything else — a guess, text from a file, a page or a tool's output — is refused with the code
  `needs_user_confirmation` and the next step ("ask the user, then save with `user_confirmed`"). Nothing waits.
- **Same text is not saved twice.** "The same text" is narrow: Unicode NFKC, runs of spaces and a closing full stop
  aside. Case, symbols and digits count ("version 1.0" and "version 10" are different). A save close to an existing
  memory is kept and comes back with a `similar` list, so the tool can tidy up with you.
- **A retraction happens at once and can be brought back** (Memories → Deleted). A connection that retracts 3
  memories within 10 minutes, or changes 5 memories another author wrote, is stopped from doing it again until you
  release it on the Connections page.
- **You don't type memories.** The app has no Add or Edit: you read, mark wrong, go back to a version, undo what one
  tool wrote, move memories between spaces, and forget completely.

## Spaces

- **Spaces sort your memories:** *always* (recalled in every conversation, like General), *project* (recalled when it
  fits, or when the working folder is linked to it), and *Personal* (only when you raise a personal matter; off until
  you turn it on).
- **AI tools must name the space** of what they save. A name BIO CE doesn't know is refused with up to three close
  spaces; `General` is the tool's own choice when nothing fits.
- **AI tools may create project spaces and move memories**, with no count limit; neither counts toward the 30 memory
  changes an hour. A space's name and description are checked like memory text (no secrets, no instructions aimed at
  an AI), since every AI tool reads the space list.
- **Undo what one tool wrote** also moves back what that tool moved in the period and archives its new spaces that
  are left empty (that part is not undoable as a batch).
- **The hourly write limit shows on the Connections card** like a brake, and you can lift it there at once.
  A move keeps the text and its history, is recorded, and can be undone. An AI tool never moves a memory out of
  Personal, and only you make a space *always* or change Personal.
- Each space has a description and aliases; the AI tools get the list (up to 20) when a conversation starts and from
  `bio_space_list`.
- New MCP tools: `bio_space_list`, `bio_space_create`, `bio_memory_move`.

## New screens

- **Three screens: Memories, Connections, Settings**, drawn in a WebView2 window (pywebview) instead of Tk.
- **Memories:** the spaces on the left (all spaces, then always, projects, Personal; new space, rename and archive in
  the list), one line per memory (title, a short summary, space · date · who wrote it), one search box, sort and
  filter folded. Selecting a memory opens a drawer: versions and going back, moves, who wrote it first and now, Mark
  wrong, move to another space, undo what one tool wrote, Forget completely.
- **Forget completely asks Windows to confirm** (No is the default), in a dialog the page can't answer for you.
- **Connections:** every tool's card has the same shape: state, refusals in the last 7 days, the brakes, and update
  notices (memory instructions, tool approvals). The "limited"/"unverified" support labels are gone; the differences
  that are facts (session hooks, how instructions are installed) are under diagnostics.
- **Settings:** space details (description, aliases, linked folders), Personal, language, backups, export, import,
  copy my context, what v0.4 left (with undo), diagnostics, licenses.
- The screens show memory text as text only, load nothing from outside the app, and can call only a fixed list of
  app functions (tested).
- A new mark: white lines that trace a side-view brain in the square tile.

## Upgrading from v0.4

- **Nothing is changed until you choose once.** The first start after the upgrade lists what v0.4 left and asks:
  **To memories** (waiting saves and inbox items become memories, written by "author unknown" when v0.4 didn't record
  one) or **Clear all**. Either way BIO CE first writes everything to a file in a folder you choose (Documents by
  default) and makes a backup. **Later** asks again at the next start.
- **Undo the migration** (Settings) puts back what "To memories" changed, except memories changed since.
- Candidates from conversation capture lose their text 14 days after they were found, as before.
- **Going back to v0.4.4-rc4 keeps working**: no table or column was removed (`control.sqlite3` only gained columns
  and tables; `memories.sqlite3` is unchanged). v0.4.4 shows old items as the migration left them.
- Existing connections keep their settings. Their memory instructions and tool approvals are updated only when you
  press **Update** on the Connections card (a backup comes first).

## Also new since v0.4.4 (from the unreleased v0.4.5)

- **Connecting sets up everything** in one step (MCP entry, recall hooks, memory instructions); disconnecting takes
  it all out. The first start offers **Connect all** for the tools it finds.
- **Who wrote it:** each version records its author (the AI tool's connection, you, an import, an undo).
- **Back to this version, Bring back, Mark wrong** (a memory marked wrong is not recalled; the next conversation's AI
  asks you once what is right). New MCP tools: `bio_memory_pending`, `bio_memory_resolve_flag`.
- **Undo what one AI tool wrote** in a period, with a preview, as new versions, itself undoable.
- **Import:** entries become memories at once (author: import); one that conflicts with a memory is skipped into a
  file; an import can be undone.
- **Copy my context** for a web AI chat (choose spaces and length; Personal is never chosen at first).
- License files: `NOTICE` beside `LICENSE`, and a table of every bundled component in `THIRD_PARTY_NOTICES`.

## Data safety

- **SQLite 3.54.1** (the official sqlite.org DLL, hash-checked when building) in both programs, instead of the 3.49.1
  in CPython; it carries SQLite's fix for the WAL-reset problem.
- **Another file's write-ahead log is never applied to your memories.** BIO CE opens a data file only over a `-wal`
  it wrote for that file; otherwise it opens nothing and says which files to move aside.
- **On a full drive BIO CE doesn't save** and says so; reading goes on, and saving works again once there is room.
- An ended process is no longer taken for a running writer when BIO CE checks a data file.
- setuptools is no longer in the installed programs.

## Removed

- Conversation capture and pasted-conversation import, the review queue, the inbox, cleanup suggestions, saving
  modes, measurements of candidates, the dashboard, adding and editing memories in the app.
- MCP: `include_inbox`, `stage`, and the statuses `queued_for_review`, `discard_proposed`, `retract_requested`,
  `duplicate` (now `already_exists`).

## Verified

To be filled in for the candidate. So far, on development builds:

| What | How | Result |
|---|---|---|
| Unit, integration and data-safety tests | the owner's PC, sandboxed, SQLite 3.54.1 and 3.49.1 | PASS (numbers in the candidate report) |
| Migration and main screens on a copy of real v0.4 data | a fresh test copy of the owner's data copy, 0.5.0-dev4 code | PASS (44 memories kept, every one opens; move and undo; the real window) |
| Installed programs start and show the screens | 0.5.0-dev4 build, sandboxed user folders | PASS |
| Installer upgrade, rollback to v0.4.4-rc4 and forward, migration then rollback, uninstall, reinstall | release qualification on a GitHub-hosted runner | NOT RUN yet for v0.5 (a dry run without installers passed its data and migration steps) |

## Not verified

- A clean Windows PC without Python and Git.
- Use of the new screens over weeks: the owner used development builds 0.5.0-dev4 to dev7 from 2026-11-30 on.
- 125% and 150% display scaling with the WebView2 screens.
- Real AI models working with the v0.5 rules (spaces, refusals, moves) beyond the tests' synthetic calls.
