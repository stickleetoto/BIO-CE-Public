<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# Known Limitations

- BIO CE targets Windows 11 x64. The public 1.3.0 installer was checked on Windows Server 2025. Windows 10 is outside the support target. Setup does not block it.
- The release build and test runtime is the official python.org CPython 3.12.10 x64 build (the last 3.12 release with Windows binaries). Package metadata requires Python >=3.12; Python 3.11 compatibility is not claimed.
- CPU-first; no neural retrieval, embedding, model manager, or model API call. BIO CE never extracts memories from conversations itself; Auto memory writes come only from tool calls of a host in Auto memory (new connections start in it since v0.4.5; the user can switch a host to Read only or Paused).
- Search uses SQLite FTS5 lexical ranking. Recall/MRR data measures exact synthetic targets, not semantic evaluation.
- MCP uses local stdio only. There is no HTTP transport or remote listener. Per-connection tokens identify host connections; there are no user accounts or multi-user access control.
- A search without a space ranks readable project spaces together with General when permitted. Personal requires an explicit choice. A search in one space returns results from that space only. See [search scope](../RELEASE_NOTES_v1.2.0.md#search).
- Reads revalidate freshness immediately before return; a write committed after that check is ordered after the read. Strict immediate revocation is unsupported.
- Retraction blocks application reads but keeps earlier rows in SQLite; secure erasure is unsupported.
- recorded_at may be caller-supplied and is not a trusted audit timestamp.
- Conflicts are surfaced as lexical results; the store does not choose authoritative sources or resolve truth.
- Memories are stored locally without application-level encryption. BIO CE can make and validate local backups. It does not manage encryption keys or provide cloud backup. Protect the data folder, exports and backups.
- Windows may display a SmartScreen warning for the unsigned 1.3.0 installer. Installation on a clean Windows 10 or 11 PC without development tools remains unverified. Keep Windows protections enabled.
- Display scaling of 125% and 150% is covered only by simulated-scale UI tests, not by changing the Windows display setting. BIO CE is system-DPI aware, not per-monitor aware.
- Launching BIO CE from a process inside an MSIX app container (for example a terminal started by a packaged app) lets Windows redirect new `%LOCALAPPDATA%` folders into that package's private storage. BIO CE then stores its data in, and registers host connections with, the redirected path. Start BIO CE from the Start menu.
- Disconnect AI tools before uninstalling. If you pasted settings into another MCP client yourself, remove those entries in the client. Uninstalling blocks its BIO CE token but cannot edit those settings.
- Actual Codex CLI and Claude Code model-issued tool calls are not verified by the SDK suite.
- The Python dependency pins do not include artifact hashes or a package-index URL. See [License](../README.md#license) for license information.
- The installer is not byte-for-byte reproducible across machines; `build-manifest.json` records per-file hashes so two builds can be compared.
- Source provenance: the full local BIO Core source, history, and its private remote were compared with BIO CE on 2026-10-25 and no BIO Core code was found. The owner decisions and residual risks (for example, AI-assisted code was not checked against public code databases) are listed in the [provenance audit](audit/source-provenance.md).
- The [1.3.0 installer checks](../RELEASE_NOTES_v1.3.0.md#verification) apply to the release build and the Windows Server 2025 runner.

## v1.3 (1.3.0)

**Withdrawn.** The current release is 1.2.0. Read [what to check first](../README.md#installed-1-3-0) before going back.

**[1.3.0](../RELEASE_NOTES_v1.3.0.md)** · [한국어](../RELEASE_NOTES_v1.3.0.ko.md)

[Hosted qualification](https://github.com/stickleetoto/BIO-CE-Public/actions/runs/51920246448) passed 233 automated installation steps, including upgrades and rollback before project migration.
The runner lacked the two CLIs, so 22 registration steps did not run. In an offline Windows 11 Home x64 VM, five synthetic memories and both CLI connection settings survived an upgrade from 1.2.0 and an app restart. The 23 manual checks are only partly complete. The installed approval window remains unverified.

Uninstalling with data retained and reinstalling preserved all five memories. Both Claude Code and Codex CLI registered again and passed the app’s local MCP checks. The test machine used a hard link for `codex.exe` because the WinGet alias did not work. This check did not exercise live model conversations or the full CLI registration matrix.
Keep project handoff and memory replacements off for real data until final verification.

### Project approval and missing evidence

- **Archived spaces.** In project review, only the owner can explicitly withdraw an existing current approval.
  The space stays archived. You cannot browse or restore its project history or delete the entire history there.
- **Missing evidence.** A deletion marker and fewer evidence entries than the revision records can indicate
  permanent deletion. Simultaneous corruption can produce the same combination. BIO CE cannot distinguish
  the two causes. It does not accept the affected state as valid, open or restore the affected revisions,
  or send that state to an AI.
- **Withdrawal only.** Both the marker and missing entries must be present. The remaining records and
  tasks must pass their checks. If just one signal is present or a check fails, withdrawal is blocked.
  The only exception for an affected current approval is the owner's explicit withdrawal without viewing
  the contents. It recovers no text, grants no extra permissions and does not approve a replacement.
- Disable desktop automation before reviewing a proposal. The approval window cannot distinguish every
  simulated click from a real one.

### Updates and recovery

- An update leaves project features off by default. Activation changes both databases and cannot be undone
  in the app. Do not open a migrated data folder with version 1.2 or any older release. A pre-activation
  backup cannot be restored over an enabled store. Restoring an enabled backup cannot add projects to an empty store.
- Close every older BIO CE app, server and AI tool. An older server running from another folder can still
  write and can return replaced memories as current. Recovery checks both databases and their backup pair.
  It may need additional memory. It can recognize older server writes when history, permissions and audit
  records agree. Unexplained changes, missing records and direct edits in an older desktop can block access.
- Finish an interrupted **Forget completely** operation started in 1.3 in that version, even with projects off.
  Version 1.2 can record a completed deletion while leaving original inbox text from 0.4 in place.
- If an older app interrupted deletion on an enabled folder, access may remain blocked. Close all tools and
  keep a separate copy of the entire original folder. A verified installation may offer to keep one remaining
  memory and mark its current revision wrong. Confirming cancels its pending deletion and cannot recover
  erased material. Choose **No** if unsure. See [project recovery](project-backup-and-recovery.md).

### Reading memories

- A concurrent change can interrupt a read or leave a session hook without context. Retry the read once
  activity settles. Check history before repeating a write that may have succeeded.
- A wrong mark survives edits and moves. Ordinary recall excludes the memory. A tool with read permission
  can still read it by ID. A backup may still contain its text.

## v1.2 (1.2.0)

- **A restore reported as failed may already have replaced the memories.** This happens when something fails after the
  memory file was replaced, for example when storage runs out while the control file is saved, or when BIO CE stops at that
  moment. Spaces and wrong marks from the backup do not come back then, so an AI tool can find and change a memory that was
  marked. The memories from just before are in the `auto-before-restore-…` backup from the time of the first failure. Copy it
  and its `.control.sqlite3` to another folder before you try again, then restore the copy. Every try makes a new automatic
  backup, even one that is refused, and older ones are removed: choosing the newest one each time can lose the original
  memories. See [the steps](../README.md#restore-failed).
- **Do not name your own backup `.bio-ce-backup-…` in `data\backups`.** BIO CE takes such a file there for one of its
  temporary copies and removes it, with its `.control.sqlite3`, when it makes an automatic backup 15 minutes or more later. A
  restore makes an automatic backup first, so choosing that backup once it is that old deletes it and the restore fails. The names BIO CE
  suggests are not affected. Keep your backups in another folder.
- **Search ranking uses statistics from the shared index.** BIO CE restricts matches to spaces the
  connection can read. SQLite's [FTS5 BM25](https://www.sqlite.org/fts5.html#the_bm25_function)
  uses word frequencies and average document length across the index, including spaces outside
  that connection's access. Changes in another space can therefore affect the order of readable
  matches, even when those matches have not changed. The MCP search response omits ranking scores.
  The review did not establish how often this changes the order in practice or demonstrate that
  a caller could infer the contents of a restricted space from the order.

- **Copying connection settings can leave the token in the Windows clipboard.** Clipboard history
  or sync may retain a copy. Keep copied settings out of chats and issue reports. If you suspect exposure,
  choose **Reissue token** and update the other tool's settings.

- **Space names and aliases must be unique.** When an Auto memory connection tries to create a space
  with a name or alias used by an active project it cannot read, `bio_space_create` returns
  `name_unavailable`. The caller can infer that the requested name is in use. The refusal omits the
  other project's name, ID, kind and description. BIO CE records the rejected attempt in the activity log.

- **A file rewritten in place by another program while its record shows an interrupted fold** is not noticed when
  its modified time is later (as in 1.1.1).
- **Some records that go with a refusal or a question wait for a locked control file.** When another BIO CE process
  holds the control file, records such as "a question was asked" still wait up to the busy timeout (about 5 seconds)
  before the answer goes out. Noting which program uses a connection no longer waits.
- **"Other AI tool" connections**: BIO CE never writes the other tool's settings, so it cannot remove its entry
  there; uninstalling blocks those tokens and names the tools. Only Grok Build 1.0.104 was tried with a real tool.
- **Searching without a space can take longer** as the number of readable spaces and memories grows.
  Choose a space when you only need results from that project.

## v1.1.2 (security release)

The [space name and alias limitation](#v12-120) also applies to 1.1.2.

## v1.1 (1.1.0)

- **Only the same text is checked inside the save (D-164).** When two AI apps save the same new memory at the same
  moment, it is stored once and the other app gets `already_exists`. Two *similar* memories (not the same text) saved
  at the same moment can both be stored: the similarity check runs before the save, as in 1.0.0, so that a save holds
  the database only for milliseconds (about 0.1 s right after importing many memories at once).
- **Small leftovers after BIO CE is ended by force** (Task Manager, a crash, turning the PC off while it runs). Closing
  the window normally leaves neither. Both can be deleted while BIO CE is closed:
  - about 6 MB of WebView2 browser data in a `%TEMP%\tmp…` folder per forced end (D-166). It holds the browser's
    caches; a search for text shown on the screen found none of it there. Windows' Storage Sense may delete it.
  - small `.tmp` files in `%LOCALAPPDATA%\BIO-CE\data\runtime\db-sessions` (D-165). They hold no memory text, and BIO
    CE never reads them; it does not delete them yet either.
- **`%TEMP%` is not a place for backups or exports.** Windows' Storage Sense and Disk Cleanup can delete files there,
  and BIO CE does not warn when you choose a folder in it.
- **Going back to 1.0.0** asks once, on each connection card, before 1.0.0 replaces the guidance file v1.1 installed
  (1.0.0 takes it for one you edited). See the release notes.
- **The category of a memory** (preference, decision, ...) shows only when BIO CE can trust it: from the memory's
  first save or a change saved with v1.1.
- `bio_memory_start` is for AI apps without session hooks, such as the Claude app. Claude called it by itself on the
  installed 1.1.0rc1 (2026-12-07); other AI apps without hooks were not tried.
- **Another AI tool that also reads Claude Code's settings** (Grok Build reads `~/.claude.json`) uses Claude Code's
  BIO CE connection as it is: the memories that tool saves name Claude Code as their author, and that tool shares
  Claude Code's mode and limits. BIO CE's session hooks do nothing under it.
- Development builds (1.1.0.devN) and the release candidates of 1.1.0 were not published as releases; the published
  installer is the one built and tested by the release-qualification workflow.

## v1.0 (1.0.0; the v0.5 changes)

- **AI apps from the Microsoft Store keep their own copy of some folders (D-159).** The Claude app and the Codex app
  are packaged (MSIX). Windows gives the programs they start — including BIO CE's MCP server and hooks — a private
  copy of the `HKEY_CURRENT_USER` registry, and moves a *new* top-level folder they make under `%LOCALAPPDATA%` or
  `%APPDATA%` into the app's own storage, where nothing else sees it. Folders that already exist are shared. So:
  - **Setup makes the empty `%LOCALAPPDATA%\BIO-CE` folder, and the BIO CE app makes your data in it when you accept
    the first-run notice** (closing the notice still creates nothing). The MCP server and the hooks never make the
    folder or a database, also not while they run. Without it they write nothing: the MCP server answers every call
    with `data_folder_missing` and the next step, and the hooks give the AI tool the same one-line note and still
    never block it (under another tool that runs Claude Code's hooks, such as Grok or Devin, they still do nothing).
    Open the BIO CE app once after installing, before connecting an AI tool.
  - **If the data folder was removed while AI apps stayed connected**, their connections are gone with it: open the
    BIO CE app and accept the first-run notice; the Connections page shows those apps as disconnected, and
    **Connect again** replaces their old BIO CE entry (after a backup). Then restart each AI app. Until then the
    session hooks tell the AI tool in one line that its connection is unknown (code `connection_unknown`); a
    connection you paused or disconnected, and "Pause all AI access", still say nothing.
  - If connecting or **Connect again** fails, the AI tool ends up "Not connected" with no BIO CE entry: BIO CE takes
    its own entry, hooks, tool approvals and skill out, and keeps the rest of that tool's settings. The files as they
    were before you pressed the button are kept in `%LOCALAPPDATA%\BIO-CE\connections\backups`. BIO CE may write a
    settings file back with different indentation or line endings. Press **Connect** to try again.
  - **An entry left behind by an uninstall, after installing BIO CE in a different folder (D-162).** Uninstalling
    takes BIO CE's entry out of every AI tool first; if it could not (you chose to uninstall anyway) and you then
    install BIO CE into another folder, the AI tool's `bio-ce` entry still starts the removed program, and the
    Connections page shows "Another bio-ce entry exists" without a button. Remove that entry by hand, then press
    **Connect**: Claude Code `claude mcp remove --scope user bio-ce`; Codex `codex mcp remove bio-ce`; the Claude app:
    quit it fully, open `%LOCALAPPDATA%\Claude-Data\…\claude_desktop_config.json` in a text editor, delete the
    `"bio-ce": { … }` block inside `"mcpServers"`, save, and start the Claude app again. (Installing into the same
    folder as before shows it as disconnected, and **Connect again** fixes it.)
  - **Run BIO CE's Setup and the BIO CE app yourself, from File Explorer or the Start menu — not by asking an AI app
    to run them.** A program an AI app starts runs inside that app's package, so Setup or the app could be installed
    into, or keep its data in, that app's private copy. BIO CE does not yet detect that it was started this way.
  - In v0.5.0-rc3 and earlier, a connection still running when the data folder was removed (uninstall with the data, or by
    hand) made the folder again on its next call; under a packaged AI app that copy stayed in the app's storage.
  - Start BIO CE itself from the Start menu, not from a terminal or tool inside a packaged app (see above).
  - Settings of the AI tools: the Claude app reads `%LOCALAPPDATA%\Claude-Data\…\claude_desktop_config.json`, which
    the package keeps shared, and Codex reads `%USERPROFILE%\.codex` (outside AppData). Checked on the developer's
    PC with both apps already set up; a PC where the Claude app was never opened was not checked (BIO CE asks you to
    open the Claude app once before connecting it).
- **Connecting the Claude app (Microsoft Store) on a newly set-up PC is NOT VERIFIED (D-163).** It was not tried on a
  PC or Windows account where the Claude app and BIO CE were installed for the first time. If the Connections card
  says the Claude app is connected but BIO CE's tools do not show in the Claude app after restarting it, or a memory
  the Claude app saved does not show in BIO CE, check where the files are (PowerShell, in a normal window opened from
  the Start menu — not from inside an AI app):
  1. `Get-ChildItem "$env:LOCALAPPDATA\Claude-Data" -Recurse -Filter claude_desktop_config.json | Select FullName` and
     `Test-Path "$env:LOCALAPPDATA\BIO-CE\data\memories.sqlite3"` — both should be found.
  2. `Get-ChildItem "$env:LOCALAPPDATA\Packages\Claude_*\LocalCache\Local" -Directory -ErrorAction SilentlyContinue |
     Select Name` — `BIO-CE` and `Claude-Data` should **not** be listed (if they are, they are the app's private
     copies).

  If you see this, please open an issue on GitHub with what those commands showed (no file contents are needed).
- Development builds (0.5.0.devN) and the release candidates of 1.0.0 were not published; the published installer is
  the one built and tested by the release-qualification workflow.
- The installer and the programs it installs are **not code-signed**, and memories are **not encrypted** (plain SQLite
  files in `%LOCALAPPDATA%\BIO-CE`, readable by any program running as your Windows user).
- **v0.5 removed** conversation capture, sorting suggestions, the review queue, the inbox and the saving modes. The
  v0.4.5 items below about capture, candidates, cards, "Approve all shown", the Stop hook saving into the inbox, and
  Discard no longer apply. Nothing waits for review: a write the policy allows is saved at once, anything else is
  refused and the AI tool is told what to do next; a retraction happens at once and can be brought back.
- **What an older version left** (inbox items, waiting reviews, suggestions, capture candidates) stays in the files
  until the person chooses once in the migration: it exports everything first, then turns it into memories or puts
  it away. Until then inbox items and suggestions do not expire; capture candidates still lose their text after 14
  days. **Undo the migration** (Settings) puts back what "To memories" changed, except memories changed since.
- **Search, read and history give memories only.** An AI tool can't see what is still waiting from an older version.
- **The memory export has no inbox option any more.** Use the migration's export for what an older version left.
- **Going back to v0.4.x** keeps working (the tables and columns stay; no schema change). v0.4.x shows the old
  items as the migration left them; it doesn't undo the migration.
- **The screens need the Microsoft Edge WebView2 Runtime** (part of Windows 11; the version is shown under Settings →
  Diagnostics). Without it BIO CE says so and closes. The screens are a local page in a WebView2 window: no web
  server, nothing loaded from outside the app, memory text shown as text only, and the page can call only a fixed
  list of app functions. WebView2 itself is Microsoft's and is updated by Windows, not by BIO CE.
- **WebView2 keeps a temporary profile while the window is open** in your temporary folder and deletes it when the
  window closes; if BIO CE is ended by force, that folder can stay behind there (it holds no memory data; memories
  reach the page only through the app's functions).
- **You can't type or edit a memory in the app.** Memories come from your AI tools (saved only when the tool says
  you stated or confirmed them) and from imports. In the app you read, mark wrong, go back to a version, undo what one
  tool wrote, move, and forget completely.
- **BIO CE takes the AI tool's word for "you stated or confirmed it".** A tool that reads files and pages could still
  save such text as something you said; such a save shows its author, and you can go back or mark it wrong.
- **An AI tool can make project spaces and move memories with no count limit** (never out of Personal); neither
  counts toward the 30 memory changes an hour. Each move is listed in the memory's drawer and can be undone; "Undo
  what this tool wrote" also moves back what the tool moved in the period and archives its new spaces left empty
  (counting the memory changes undone too). That part can't be undone as a batch (each move stays in the memory's
  history). Bringing back a deleted memory of an archived space un-archives the space; if another space took its
  name meanwhile, it comes back as "Name (2)".
- **The 30 memory changes an hour per connection is fixed**, not a setting. A connection at the limit shows it on
  its Connections card like a brake, and you can lift it there at once.
- **Display scaling of 125% and 150% has not been checked with the new screens.** WebView2 scales the page itself.

## v0.4.5 (in development; draft)

- The installer and the programs it installs are **not code-signed**.
- **Development builds (0.4.5-devN) are not releases.** They are built for the owner's own tests and are not
  published.
- **New connections start in Auto memory, and BIO CE takes the AI tool's word for where a memory came from.**
  Claude Code, Codex, and the Claude desktop app save what you state or confirm right away (Curated). These tools
  also read files and web pages: BIO CE refuses what a tool says it took from them, but it can't tell when a tool
  saves such text as something you said. Such a save stays visible on the Memories page and can be rolled back
  from its history. Deletions and conversation-capture candidates still wait for you. Connections made before keep
  their settings.
- **The v0.3 promise changed: BIO CE can read conversation files, but only if you turn it on.** Finding memory
  candidates in Codex's and Claude Code's conversation files (Connections → Capture) is off by default, also after
  an upgrade; while it is off BIO CE reads none of them, as before. See [Conversation capture](conversation-capture.md).
- **Capture finds only plain statements.** Its rules catch what is said outright ("다크 모드는 별로야", "we decided to
  use SQLite") and miss what is implied. A message typed again in another session (R8) is caught only when its text
  is the same once punctuation, spacing and letter case are left out (Unicode NFC), not when it was edited a
  little. Capture follows the tool's connection: a paused
  connection pauses it, and disconnecting turns it off.
- **Candidates wait for the conversation to stop.** One found in a conversation still going shows 15 minutes after
  the tool last wrote that conversation, so up to about 25 minutes later with the 10-minute pass.
- **Excluding a folder applies from then on.** Candidates already found in its conversations stay until you decide
  them or they expire (candidates do not record the folder). The folder is matched by its path as the AI tool
  reports it: a short (8.3) name, a junction, or a mapped drive that points to the same folder is not recognized.
- **The 14 days are checked, not timed exactly.** While capture is on, every pass (10 minutes); while it is off,
  once a day and whenever the app opens. A candidate can therefore wait up to a day past its 14 days while capture
  is off and the app stays open.
- **Measurements count decisions, waiting candidates, copies and pastes only** (Settings → Measurements). Moving
  conversations between tools by hand is counted but not shown yet; recalls per session are not counted.
- **Saving from a card waits 8 seconds** with Undo, like a delete. Nothing is written while it waits; closing the app
  saves what was waiting.
- **Bulk approval does not include candidates.** "Approve all shown" acts on suggestions only; each candidate is
  decided on its own card.
- **The duplicate check of your AI tools' saves is unchanged.** When an AI tool saves a sentence that is an existing
  memory with a few more words, BIO CE still treats it as already there (as in v0.4.4). The new check (contiguous
  words, negations, word order) is used for candidates found in conversations only.
- **The Stop hook experiment** (Claude Code only) runs only when the environment variable `BIO_CE_STOP_EXTRACT=1` is
  set and the session hooks are turned on again. It asks Claude to save what you stated or confirmed, into the inbox.
  Its hook runs through `cmd.exe` and always exits without blocking, also after going back to v0.4.4; turning the
  session hooks off and on in v0.4.4 removes it.
- **Copy my context** puts text on the clipboard. If Windows clipboard history is on, the text stays there too.
  Personal is never chosen at first; when you choose it, its memories go wherever you paste the text.
- **Who wrote a memory is known from this version on.** Revisions written before read "author unknown"; BIO CE does
  not guess their author from old source fields. An AI author is the tool BIO CE made the connection for; another
  program on this PC that has that connection's settings could write under its name, and the client's own name and
  the model's name are only notes. Changes made after going back to v0.4.4 read "author unknown" too.
- **A memory marked wrong stays out of recall until it is resolved.** A backup has the marks; a restore keeps the
  marks in use and does not bring back the backup's.
- **A memory marked wrong is asked about only where the AI asks.** Claude Code and Codex get the question when a
  conversation starts; the Claude desktop app has no session hooks, so it comes only if its AI calls
  `bio_memory_pending`. Until then the memory stays out of every tool's recall. v0.4.4 does not know the mark: after
  going back, it recalls the memory again.
- **Don't copy memories.sqlite3 by hand, and don't let a sync tool manage the data folder.** SQLite applies a
  `memories.sqlite3-wal` file it finds beside the database to that database; one left from another copy of the file
  can be laid over your memories. v0.4.4 and earlier applied it whenever anything opened the file (the app, an MCP
  server, a session hook). From v0.4.5, BIO CE opens a data file only over a -wal it wrote for that very file; any
  other -wal stops it with nothing changed (the app says which files to move aside, an AI tool gets an error, recall
  pauses). What it still can't tell: an older copy of the same file copied over it while its own -wal from a crash
  is beside it, and, after going back to v0.4.4 and up again, a -wal v0.4.4 left in a crash (it stops then; moving
  the files aside loses that -wal's last changes, which stay in the moved file). Restore through Settings → Backup
  only.
- **On a full drive BIO CE doesn't save.** BIO CE records each connection before it writes; when that record can't
  be written (the drive with the data folder is full), it doesn't open the file for writing at all: the app says
  the disk is full, an AI tool's save gets an error, a session hook goes on recalling. Reading works throughout;
  once there is room, saving works again. Keep some free space on that drive.
- **Cursor can get memories through BIO CE's Claude Code hooks.** Cursor runs the hooks in `~/.claude/settings.json`
  by default (Settings → Agents → Third-Party Imports). BIO CE's hooks don't act under Grok Build or Devin, which
  mark the hooks they run, but nothing documented tells a hook that Cursor started it. If you use Cursor and don't
  want it to get your memories, turn that Cursor setting off, or turn BIO CE's session hooks off for Claude Code.
- **A recall can be missed while another program holds BIO CE's files.** A session hook waits a short time and then
  gives up so the AI tool never waits on BIO CE; the Connections card counts such missed recalls for a week.
- **Going back to v0.4.4-rc4:** v0.4.4 opens the files as they are and does not show candidates. A backup made by
  v0.4.4 contains the control file whole, so it can contain the text of candidates still waiting; decide or discard
  them before going back if that matters. Backups made by v0.4.5 contain no candidate. **Before installing v0.4.5
  again, close v0.4.4 normally**: quit the app and end the AI tool sessions that use BIO CE (their BIO CE servers
  stop with them). A `-wal` file v0.4.4 leaves behind when it is stopped unexpectedly is refused by v0.4.5 (v0.4.4
  doesn't record that the file is its own), and the app then asks you to move it aside, which loses its last changes.

## v0.4.4-rc4 (pre-release)

- **Don't copy or replace the files in the data folder by hand, and don't keep it in a cloud sync folder**
  (OneDrive, Dropbox, Google Drive). The data folder is `%LOCALAPPDATA%\BIO-CE\data`. SQLite applies the
  `memories.sqlite3-wal` file beside the database to it, whatever file that `-wal` came from. A `-wal` left there by
  a hand copy, or put back or moved separately by a sync program, is laid over your memories as soon as the app, an
  AI tool's BIO CE server or a session hook opens the file, and the app's next close makes it permanent: memories
  can be lost. Use **Settings → Create backup…** and **Restore** instead, and keep the data folder outside any sync
  folder. If you already copied files into it, copy the whole data folder somewhere else before you start BIO CE
  again. The next release refuses to open a data file over a `-wal` it didn't write for that file.
- The installer and the programs it installs are **not code-signed**.
- **Other AI tools that run Claude Code's hooks can have their prompts blocked.** Grok Build (and possibly Cursor
  or Devin, which also read `~/.claude/settings.json`) runs BIO CE's Claude Code session hooks without their
  arguments; v0.4.4-rc4 then exits with a usage error (exit code 2), which such a tool can take as "block this
  prompt". If you use one of them, turn BIO CE's session hooks off for Claude Code on the Connections page, or turn
  off reading Claude Code's hooks in that tool. v0.5 exits quietly, and gives Grok Build and Devin no memories.
- **A memory moved to another space can leave its kept inbox item behind.** When a memory made from an inbox item
  (with **To memories** or an approved suggestion) is moved to another space, the inbox item kept for its Undo stays
  in the first space's kept area. Deleting or forgetting the memory completely in its new space does not remove that
  kept item, so its text can stay in BIO CE's database file. No list shows it and it is not used anywhere. To avoid
  it, forget the memory completely before moving it, or move it back first. A fix is planned for v0.4.5.
- **The Forget completely confirmation for a deleted memory doesn't count its kept inbox items.** For a memory in
  **Deleted memories**, the confirmation does not say how many kept inbox items go with it, but Forget completely
  still erases them (unless another memory still keeps one).
- **Delete and Forget completely are different.** Deleting a memory hides it from BIO CE's searches and your AI
  tools; it stays in **Deleted memories** (and in the database file) until you use **Forget completely**. Forget
  completely erases the memory, every earlier version, the inbox items kept for it, and the review items about it from
  BIO CE's files as far as the app can, with no undo. BIO CE cannot guarantee erasure from the drive itself (SSD wear
  leveling, the Windows page file, file system journals); backups and exports made earlier still contain it, and what
  an AI tool already read stays in that conversation.
- **Discard really deletes.** A discarded inbox item can be brought back with Undo for 8 seconds; after that it can't
  be undone.
- Automatic backups: BIO CE keeps the newest automatic backup pairs (10 by default; Settings → Backups) and removes
  older ones by overwriting them with zeros and then deleting them, as far as the app can (the same drive caveat
  applies). Only files with the names BIO CE gives its own automatic backups are removed; backups you saved yourself
  are never touched.
- Running BIO CE MCP servers: Connections shows how many are running for each AI tool. **End idle servers…** ends the
  ones without a request for 12 hours, only when you ask; BIO CE never ends them on its own, because it is not known
  whether every AI tool starts a new server for a conversation whose server was ended. A conversation that used an
  ended server may fail its next memory call until the AI tool starts a new one.
- The memory screen's search finds memories that contain every word you type, in the tab you are on; it is not ranked
  the way your AI tools' search is.
- Undoing **To memories** or an approved review gives a memory its earlier text back only if it hasn't changed since;
  otherwise it is left as it is.
- Korean and English: the app follows the language chosen in Setup, then the Windows language. Text uses Malgun Gothic
  in both languages. In the Korean app on a Japanese or Chinese Windows, the Windows UI font is used, which may not
  show Hangul evenly. What AI tools read from BIO CE (tool texts, server instructions, the memory skill) stays in
  English. A rare service message BIO CE doesn't know yet is shown in English in the Korean app.
- Big screens (1920x1080, 2560x1440) and the Korean text widths were checked with simulated screen sizes in the layout
  tests, not on real monitors of those sizes.
- Fixed since v0.4.3-rc1: the reading-pane height on small screens (the drawer scrolls), the import preview's TEXT
  column (long text ends in "…", hover a row for all of it), Suggestions now follow the space you choose, **Set
  date…** in the import preview, automatic backups no longer pile up, long titles end in "…", and a merge draft keeps
  the most detailed item. Fixed in rc4: Forget completely no longer erases an inbox item that another memory still
  keeps.

## v0.3 Auto memory (v0.3.0-rc1)

- Real-model behavior was checked once per host with a short synthetic conversation ([evaluation](real-model-memory-evaluation.md)): Claude Code saved, deduplicated, corrected, and recalled memories as intended; Codex never saw BIO CE's tools. Six and three conversations are too few to generalize. Server-side dedupe, the secret filter, and the review queue were exercised only by synthetic and mock-model tests.
- Installation on a clean Windows account or VM is **not verified**: creating another Windows account needs administrator rights, and Windows 11 Home has no Windows Sandbox. The v0.3.0-rc1 installer E2E ran silently on the developer's own account with synthetic data, and the GUI was checked by window capture only (no input was sent while the user was working).
- The policy's secret, injection, triviality, and duplicate checks are heuristics. A credential without digits or symbols, an instruction phrased in an unlisted way, or a paraphrased duplicate can pass; mentions of credentials are sent to review instead of being stored. The host model's judgment comes first and BIO CE's checks are a backstop.
- **Codex CLI and code mode.** Codex 0.162 runs its catalog models in code mode, which shows the model neither BIO CE's MCP tools nor its server instructions (open Codex issues #32101, #24536, #55512; no fix through 0.164.0). BIO CE's server, tool listing, and tool calls work, so a model that knows the tool names can use them; with trusted session hooks BIO CE tells it the names, which was not verified with a real model. BIO CE does not apply unofficial Codex settings such as `features.code_mode.direct_only_tool_namespaces`. See [Codex support](codex-support.md).
- Codex runs new or changed hooks only after the user approves them with `/hooks`. Claude Code defers MCP tools behind `ToolSearch`, so the model must load BIO CE's tools before calling them.
- The connection token is stored in the host's user configuration in plain text. Grants limit what an AI host does through BIO CE; they do not protect against other programs running as the same Windows user.
- FTS5 recall is lexical. Korean words with attached particles (e.g. "배포를" vs "배포") may not match each other, so per-prompt recall can miss related memories.
- Settings backups are two files (`X.sqlite3` and `X.control.sqlite3`). A restore keeps the current connections, permissions, activity log, review queue, and app settings (inbox periods, file text limit); it only brings back project spaces, folder links, and inbox bookkeeping from the second file. Backups made by v0.4.1 or earlier have no second file and restore memories only.
- Automatic retraction is disabled by design; every retraction request waits for the user.

## v0.4.2-rc1 (pre-release)

- Discarding an inbox item removes it from BIO CE's files as far as the app can (freed space in the database and its
  log is overwritten). BIO CE cannot guarantee erasure from the drive itself (SSD wear leveling, the Windows page
  file, file system journals), and backups made earlier still contain the item.
- Going back from 0.4.2 to 0.4.1 keeps General memories and existing connections working. Inbox items and
  project-space memories are not shown by 0.4.1; they stay in the database and appear again after updating to
  0.4.2 again.
- Backups made by 0.4.1 or earlier are one file and restore memories only; project spaces found in them come back
  named "Restored: <name>".
- A space name that matches no space, or more than one, uses General (the result says so). Hosts that ignore the
  `space` argument save to General.
- Inbox and space management (moving, discarding, the space picker) is part of the built-in Community Engine only,
  like the review queue.
- Inbox expiry runs while the BIO CE app is open (at start and then daily); with the app closed, items are proposed
  and discarded the next time it runs.
- No real-model comparison of curated and collect mode was run for this candidate.

## v0.4.3-rc1 (candidate)

- The installer and the programs it installs are **not code-signed**.
- Claude desktop app: verified with the Microsoft Store version 5.11492 on 2026-11-14 (a memory saved in a chat
  was visible at once in BIO CE and Codex, and the other way round). The installer (non-Store) version was not
  run. The app has no session hooks, and whether its model uses BIO CE on its own, without being asked, has not
  been verified. The memory skill can only be added by uploading the ZIP yourself.
- The Claude desktop app reads its settings when it starts: quit it completely and reopen it after connecting or
  disconnecting. If it is open while BIO CE changes the file, it may write its old settings back when it quits.
- Imports: sensitive-entry labels and source-note detection are local word patterns (Korean and English). They
  can miss things or label harmless entries; check the preview. Dates written by another AI are never treated as
  confirmed until you confirm them.
- Sorting suggestions compare wording, not meaning: two entries that say the same in different words are not
  suggested for merging, and entries that share only their opening words ("The user …") are not merged either.
  An approved suggestion can be undone (right after approving, from History, or with Undo merge in the inbox): the
  inbox items it used are kept, not deleted, and so is an inbox item you move to your memories. They stay in your
  memory file, and in backups, until you undo or delete the result (Discard, or Retract the memory): then they are
  deleted with it, the way a discard deletes. There is no separate place to view them. A suggestion approved before
  0.4.3-rc1's fourth candidate deleted them and can't be undone.
- Restoring a backup first saves your current memories as a backup ("auto-before-restore-…" in the backups folder
  of the data folder). Since 0.4.4-rc4, BIO CE keeps only the newest automatic backups (10 pairs by default) and
  removes older ones. Copy one you want to keep to another folder.
- Exports are plain text and not encrypted; a Personal export contains your personal memories.
- The smallest supported window is 860x560 at 100% display scaling (1290x840 at 150%). A screen that can't fit it, such as 1024x768 at 150%, gets a smaller window: nothing is cut off sideways (buttons wrap, table columns fit, long lines end in “…”), but the Memories and Inbox reading panes can run out of height, so lines under the title, and in Memories the Show details row, may not fit. Maximize the window, use a lower display scaling, or use the right-click menu on the Memories list.
- The MCP server refuses to start until the BIO CE app has created its data folder. An AI app connected before
  BIO CE was opened once shows the server as failed until you open BIO CE.
- On a 768 px tall screen with Windows text size set much larger (about 150%), the Memories reading pane can be
  too short for its buttons; use the right-click menu on the list.
- In the import preview, the TEXT column shows the start of long entries when the window is narrow (the short
  columns keep their full text first). Select a row to read the whole entry under the table.
- The Suggestions page lists suggestions for every space and names the space on each card; the Space box above it
  doesn't filter them.
- Changing an entry's text with **Edit…** in the import preview clears its source date, because that date was about
  the original text. **Confirm dates…** can't bring it back (it confirms source dates); type the date in the Edit
  window's "Said on" field if you know it.
- An imported entry that is close to an item already in the inbox is imported as a new item, and Suggestions then
  offers to merge them. Only an entry close to one of your memories goes to review as a possible change.

## v0.4.1-rc1 (pre-release)

- The installer and the programs it installs are **not code-signed**. A Windows PC without Python or Git has **not been verified**; the automated clean install ran on a GitHub-hosted runner that has both.
- Codex keeps one BIO CE MCP server per open conversation and does not start a new one if it ends, so BIO CE does not end idle servers: they stay until the conversation or Codex closes. An idle server uses little memory and, after 60 seconds, holds no database file open. Setting `BIO_CE_MCP_IDLE_SECONDS` ends idle servers, but then the next memory call in that conversation fails (verified with Codex 0.166 and the desktop app's 0.167).
- Upgrading closes running BIO CE MCP servers (Setup asks first; a silent install closes them and logs it). Open Codex or Claude Code conversations then need a new conversation to use BIO CE again.
- The Codex code-mode option needs Codex 0.166 or later. BIO CE checks the command-line tool's version; it cannot check the version bundled with the Codex desktop app.
- The memory skill only says when to use BIO CE; whether a real model follows it on its own has not been evaluated at scale. The server's memory policy still decides what may be stored.
- Uninstalling now warns when Codex or Claude Code still start this installation, but it still does not change their settings: disconnect in BIO CE first. The warning only appears in an interactive uninstall.
- The Claude desktop chat app is not supported; Claude Code is.

## v0.4.0-rc1 (candidate)

- BIO CE uses only its built-in Community Engine. Settings → Memory engine lists BIO Core as not installed; choosing another engine is disabled in this version, and BIO CE never switches engines on its own. Each engine would keep its own memories; nothing is copied between engines.
- Repeated identical review requests are merged only when their normalized title and text match exactly. A reworded repeat still creates a second review item, and two hosts sending the same request at the same moment can, rarely, create two.
- Uninstalling does not disconnect AI hosts: the uninstaller does not edit Codex or Claude Code settings, so after an uninstall with a host still connected, the host's `bio-ce` MCP server entry and session hooks point to the removed program and may fail to start. Disconnect each host on the Connections page first, or remove those entries afterwards.
- The installer and the programs it installs are **not code-signed**; Windows SmartScreen may warn about a downloaded copy. Check the SHA-256 in the release notes before running it.
- The unattended clean install ran on a fresh GitHub-hosted Windows runner, which has Python and Git installed. Other installer runs used the developer's own Windows account, including one inside another app's MSIX package context where Windows redirected `%LOCALAPPDATA%` and one started through Explorer. A Windows PC without Python or Git is still **not verified**.

## Duplicate checks

When an AI asks to save a memory, the default check compares the proposed title and body with up to five full-text search results per readable space. Search can rank several memories together even when their punctuation differs. An identical memory outside those results can be saved again, including one in another readable space.

The save path rechecks the connection and readable spaces before it uses a match. If permissions change while a save is being prepared, check the connection before trying again. A changed or expired candidate is checked against the proposed text and its current validity before a duplicate is reported. The title and body are compared separately, including for a title with a line break.

If a save appears twice, compare both entries and their history before retracting either one. A similarity notice means the new memory was saved. An `already_exists` response means the existing entry was found and no new copy was saved.
