<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# Project handoff on Windows

**Off by default.** This guide describes the installation checks for a candidate build.
A passing test with synthetic processes or a source checkout does not qualify an installed build.
Keep handoff off until the installed build and its native review window have passed independent review.

## Before an installation review

1. Use an isolated Windows 11 x64 account with synthetic databases and no personal host credentials.
   Keep Windows protections enabled. Use the normal interactive account for both programs without elevation.
2. Verify the exact installer against the SHA-256 published for that build through a trusted release channel.
   Stop if the source or digest is uncertain. A checksum alone cannot authenticate an unsigned publisher.
   See [Desktop installation](desktop-installation.md#download-and-verify).
3. Close the desktop app and connected AI tools, including their MCP processes. Keep a verified
   backup of the memory and control databases together. Protect both files as sensitive data.
   Consider rollback only if project activation has never started on this pair. Never combine files
   from different backup generations.
4. Use one local fixed-drive program folder outside the data directory. Avoid redirected folders,
   junctions, symbolic links and hard links. Install the desktop app and MCP server from the same build.
   Keep the original program folder on upgrade. Verify manual client paths if the location changes.
5. Start the desktop app, complete its data notice and start fresh AI tool sessions. Check the connection,
   its space permissions and the expected starting revision. Installation alone does not authorize a save.
   Project setup requires a separate native confirmation and verification of a backup of both databases.

## What to check before approving

The installer carries a digest for the build's file manifest. Setup records that digest, the version and
the installation folder outside the payload under the current user's Windows account. The app and MCP
server check the files, roles and login against that evidence. The folder or a recalculated manifest
alone is insufficient. A process able to rewrite both the files and the per-user evidence can change
what these checks accept. This is a consistency check within the account, not publisher authentication.

Before opt-in, the desktop can show an idle Projects menu without pinning files. Opening a project
action requires a full check before any dialog or listener. A missing or changed installation closes
the menu. An enabled desktop verifies the installation at startup, during each active timer check
and again at protected operations. The first check can delay the window while it hashes the files.

The local pipe is restricted to the same interactive logon. Both processes check the other endpoint's
identity and lifetime. Only the desktop review window can collect an approval. Check the connection,
space, author, source references, deletions and final text, including escaped characters. After an edit,
review the entire updated proposal. Reject unexpected requests. Disable desktop automation before review.
The web page, MCP tool and session hooks cannot approve a proposal.

Anyone controlling the same account, an administrator or software that can control the desktop may
change the installation, registration or input. This includes an AI coding tool allowed to run commands
as the installing user, even though ordinary MCP calls cannot approve a proposal. The app cannot
prove a physical person clicked a button.
Do not rely on this feature against those threats. Connected tools may send approved project data to
their providers. See [Desktop security](desktop-security.md).

## If a request stops

- **Unavailable or expired.** Check that the correct desktop app is open in the same login, the original
  connection is active and the space still permits the operation. After a lock, user switch, update or
  restart, discard the old review. Read the current state before creating a fresh proposal.
- **Unknown result.** A save may already have committed. Do not resubmit automatically. Reopen the current
  project with an authorized connection and compare its revision and contents. If you cannot verify the
  result, stop and preserve the backup.
- **Installation check failed.** Close both processes. A late setup failure may leave installed files in
  place. Do not assume an automatic rollback. If unfamiliar files remain, leave them alone and request
  recovery help. Reinstalling into a folder with unexpected files can fail again. Verify the original
  installer before repairing a known installation. Never edit registry values,
  regenerate the manifest or loosen pipe permissions to make the check pass. If verification still fails,
  leave handoff off and report the build version and failure stage without tokens, paths or proposal text.
- **Rollback.** Do not open a migrated data folder with version 1.2 or any older release.
  Older tools can keep writing and may present a replaced memory as current. If activation was
  interrupted or you are unsure, close all BIO CE apps, servers and connected tools. Preserve
  the entire original data folder, including any remaining WAL and SHM files. Keep each backup
  pair in its own local folder by date and time. Do not swap individual files. Follow the
  [recovery steps](project-backup-and-recovery.md#when-the-result-is-uncertain).

## Release review checklist

Record these checks for the exact frozen installer before enabling handoff. Use disposable accounts,
synthetic data and separate processes. Keep test evidence outside the shipped program.

- For a full build, retain the build manifest alongside the matching frozen outputs. The `-PackageOnly`
  option checks the previous `build-manifest.json` against both runtime trees and executables. If the
  record is missing or the pair changed, start a fresh full build. A local build record alone cannot
  authenticate the source of a release.
- Verify both executable versions, actual loaded runtimes and UI assets against the intended build.
  Check the installation location and installer-created uninstaller files independently. File continuity
  alone cannot establish the origin of a pre-existing uninstaller or prove which modules were loaded.
- Exercise a missing or changed registration, interrupted and same-version reinstall, changed directories,
  mismatched roles, additional executable files, downgrade and removal from an older location.
  Use a separate, never-migrated synthetic pair for downgrade tests.
- Confirm rejection of a competing listener, another login, elevated processes, changed permissions,
  process exit and PID reuse. Check cancellation during final transmission and ambiguous results after save.
- Compare the native display, edited bytes and saved state. Exercise lock, switch, shutdown and expiry.
  Check for retained drafts in logs, backups and database journals. Confirm file and process handles close.
- Measure initial hashing, subsequent full inventory checks and time spent holding database locks with
  realistic payload sizes. Verify the five-second exchange and eight-second submission budgets under load.
  A deadline check cannot interrupt an outstanding synchronous filesystem operation.
