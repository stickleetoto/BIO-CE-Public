<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# BIO CE 1.3.0 release notes

> **This version has been withdrawn.** The current release is [1.2.0](RELEASE_NOTES_v1.2.0.md). If you installed 1.3.0, read [what to check first](README.md#installed-1-3-0). The text below is kept as published.

[한국어](RELEASE_NOTES_v1.3.0.ko.md) · [Installation and updates](docs/desktop-installation.md) · [Known limitations](docs/known-limitations.md)

You control when a wrong mark is cleared. Project handoff and memory replacements require a separate migration.

## Before you update

**Keep project handoff and memory replacements off for real data.** Both are off by default.
An update alone does not enable them. The installed app may show a Projects menu even when they are off.

1. In **Settings → Backup and restore**, make a backup. Keep `X.sqlite3` and `X.control.sqlite3` together.
2. Close BIO CE, its servers and all connected AI tools. Check for servers running from other folders.
   An older server can continue to write and can return a replaced memory as current.
3. After installing a verified update, reopen the desktop app and start new conversations in your AI tools.

**Do not open a migrated data folder with version 1.2 or any older release.** Once activation starts,
keep the original pair and the separate `before-projects-…` backup together. The app cannot undo activation.
A backup made before activation cannot be restored over an enabled store, including the one made at activation.

## Changes you can use with projects off

- A wrong mark follows a memory through edits, moves, undo and restoration after reversible deletion.
  Only you can clear it in **Memories**. An AI cannot edit or retract a marked memory.
  A permitted `bio_memory_resolve_flag` request returns `user_action_required`.
- Search, ordinary recall, text exports and **Copy my context** omit marked memories.
  A tool with read permission can still read one by ID or ask about it. Backups may contain the text.
- For space descriptions, use `bio_space_list`. The descriptions in `bio_memory_start` are empty.
- A concurrent change can interrupt a read or leave a session hook without context. Retry the read after
  activity settles. If a write may already have succeeded, check the current revision and history before acting.

## If a project operation was interrupted

Close all tools. Preserve a separate copy of the entire original data folder, including any WAL, SHM and
journal files. Keep each backup pair separate. Do not swap files or repeat activation.

On restart, the desktop checks both databases and the backup pair. It can cancel a verified preparation
or confirm an installation that already finished. It never installs project tables on restart.
It checks overlapping writes from an older AI server, including saves, edits, retractions, moves, new
spaces, client notes, write limits and responses to wrong marks. History, permissions and audit logs
must agree. Direct edits from an older desktop cannot establish an authorized AI write.
Unexplained changes, altered permissions or missing records can
still block access. This check can use extra memory. It does not copy the backup over your live data.
An older AI's response cannot clear a mark that was open when activation began.

**Missing evidence.** An older version did not retain the ID of a deleted source. A deletion marker
and missing items can also result from damage. BIO CE treats that revision as unavailable. If the
remaining records, permissions and current revision all check out, you can explicitly withdraw the
approval in the desktop app without seeing the text. Withdrawal preserves the audit trail. It cannot
restore the text, send the revision to an AI or grant access. If you suspect damage, keep both
databases and their backups intact and seek recovery help.

An archived space with a current approval offers withdrawal only. It stays archived. You cannot browse,
restore or erase its history there. A new state needs fresh approval. See [project handoff](docs/project-handoff.md).

## If permanent deletion stopped

- **Started in version 1.3.** Finish **Forget completely** in 1.3 before considering a return to 1.2,
  even with projects off. Version 1.2 can mark cleanup complete while leaving original inbox text from
  version 0.4 in the database. Returning to 1.3 may leave that text in place.
- **Started in an older app on an enabled folder.** The desktop may refuse to open it. Preserve the
  folder first and confirm that all other apps are closed and the copy is safe. If the installed app
  can verify one remaining memory, a second confirmation offers to keep it and mark
  the current revision wrong. Choose **No** if unsure. Confirming cancels any pending deletion of that
  memory. It cannot recover erased originals or reviews. Restart BIO CE after confirming. Deletion requires
  a separate decision. If the offer does not appear, keep the files intact and seek [recovery help](docs/project-backup-and-recovery.md).

## Verification

[Windows CI #45](https://github.com/stickleetoto/BIO-CE-Public/actions/runs/51912945007) · [Release Qualification #15](https://github.com/stickleetoto/BIO-CE-Public/actions/runs/51920246448)

On Windows Server 2025, 233 automated installer steps passed. Tests covered a fresh installation, upgrades from 1.2.0, 1.1.2, 1.1.1, 1.1.0 and 1.0.0, rollback, backup and restore, removal and reinstallation. Rollback coverage applies only before project migration starts.

In an offline Windows 11 Home x64 VM, we closed the app and tools before upgrading 1.2.0 to 1.3.0. When we reopened the app, five synthetic memories in three spaces and both CLI connection settings were intact. The app flagged the older guidance files for updating.

We uninstalled the app and chose to keep the data. After reinstalling, we found all five memories in the same spaces. Claude Code and Codex CLI registered again and passed the app’s local MCP tool list, search and read checks. We used a hard link for `codex.exe` because the WinGet alias failed. We did not test live model conversations. Declining project activation left the five memories intact and created no migration backup.

The runner lacked the Codex and Claude Code CLIs, so 22 registration steps did not run. The 23 manual Windows 11 checks are only partly complete. The installed approval window remains unverified. Leave project features off for real data until approval and recovery checks are complete.

## Verify the installer

The installer is unsigned. Download the installer and `SHA256SUMS.txt` from the same release. Run this in PowerShell and compare the complete hash. Stop if the values differ or you cannot verify the source.

```powershell
Get-FileHash -Algorithm SHA256 .\BIO-CE-Setup-v1.3.0.exe
```

- [GitHub Release](https://github.com/stickleetoto/BIO-CE-Public/releases/tag/v1.3.0) · `BIO-CE-Setup-v1.3.0.exe` · 39,547,744 bytes
- SHA-256 `dd6c702ea20de318ebf97971981f9bb3fb9daae4c104748c494517ce2ddf61d9`
- [Git](https://github.com/stickleetoto/BIO-CE-Public/commit/f1a35cc0bbfba8dbeb9cd4d65341c73fda8cf9a5) `f1a35cc0bbfba8dbeb9cd4d65341c73fda8cf9a5`
