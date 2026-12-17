<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# BIO CE v1.1.1 — Release Notes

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

The release build comes from release qualification run 49973529965 on GitHub (commit be0d9b9, every step passed):
`BIO-CE-Setup-v1.1.1.exe`, 31,194,631 bytes, SHA-256
`63dbe35efa868267603404b295587809746c40acc38768ebc6d8da787bbaaef4`.

| What | How | Result |
|---|---|---|
| Unit, integration and data-safety tests | the release qualification runner | 4,004 tests, 0 failed (13 skipped) |
| Clean install of the release build, unattended | the release qualification runner | 10 checks, 0 failed (2 not run: no Claude or Codex app on the runner) |
| Upgrade from the published v1.0.0 installer, roll back to v1.0.0, uninstall, reinstall | the release qualification runner, synthetic data | 39 checks, 0 failed (4 not run, same reason) |
| The installer's contents: hashes, no private data, licenses, no test code | the release qualification runner | 16 of 16 passed; SQLite 3.54.1 in both programs |
| Two interrupted folds in a row on the same file (the defect fixed here), with and without a BIO CE connection already open, every point where a record is written | the owner's PC, sandboxed, SQLite 3.54.1 and 3.49.1 | opens, nothing lost |
| Another file copied over the data file, the same file changed in place with an earlier time, another file's `-wal` | the same | still refused |
| BIO CE killed right after it starts (1,320 times) and while it writes (800 times) | the same, synthetic data | refused 0 times |
| Data made by 1.0.0, 1.1.0 and 1.1.0rc1, then 1.1.1 interrupted twice, then back to the earlier version | each version's code in sandboxed user folders, without installing | every memory found, files whole |

Not checked: the upgrade from the v1.1.0 installer itself (the upgrade from the v1.0.0 installer was run, and 1.1.0's
data was checked without installing), a clean Windows PC without Python and Git, and an endurance run on 1.1.1.
