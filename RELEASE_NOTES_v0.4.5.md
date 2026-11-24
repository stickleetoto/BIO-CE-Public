<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# BIO CE v0.4.5 — Release Notes (draft, not released)

**Status: draft.** v0.4.5 is in development. Development builds (0.4.5-devN) are for the owner's own tests and are
not published. This file is filled in before a candidate is built.

## A changed promise first

v0.3 said BIO CE never reads your AI tools' conversations. From v0.4.5 it **can**, for Codex and Claude Code,
**only if you turn it on** for that tool (Connections → Capture; off by default, also after an upgrade). With it off,
nothing changes. What it reads, keeps, and never does: [Conversation capture](docs/conversation-capture.md).

## Changed: connecting sets up everything

- **One step.** Connecting Codex, Claude Code, or the Claude app adds BIO CE to its settings, turns Auto memory on
  with saving Curated (what you state or confirm is saved at once; guesses and every deletion wait for you), and
  sets up automatic recall and the memory instructions where the tool supports them. The first start offers
  **Connect all** for the tools found. If any step fails, everything is put back and the card says which step and
  why.
- **Disconnect takes everything out**; a settings file nothing else changed is put back exactly as it was.
  Uninstalling disconnects every tool first.
- A tool connected before keeps its settings until you press **Switch to automatic** on the Connections page.
- The Connections page shows one status line and one button per tool; every setting is under **Advanced**.
- The memory screen has two tabs: **Memories** and **To check** (requests from AI tools, candidates found in
  conversations, cleanup suggestions, and the inbox, folded). Deleted memories are under the Memories tab's filters.

## Added

- **Capture** (Connections, per tool, off by default): finds sentences worth remembering in what you typed, and in
  the AI's proposal you picked or agreed to briefly; they wait as candidates for you to decide. Pause, Read now,
  Turn off and clear. A candidate shows once its conversation has been quiet 15 minutes (10 a day at most).
  Candidates on the same topic share one card that shows them all; you choose which to save, and none is dropped
  for being said later. A message you type again in another session (the same text, punctuation and spacing
  aside) becomes a candidate too. Candidates not decided in 14 days are emptied and expire; each card says how
  many days are left.
- **Pasted conversation** (Import): candidates from a web AI conversation you paste; the pasted text is not kept.
- **Measurements** (Settings): decisions, approval rate, waiting candidates, copies and pastes, by week (numbers
  only, kept on this PC).
- **Copy my context** (memory screen and dashboard): a short list of your approved memories to paste into a web AI
  chat. Choose spaces and a length (short, normal, everything); the preview shows exactly what is copied, and the
  dialog says how many memories were left out (length, validity, or a password, token, or key in them).
- **Found in conversations** (Suggestions tab): a card for each sentence found in a conversation that may be worth
  keeping, with the memories most like it. Buttons: **Already there · Update this memory · Save as new**. The most
  similar memory is shown open when it is close; the others are folded. Each choice waits 8 seconds with Undo.
- A memory saved from a card records who judged it (you, or BIO CE's quick check).
- **Who wrote it.** Each new revision records its author: the AI tool it was connected as (Codex, Claude Code, the
  Claude app), you in the app, an import, conversation capture, or an undo (which names the version it put back).
  The memory drawer says "Saved by Codex · changed by you in the app", and History names each version's author.
  A text you rewrote is yours, and the tool that wrote it first stays on record; a suggestion BIO CE put together
  from several items says "BIO CE (cleanup)", with the items it used kept as its origin. Every Undo in the app is recorded as an undo. Memories from earlier
  versions say the author is unknown; BIO CE doesn't guess. AI tools see the author in `bio_memory_read` and
  `bio_memory_history` (search results name the author only), and may pass their model's name (kept as a note).
- **Bring back, back to a version, mark wrong.** A deleted memory has "Bring back" (it returns with the text it had,
  as a new version). Each earlier version in History has "Back to this version". "Mark wrong" keeps the text as it is,
  stops every AI tool from recalling the memory, and the next conversation's AI asks you what is right (one such
  question per conversation); the mark stays until the AI records your answer (right after all, fixed, or retract)
  or you take it off. New tools for AI tools: `bio_memory_pending`, `bio_memory_resolve_flag`.
- **License files.** BIO CE is licensed under the Apache License 2.0 (unchanged). The installed app now also
  carries `NOTICE`, and **Settings → About BIO CE** opens it beside the license. The third-party notices start with
  a table of every bundled component, its version and license (also `THIRD_PARTY_NOTICES.md` in the source).
  The license does not grant permission to use the "BIO CE" name or logo.
