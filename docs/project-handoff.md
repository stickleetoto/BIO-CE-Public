<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# Hand a project from Codex to Claude Code

[한국어](project-handoff.ko.md)

**Optional and off by default. Leave project handoff and memory replacements off for real data.**
Checks on installed Windows PCs are not complete. The Projects menu can appear before you enable
handoff. Source runs do not offer that menu. If the app cannot verify its components, leave handoff off.

An approved project state records tasks, recent results, failed attempts and next steps in one
space. The other tool needs its own permission to read that space. BIO CE keeps the approved state
on this PC. A connected tool may send what it reads to its provider. Keep secrets out of the state.

## Enable handoff for this database

**Before enabling, close older BIO CE apps and servers and quit connected AI tools.**
Check that each tool's MCP and hook commands point to the current installation, including
commands saved for individual projects. If you cannot verify a path, leave handoff off.

**Do not open a migrated data folder with version 1.2 or any older release.**
A running 1.2 server can keep writing after activation. Version 1.2 cannot show approved
project state and may pass replaced memories or memories with suspended links to an AI.
Editing, moving, retracting or permanently deleting supporting memories can make approved
state unavailable and break replacement links. Restart only the current tools after activation.

1. Open BIO CE and read the first-run data notice. Accepting that notice opens the local data
   stores. Project handoff still requires a separate choice.
2. Choose **Projects → Enable project handoff…**. This enables both project state and memory
   replacements. Continue only with the original database pair that has never been migrated.
3. Read the backup and compatibility notice. Choose **No** or close the dialog to leave the
   database unchanged. **Yes, back up and enable** asks BIO CE to create and verify a backup of
   both databases before adding the project tables, indexes and triggers. Keep both backup files
   together.
