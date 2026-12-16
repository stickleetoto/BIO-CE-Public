<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# BIO CE v1.1.1 — Release Notes (draft)

v1.1.1 fixes one defect in 1.0.0 and 1.1.0: after two unlucky interruptions, BIO CE could refuse to open its own,
healthy data file. Nothing else changes. Your data files keep their format; 1.1.0 and 1.0.0 still open what 1.1.1
writes.

## What was wrong

BIO CE checks, before it opens a data file, that the `-wal` file beside it (the file's recent changes) was written for
that very file, so that another file's changes are never laid over your memories (for example after a backup or a sync
tool put another copy in place). It keeps a small record of the file's state for this check.

When a BIO CE process (the app, an AI tool's BIO CE server, or a hook) was killed at one exact moment while it folded
the `-wal` into the data file, and a second one was then killed at another exact moment while it began to do the same,
the record no longer matched, and the next start took the file for another file. SQLite itself found the file whole.
It needs both interruptions on the same file, while another BIO CE connection was reading it; AI apps start and stop
their BIO CE servers often, so it could happen, rarely, in normal use.

You would have seen this in the app: **"BIO CE did not open a data file"**, saying the `-wal` file "is left beside it"
for a file BIO CE did not last open; and in your AI tools: "BIO CE did not open memories.sqlite3 (or control.sqlite3):
the ...-wal file beside it was written for another file that had this name before".

## What 1.1.1 changes

When BIO CE opens a data file whose record shows an interrupted fold that the check already accepts, it now updates the
record to the file as it is, under the same lock the fold uses. Everything the check refuses is still refused: another
file copied over it, the same file changed in place outside BIO CE, another file's `-wal`.

1.1.1 does not open a folder that is already in the refused state by itself.

## If you saw that message

Do not choose "move the -wal and -shm out of the folder" yet: in this case the `-wal` is BIO CE's own, and moving it
out loses the last changes (for example the memory saved last).

1. Close BIO CE and every AI app that uses it.
2. **Copy the whole data folder** (`%LOCALAPPDATA%\BIO-CE\data`, with every file in it) to another place. Keep this copy
   until you are sure nothing is missing.
3. Fold the `-wal` into the data file with SQLite's own tool, which keeps every change: with the
   [SQLite command-line tool](https://sqlite.org/download.html) (`sqlite3.exe`), in the data folder, run
   `sqlite3 memories.sqlite3 "PRAGMA wal_checkpoint(TRUNCATE);"` (or `control.sqlite3`, whichever file the message
   named). It prints `0|0|0` when every change was folded in.
4. Start BIO CE again.

If anything is unclear, keep the copy from step 2 and do not delete any file.

## Checked for 1.1.1

(To be filled in from the release-qualification run.)