- **Undo what one AI tool wrote.** Connections → the tool's details → "Undo what this tool wrote…": choose a period
  (last hour, today, last 7 days, last 30 days) and see a preview first: each memory that tool changed then goes back
  to the version right before its first change in the period, and one it made is retracted (it can be brought
  back). A memory someone else changed afterwards is left as it is and listed, as are inbox items. Nothing changes
  until you confirm; every change is a new version, and the whole batch can be undone again ("Undo this batch").
  Revisions from before authors were recorded are never picked.
- **The write-ahead log's size is recorded** after each checkpoint BIO CE makes (bytes before and after, frames
  folded in, whether a reader held it back; numbers only) in `runtime/diagnostics/wal.jsonl` in the data folder.
- **Database errors are recorded** (error code, the database files' sizes and times; no memory text) in
  `runtime/diagnostics` in the data folder, to tell later what went wrong.

## Changed

- **setuptools is no longer in the installed programs.** Nothing BIO CE runs uses it, and it carried files under
  LGPL-3.0 and MPL-2.0; the release check now fails if it comes back. It stays the package's build backend.
- **On a full drive BIO CE doesn't open its files for writing** (it couldn't record the connection first): the app
  says the disk is full, an AI tool's save gets an error, recall goes on. Reading works throughout; once there is
  room, saving works again.
- The memory screen opens faster with many memories (a list index; the database keeps its version).
- Search finds more Korean words in their other forms (stems), and Korean text written in decomposed form.
- Imported text: line breaks and tabs are kept; other control characters become blanks, and the preview says how many.

## Fixed

- **Another file's write-ahead log could replace your memories (also in v0.4.4).** SQLite applies the
  `memories.sqlite3-wal` beside the database whatever file wrote it, so one left by a hand copy or a sync tool was
  laid over the memories as soon as the app, an MCP server or a session hook opened the file; the app's next close
  made it permanent. BIO CE now opens its data files only over a -wal it wrote for that very file. Otherwise it opens
  nothing and changes nothing: the app explains which files to move aside, an AI tool gets an error, a hook gives no
  recall. Its own -wal after a crash opens as before. A normal close and every backup fold the -wal into the file
  first, so none is left behind, and a backup gets its own mark so that one copied over the live file is told apart.
- Session hooks no longer take the connection file's write lock to read it: with many AI tool sessions at once, a
  hook could wait 5 seconds and then add nothing. A recall a hook still gives up on is counted on the Connections card.
- **A restore keeps "Mark wrong".** A memory marked wrong when the backup was made is marked again after restoring
  it, also into a new data folder, so no AI tool recalls it and its one question waits again. A mark you took off
  after the backup stays off.
- An item an AI tool saved to the inbox and you then kept as a memory was recorded as typed by you; it now keeps
  the AI tool as its author, and you as who moved it.
- A memory moved to another space no longer leaves its kept inbox item behind when it is deleted or forgotten (V4).
- **Forget completely** of a deleted memory now says how many kept inbox items go with it (V5).
- Experimental Stop hook only: hooks running side by side no longer lose or fail a count, and a failure can never
  keep Claude from stopping.

## Verified

To be filled in for the candidate. So far, on development builds:

| What | How | Result |
|---|---|---|
| Unit and integration tests, data-safety bundle | the owner's PC, sandboxed | PASS (numbers in the candidate report) |
| Installer build, upgrade from v0.4.4-rc4, uninstall, reinstall | GitHub-hosted Windows runner (release qualification) | PASS for 0.4.5-dev1 and dev2 (dev3: see the candidate report) |
| Capture reads nothing before consent, keeps no conversation text, approves once (also side by side and after a crash), backups hold no candidate, file position or repeat signature | tests on the owner's PC, synthetic conversation files | PASS |
| Capture's rules on a made-up sentence set (80 to catch, 162 to leave) | test on the owner's PC | precision 0.987, recall 0.95: **the set was written by the implementer**, so real precision is known only from the owner's evaluation |
| The Stop hook's wrapper with the published v0.4.4-rc4 behind it | test on the owner's PC | exits 0, blocks nothing |
| Claude Code starts the Stop handler through `cmd.exe` (exec form) | Claude Code 2.1.329, sandboxed settings, SessionStart | PASS |

## Not verified

- A clean Windows PC without Python and Git.
- A real Claude Code session in which the Stop hook asks Claude to save (it needs a signed-in Claude Code; only the
  hook's own behavior and its start through Claude Code were checked).
- The Stop hook's time in the installed `BIO-CE-MCP.exe` (measured with the development Python: under 300 ms).
- The owner's GUI check of the new screens.
- Capture on real conversation files (only synthetic files shaped like the counted records were used; the formats
  are the tools' internal ones and can change without notice).
