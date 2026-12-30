<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# Changelog

[Download BIO CE](https://github.com/stickleetoto/BIO-CE-Public/releases/latest) · [Install and update](docs/desktop-installation.md) · [Security policy](SECURITY.md)

## [1.3.0](RELEASE_NOTES_v1.3.0.md) (withdrawn)

The installer is no longer available. The current release is 1.2.0.

See the [Korean release notes](RELEASE_NOTES_v1.3.0.ko.md) and the
[upgrade and recovery limits](docs/known-limitations.md#v13-130) before updating.

- After interrupted activation, the desktop can check some writes from an older server
  against the original databases and backup pair. Unexplained changes still block access.
- If an older app stopped during permanent deletion, a trusted desktop may offer to keep
  one unchanged memory and mark the current revision wrong. Previously erased text stays erased.

### Changes with project features off

- A wrong mark follows the memory through edits, moves, undo and restoration after reversible deletion.
  Only you can clear it in **Memories**. An AI cannot update or retract a marked memory.
  `bio_memory_resolve_flag` returns `user_action_required` for a permitted suggestion and saves nothing.
- BIO CE tracks questions by mark across conversations. A lost or rotated hook record can cause a repeat.
  Search, ordinary recall, text exports and **Copy my context** omit marked memories. If the marks cannot
  be checked, the affected operation can stop. A database backup can still contain the text.
- With read permission, a tool can inspect a marked memory by ID. `bio_memory_read` and `bio_memory_history`
  report `flags: ["wrong"]`, `flagged_revision_id` and `current_evidence: false`, including for past revisions.
- `bio_memory_start` returns empty space descriptions. Startup hooks and server instructions omit them.
  Use `bio_space_list` to read descriptions.
- An `already_exists` reply can omit the ID of a marked or unverified match. A `similar` notice can
  disappear when a match changes. The new memory was saved in the latter case.
- A hook can recheck a concurrent change once and withhold context if it cannot verify the result.
  The connection card counts interrupted recalls when BIO CE can record them.
- A change during file selection can interrupt an export, even when the selected memories are
  unchanged. Check the selected spaces and their contents again before retrying.
- If a read returns `Memory changed during the request; retry.`, repeat the read after activity settles.
  If a write returns `The change may have been saved. Do not repeat it.`, check the current revision
  and history in BIO CE first. The reply can include the saved revision ID.

### Project handoff and recovery

- The installed desktop can show **Projects** before you enable handoff. Handoff and memory replacements
  are off by default. Leave them off for live data. A [project proposal](docs/project-handoff.md) requires
  a separate review in the desktop app.
- You can withdraw an approved state after its evidence was permanently deleted. BIO CE shows a notice
  instead of the text and restores nothing.
  A deletion marker and missing items can also mean data damage. The affected revision stays unavailable.
  Only an explicit owner withdrawal can use this exception. It preserves the audit trail and grants no access.
- You can withdraw an approval in an archived space under **Projects → Project states… → Archived spaces**.
  The space stays archived.
- On startup, the desktop checks an interrupted activation against the original files and backup pair.
  It can clear a verified preparation or acknowledge a completed installation. It never installs
  project tables on restart. An unresolved move can block backups and restores.
  If you see `Could not verify project data.`, close BIO CE and connected tools. Preserve the entire
  data folder, including any remaining WAL and SHM files, and keep each backup pair separate.
  Do not open a migrated folder with version 1.2 or earlier. See [Project recovery](docs/project-backup-and-recovery.md).

## [1.2.0](RELEASE_NOTES_v1.2.0.md)

- Connect additional local stdio MCP clients, replace a lost connection token or disconnect a tool.
- Search across readable project spaces and General together, or name a space to keep results there.
  Personal requires an explicit choice and permission.
- Includes the 1.1.2 access fixes. The database format is unchanged.

## [1.1.2](RELEASE_NOTES_v1.1.2.md)

Restricted which memories, questions, folder suggestions and move history each connection can see.
Paused writes are refused before project lookup.

## [1.1.1](RELEASE_NOTES_v1.1.1.md)

Fixed a recovery issue that could prevent BIO CE from opening a healthy data file after two interruptions.

## [1.1.0](RELEASE_NOTES_v1.1.0.md)

Added context for tools without session hooks, memory age information and more compact replies.

## [1.0.0](RELEASE_NOTES_v1.0.0.md)

First stable release, following the 0.5.0 release candidates.

See [all releases](https://github.com/stickleetoto/BIO-CE-Public/releases) for older previews.