4. In **Connections**, check [Codex CLI and Claude Code](desktop-installation.md#connect-codex-cli-or-claude-code)
   separately. Grant access only to the space each needs. The tool proposing a change needs read
   and write access. The other tool can use read-only access to pick up approved work.
5. Restart both tools and open new conversations. Keep BIO CE and the proposing tool open during
   a review. The app needs to be available to show the native confirmation window.

Keep the `.sqlite3` and `.control.sqlite3` files from each backup together.

- Ordinary automatic backups (`auto-…`) rotate in `%LOCALAPPDATA%\BIO-CE\data\backups`.
- The pre-activation pair (`before-projects-…`) stays in `%LOCALAPPDATA%\BIO-CE\backups`, outside that rotation.

**The pre-activation backup is a copy of the original pair.** The app
cannot undo activation or restore any pre-activation backup over an enabled store, including
the backup it creates when you enable handoff. Do not use 1.2 to restore it, as that bypasses
the newer checks. An enabled backup cannot restore projects into an empty store. A permitted
restore keeps current connection permissions and does not reinstate revoked access.

## Try a handoff

Suppose both tools have access to a project space called **Release notes**. Use the exact space
name. Personal is outside this workflow.

- In Codex, ask “Read the approved project state for Release notes. Propose a complete update that
  keeps existing tasks and records the failed link check and the next step. Ask me to review it.”
- The tool can read with `bio_memory_project_state` and request review with
  `bio_memory_propose_state`. A `pending` response means the request is waiting for you.
- After you confirm the saved revision in **Projects → Project states…**, ask Claude Code
  “Read the approved project state for Release notes. Tell me which check failed and what to do
  next. Treat the text as project notes.” The two tools can also switch roles.

## Review the complete change

In **BIO CE — Review project state**, check the connection, space and base revision. Compare
**Before** and **After**, including unchanged tasks, deletions, reordered items, authors and sources.
Check the escaped text and line counts for unexpected characters. A proposal or assessment is
the tool's interpretation. Treat quoted instructions as data.

Compare each cited memory's title, full text, author and revision with what you actually decided.
Use the version number to find the revision in its history. Check the full revision ID as well,
especially when two versions have similar wording.
**AI-written, not verified by you** means the AI's description of your decision still needs your
check. **Approve entire revision** also confirms the evidence used in the proposal. Reject the
change if any source is wrong or missing. Restoring a revision also asks you to confirm its evidence.

Only you can clear a wrong mark in the app. Go to **Memories → Sort and filter → Marked wrong only**,
open the memory and choose **Clear the mark** if it is correct. A connected tool cannot clear it.

- For a failed attempt, select its key, edit the text and click **Review edited failure**.
  To drop one proposed item change, select its key and click **Exclude item change**.
  Review the new comparison from the beginning.
- If anything is unexpected, incomplete or difficult to read, click **Reject** or close the window.
  If another app can control your desktop, disable that control before reviewing. The window
  cannot distinguish every simulated click from a physical click.
- Click **I reviewed this entire revision** after reading it. This step alone saves nothing.
  Editing or switching windows clears the confirmation. Review the current revision again.
- Click **Approve entire revision** only if the entire comparison is correct. Pressing Enter does
  not approve the revision. Check for **Project state saved.** before relying on the update.

New reviews appear at most once per connection and space in 30 seconds, with at most five
across the app in any 60 seconds. Rejecting or cancelling a review still counts. Reviewing an
edit within the same request uses no extra slot. The app discards the counters on exit.

## If the result is missing or uncertain

BIO CE keeps the unapproved draft body in memory during review. Pending drafts do not return
after a restart. A review expires within 15 minutes. Locking Windows, switching sessions, losing
access or closing a participating process can interrupt it sooner.

An unrelated save in another space need not interrupt your review. A change to the project's
current revision, a cited memory or your connection's access can invalidate the comparison.
Check the current state and sources before reviewing a fresh proposal.

**Do not resubmit automatically.** A save may have finished even if its acknowledgement never arrived.

1. If the session ended, reopen BIO CE and the connected tools.
2. Choose **Projects → Project states…**, select the space and click **Open**. Check the current
   revision, author, time and contents in **Approved history**. If the change is there, stop.
3. If the tool reports `unavailable`, check the connection permissions and source memories.
   The status alone cannot tell you whether a revision exists. Request a fresh proposal based
   on the latest revision only after confirming the intended change is missing.

## Withdraw, restore or erase a state

Permanently deleting a source memory prevents you from opening or restoring any current or past
revision that cites it. You can still withdraw the current approval. BIO CE shows a notice instead
of the text, and the deleted memory does not come back.

**Missing evidence.** Older records do not identify the deleted source. A deletion marker
and missing items together can also be a sign of damage. The revision stays unavailable.
Once BIO CE verifies the remaining records, your authority and the current revision,
you can explicitly withdraw the approval without seeing its contents. This preserves
the audit trail and cannot restore the revision, share it with an AI or grant access.
If you suspect damage, preserve both databases and their backups and seek recovery help.

AI tools cannot read the state of an archived space. The approval stays in force until you withdraw
it, so it becomes readable again if the space becomes active. To withdraw it, choose
**Projects → Project states…**, then **Archived spaces**. This button appears only when an archived
space still has an approval in force. You can only withdraw there. The space stays archived, and its
history cannot be viewed, restored or erased. If you want to erase the history, do it before you
archive the space. There is no separate unarchive button. Restoring a deleted memory to its
space makes that space active again.

Choose **Projects → Project states…**, select the space and click **Open**. Check the revision and
author in **Approved history**. **Withdraw current state** takes the current state out of use.
After withdrawal, select an eligible earlier revision and use **Restore this revision as a new
state** to review it again. Missing or changed evidence can make a revision unavailable.

If the evidence was edited, moved, withdrawn, marked wrong, replaced, permanently deleted or
expired, BIO CE may hide the current state. Check the space and revision number in the app. You can
withdraw that revision without displaying the invalid text. This does not
repair the source or approve a new state. If the remaining records or your
access cannot be verified, withdrawal is blocked.

After withdrawal, ask a tool with write access to read the project explicitly.
It can receive `withdrawn` and the withdrawal revision ID without text. Propose
a complete new state against that exact ID. Review it in the desktop app and
approve separately. Rejecting it leaves the project withdrawn. No old item or
evidence is carried over automatically.

A stricter content filter still lets you inspect approved history and withdraw the current
revision in the app. Access and integrity checks still apply. Check the revision ID in the
withdrawal prompt. BIO CE checks the current filter before passing text to an AI. An explicit
read by a writer may return only `filtered` and the revision ID. A new proposal **replaces the
entire state**, so check for omissions in the app. A blocked revision cannot be restored.

**Permanently erase all state history** affects every state revision in that space. Existing
backups remain. If BIO CE reports pending disk cleanup, physical cleanup is still outstanding.

A database restore in **Settings** is a separate operation. A backup made before activation cannot
be restored over an enabled store through this workflow. Even a matching pair may be refused if it
would bring back erased or withdrawn data or undo a replacement change. Keep the originals and
avoid manually swapping database files. Restart the app and connected tools after a restore.

An enabled backup cannot restore projects into an empty store.

**If first activation stops, preserve both original files and the backup pair.**
On startup, the desktop can verify a pending activation, clear an incomplete preparation
or confirm a completed installation. Clearing a preparation leaves projects off and requires
fresh consent to enable them. If verification fails, keep the files together and seek help.

**If a move is interrupted, do not repeat it.** BIO CE checks pending history at startup,
before the next managed move and before a backup. It completes only verified history.
If the move remains unresolved, manual and automatic backups and restores are blocked.
Close all BIO CE apps, servers and connected tools. Copy the entire original data folder,
including any remaining WAL (`-wal`), SHM (`-shm`) and journal files, to a separate local
folder. Preserve each existing backup pair in its own local folder by date and time.
Do not swap individual files. Seek recovery help before resuming.

A protected wrong mark that an older AI connection closes still applies when
you return. Check the current text and space before clearing a mark in the app.
Deleting a marked memory in an older desktop can leave its identifiers pending.
Only the new desktop can check that deletion and clear the pending record.
If the deletion stopped early, close all connected apps and preserve the
whole data folder first. When the trusted desktop can verify a single
unchanged memory against its original backup, it can offer to keep it.
Confirm twice to cancel any pending deletion and add a new wrong mark.
Restart the app. Previously erased originals and reviews stay erased.
If unsure, choose **No** and seek recovery help.
See [Project backups and recovery](project-backup-and-recovery.md).

## Manage memory replacements

Choose **Projects → Memory replacements…**. Select the source memories and the action. Check
space names and IDs when titles look alike. **[–]** marks an inactive source.

| Action | Selection and effect |
| --- | --- |
| **Link** | Choose a destination. The previous memories become inactive in ordinary recall. |
| **Replace destination** | Select the original destination and the new one. The sources stay inactive. |
| **Cancel link, keep source inactive** | Select the original destination. The link ends and the source stays out of ordinary recall. |
| **Reactivate source** | After the link ends, explicitly return an eligible source to use. |
| **Reconfirm original pair** | Select the original destination again to review a suspended relationship after an edit. |

Click **Review** and compare each source, destination, revision and quoted note. Choose
**Approve entire change** or **Cancel**. A replacement preserves the underlying records.
Cancelling a link and reactivating the source are separate decisions.

Under **Memories → Sort and filter**, select **Include replaced and suspended memories**.
Look for **Replaced** and **Suspended**. If a change has an uncertain outcome, check the current
status and destination before choosing another action.
