<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# Project backups and recovery

**Project handoff and memory replacements are off by default.** This guide describes
a development feature. It does not authorize migration of a working data folder.
Wait for a release approved for your installation before using it with personal data.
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

For a backup named `April.sqlite3`, keep `April.control.sqlite3` beside it.
The first file holds memories, approved project history and replacement records.
The companion holds a snapshot of control records and a fingerprint of the memory
file. Keep both private. BIO CE does not encrypt these files. A backup made before
a deletion may still contain the deleted material.

Use the desktop backup command and a new name. Keep a separate known-good pair
that reflects any permanent deletions. Automatic backups rotate. Copying an open
database file by itself can miss changes in its write-ahead log.

## Restore a project backup

Stop other writers, including AI tools, before choosing the memory file from a
trusted pair. Keep enough free space for the automatic safety backup and a staged
copy. Leave both selected files in place until the operation finishes.

- A restore can replace work done since the snapshot. BIO CE makes an
  `auto-before-restore-…` safety backup in the local `backups` folder before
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
The desktop app checks pending history when it opens the original pair.
BIO CE also checks before the next move on the managed path. It can
fill in missing history once or finish clearing a confirmed record. It never
repeats the move or replays a space archive.

An unresolved move can block further moves, manual and automatic backups,
and restores even when the app can still show other memories. Keep the last
verified backup separate. Do not delete the pending record.

If the files, current revision, access or history cannot be verified, stop
moving memories and preserve both files. Do not switch versions, retry the move
or replace the pair with a backup to clear the warning. The legacy path has no
durable handoff between the two files. A process exit between commits there
can still leave a move without history.

## Returning from version 1.2

**Do not open an enabled data folder with version 1.2.** A running older
server can keep writing. If you already used an older version, stop all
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
absence of the memory and its revisions. A tool or hook cannot perform that
cleanup. Until the new desktop verifies a completed deletion, a read of an
unrelated memory can fail and a session hook can return no context.
If deletion stopped early, even the new desktop may be unable to open the
folder. Keep both files and seek recovery help.
A failure to record the identifiers can also stop an older app's deletion.

Older edits and moves can invalidate evidence or suspend a link, even after a
move back. Restoring a withdrawn memory does not automatically reactivate it or
reconfirm incoming links. On returning to a project-aware build, check the
current memory, its space and the approved state. Review any reactivation and
each affected link separately. If history is incomplete, leave the affected
project unused until its records can be verified.

## When the result is uncertain

During first activation, the two databases commit separately. If activation
stops after the memory file changes but before the control file commits,
the desktop and connected tools may be unable to open the folder. A backup
pair alone cannot distinguish this interruption from loss of one file after
a successful activation. Do not repeat setup or exchange individual files.

A failed or interrupted operation can leave changes on disk. In particular,
memory replacement and the final control update are separate steps. An approval
can also be saved before its audit entry or reply arrives. An error or missing
reply does not prove that nothing changed.

1. Stop activity in BIO CE and connected tools. Do not repeat an approval,
   enablement or restore. Do not switch to an older version to bypass a refusal.
2. Preserve the complete data folder, including `memories.sqlite3`,
   `control.sqlite3` and any adjacent `-wal`, `-shm` or journal files. Keep the
   selected pair, safety backup and any earlier known-good pair separate. Do
   not remove side files, edit database tables or overwrite the originals.
3. Record the operation, approximate time, version and error text without
   sharing private memory content, credentials or database files publicly.
4. Have the current files and backup pair checked before resuming. Reconcile
   approved revisions and replacement history with recent activity, permissions
   and deletions. If the outcome cannot be established, keep tools disconnected
   and seek recovery assistance. A fresh approval is needed for any new change.

See [Known limitations](known-limitations.md) and
[Desktop security](desktop-security.md) for local storage and installation risks.
