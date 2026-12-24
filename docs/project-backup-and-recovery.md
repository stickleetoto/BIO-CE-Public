<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# Project backups and recovery

[한국어](project-backup-and-recovery.ko.md)

**Project handoff and memory replacements are off by default.** Leave them off
for real data until the checks on installed PCs are complete. Updating the program
does not enable them. This guide covers the optional transition in version 1.3.
Recovery after a forced shutdown on an installed Windows PC remains unverified.

## Before you enable projects

Use the desktop confirmation only with an original pair of local databases that
has never been migrated. If you are unsure whether a previous attempt completed,
stop and follow [When the result is uncertain](#when-the-result-is-uncertain).

1. Close connected AI tools and finish any pending reviews. Make sure you have
   room for a backup of both databases and a separate working copy.
2. Review which connections can read each project. Approved state stays in the
   local database, but an AI tool with read access may send it to its provider.
   Enabling the feature does not approve a proposed change.
3. In an approved build, read the desktop prompt before confirming. BIO CE
   creates and checks a new backup pair before adding project records to the
   memory database. Keep this original pair separate from later backups.
4. After a confirmed success, restart connected AI tools. Check the intended
   project and permissions before approving any changes.

Opening an existing database does not opt it in. A missing project section alone
cannot tell you whether a file is original or has lost previously approved data.

## Keep the two backup files together

The default folders serve different purposes.

- Ordinary automatic backups (`auto-…`) rotate in `%LOCALAPPDATA%\BIO-CE\data\backups`.
- The pair made before project activation (`before-projects-…`) stays in `%LOCALAPPDATA%\BIO-CE\backups`.
  It is outside that rotation. Keep it separate. It cannot undo activation or restore an enabled store.

For a backup named `April.sqlite3`, keep `April.control.sqlite3` beside it.
The first file holds memories, approved project history and replacement records.
The companion holds a snapshot of control records and a fingerprint of the memory
file. Keep both private. BIO CE does not encrypt these files. A backup made before
a deletion may still contain the deleted material.

Use the desktop backup command and a new name. Keep a separate known-good pair
that reflects any permanent deletions. Copying an open
database file by itself can miss changes in its write-ahead log.

## Restore a project backup

Stop other writers, including AI tools, before choosing the memory file from a
trusted pair. Keep enough free space for the automatic safety backup and a staged
copy. Leave both selected files in place until the operation finishes.

- A restore can replace work done since the snapshot. BIO CE makes an
  `auto-before-restore-…` safety backup in the ordinary automatic backups folder before
  replacement. Preserve it if anything goes wrong.
- A matching fingerprint establishes which memory file the companion describes.
  It cannot establish that the pair is recent, trusted or safe to restore.
  BIO CE also checks project history, evidence, replacement records and space
  mappings against the active store. A valid older pair may be refused.
- A project restore requires the matching companion. A memory-only backup or a
  pre-migration backup cannot be used to remove project history from an enabled
  store. The older memory-only recovery path applies only to legacy stores.
- Current connections, grants, limits and audit history stay in force. The
  restore reconciles related records such as pending reviews and wrong-memory
  flags. Check the restore result, project state, suspended replacements and
  access settings before reconnecting tools.

If the active pair is missing or badly damaged, the usual continuity checks may
be impossible. Preserve the files for recovery assistance. Do not initialize an
empty store over them or mix files from different backups.

An enabled project backup cannot initialize an empty replacement store. A
new PC or a lost original may have no matching history to check. A restore that
would undo a deletion, withdrawal or move can also be refused. Keep the pair
for recovery assistance. A backup alone cannot guarantee recovery.

## Interrupted moves

On an enabled database, BIO CE saves a pending history record with the move.
It includes identifiers, the revision, the two spaces, a time and a check of
the original pair. It contains no title, memory text or connection token.
BIO CE checks pending history when the desktop app opens the original pair,
before the next managed move and before a manual or automatic backup.
This check can write to the original files before a backup starts. BIO CE
can add a verified entry to the live history once or clear a confirmed
pending record. A failed backup does not undo those repairs. BIO CE never
repeats the move or replays a space archive.

If BIO CE cannot verify the files, current revision, access or history,
further moves, manual and automatic backups and restores are blocked.
Other memories can still be visible. Do not retry the move, delete the
pending record or switch versions to clear the warning. Follow the
[file preservation steps](#when-the-result-is-uncertain) below.

The legacy path has no durable handoff between the two files. A process
exit between commits there can still leave a move without history.

## Returning from version 1.2

**Do not open a migrated data folder with version 1.2 or any older release.**

Even if you have never started activation, finish any interrupted **Forget
completely** operation in version 1.3 before considering an earlier installer.
Version 1.2 can mark a deletion complete while retaining original inbox text
from version 0.4. Reinstalling version 1.3 may leave that text in place.

A running older server can keep writing. If you already used an older version, stop all
connected tools before opening the folder with the matching new desktop app.

**Version 1.2 can show a replaced decision as current.** It cannot display the
new project records or apply their replacement rules. Avoid relying on its
search results for current project decisions. Keep the added database objects
intact. The database version numbers alone do not identify project support.

Enabling projects records which wrong marks were open at the time. A mark
already closed before that point stays closed. An AI using an older build can
still change data there. On return, its later closure of a protected mark does
not clear your decision. Review the live memory in its current space before
clearing the mark yourself. Missing or damaged activation records require
recovery assistance. Keep the original pair together.

When an older desktop permanently deletes a marked memory, the control
database temporarily records the mark number and memory ID. The new desktop
removes these identifiers only after checking the deletion record and the
absence of the memory, all revisions and search entries. A tool or hook cannot perform that
cleanup. Until the new desktop verifies a completed deletion, a read of an
unrelated memory can fail and a session hook can return no context.
If deletion stopped early, even the new desktop may be unable to open the
folder. Keep both files and seek recovery help.
A failure to record the identifiers can also stop an older app's deletion.

**Keeping a memory after an interrupted deletion.** Close every connected
tool and app, including older copies of BIO CE. Preserve the entire original
data folder separately, including any journal files. Only a trusted desktop
installation can offer this choice at startup. It requires one unresolved
mark, one matching pre-activation backup pair and a surviving, unchanged
memory in its original active shared space. If the app cannot verify these
conditions, leave the folder intact and seek recovery help.

Both prompts default to **No**. Confirm only if you intend to keep the
remaining memory. The app cancels its pending deletion, if any, and adds a
new wrong mark to the current revision. It does not recover previously
erased originals or reviews. Restart the app and inspect the mark before
making any further changes. Do not reopen this folder in an older version.

Older edits and moves can invalidate evidence or suspend a link, even after a
move back. Restoring a withdrawn memory does not automatically reactivate it or
reconfirm incoming links. On returning to a project-aware build, check the
current memory, its space and the approved state. Review any reactivation and
each affected link separately. If history is incomplete, leave the affected
project unused until its records can be verified.

If a deletion marker and missing evidence occur together, BIO CE cannot
distinguish permanent deletion from damage with the same symptoms.
The revision stays unavailable. After the remaining records, permissions
and current revision are verified, the owner can explicitly withdraw the
approval without displaying its text. This preserves the audit trail.
It does not restore data, share the state with AI tools or grant access.
In an archived space you can only withdraw the current approval. To erase
the entire state history, do so before archiving the space.

## When the result is uncertain

The two databases commit separately during first activation. The desktop
records a temporary preparation step in the control database before the
memory database commits. Preserve both original files and both backups.
On startup, the desktop compares the pending operation with the original
pair and its backup. When all checks match, it can clear a preparation
that did not install the project tables, or confirm an installation that
already finished. Clearing a preparation leaves the feature off. Enabling
it later requires a new confirmation.

Keep older apps and AI tools closed until activation finishes. A server that
was already running can finish work between the two commits or before the
desktop confirms activation. On restart the desktop checks the original
records and both backup files. It can recognize an older server's saves,
edits, withdrawals, moves, new spaces, client notes and write limits when
the corresponding history, permissions and audit records agree. A question
about a wrong mark or an older AI's answer does not clear a mark that was
open when installation began.

The desktop may need extra memory to check revisions and the search index
using temporary in-memory copies. It never restores those copies over live
data. A permission change, an unexplained edit, an incomplete move without
history or a missing record can still block access. Keep the original pair
and backups together. An older desktop's direct edits cannot be verified
as writes from an authorized AI connection.

The app never installs tables on restart. A missing backup, a changed file
or an older interruption without a verifiable preparation can still block
access. A backup pair alone cannot prove which operation finished.
Do not repeat setup or exchange individual files to get past a refusal.

A failed or interrupted operation can leave changes on disk. In particular,
memory replacement and the final control update are separate steps. An approval
can also be saved before its audit entry or reply arrives. An error or missing
reply does not prove that nothing changed.

1. Close all BIO CE apps, servers and connected tools. Do not repeat an
   approval, activation or restore. Do not switch to an older version.
2. Copy the entire original data folder (normally `%LOCALAPPDATA%\BIO-CE`)
   to a separate local folder. Include `memories.sqlite3`, `control.sqlite3`
   and any remaining WAL (`-wal`), SHM (`-shm`) or journal files. Preserve
   every existing backup pair in a separate local folder by date and time,
   including the selected pair and the safety backup. Do not exchange
   individual files, remove side files, edit tables or overwrite originals.
3. Record the operation, approximate time, version and error text without
   sharing private memory content, credentials or database files publicly.
4. Have the current files and backup pair checked before resuming. Reconcile
   approved revisions and replacement history with recent activity, permissions
   and deletions. If the outcome cannot be established, keep tools disconnected
   and seek recovery assistance. A fresh approval is needed for any new change.

See [Known limitations](known-limitations.md) and
[Desktop security](desktop-security.md) for local storage and installation risks.
