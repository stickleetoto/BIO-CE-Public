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

When BIO CE folds the `-wal` into a data file, or opens a data file for writing, and its record shows an earlier
fold that was interrupted and that the check already accepts, it now records the file as it actually is, under the same
lock the fold uses: when a connection opens (only when it gets that lock; otherwise it leaves the record to the next
fold), and again at the start of every fold, so a BIO CE process that was already
running when the other one was interrupted does not carry the old record forward either. Everything the check refuses is
still refused: another file copied over it, the same file changed in place outside BIO CE (see Known limits), another
file's `-wal`.

1.1.1 does not open a folder that is already in the refused state by itself.

## If you saw that message

Use these steps only if you have never copied, restored or synced your data folder (for example with OneDrive, a backup
tool, or by copying files back by hand) and the message still appeared. If you have, follow what the BIO CE app says
instead: there the `-wal` may really belong to another file.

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

If these steps are too hard, keep the copy from step 2 and tell us in an issue on this repository.

## Known limits

- While the record still shows an interrupted fold, a program other than BIO CE that rewrites the data file in place
  (the same file, not a copy put in its place) is not noticed when the file's modified time is later than the
  interrupted fold; the next fold then records that file as the current one. This is as in 1.1.0 (where it was accepted
  at every start instead); 1.1.1 does not change it.

## Checked for 1.1.1

(To be filled in from the release-qualification run.)
