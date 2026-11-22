<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# BIO CE v0.3 Auto Memory

Status: development build `0.3.0.dev0` on branch `feat/autonomous-memory-v0.3`. Not released. What has and has not
been verified is listed in the [v0.3 report](release-v0.3-autonomous-memory-report.md).

Auto memory lets a connected AI host (Codex CLI or Claude Code) save and update the user's long-term memories on
its own while they work, and recall them in later sessions. Since v0.4.5 connecting a tool turns it on, with the
saving mode Curated, and installs the session hooks and the memory skill in the same step (design R2 D22); a tool
connected before keeps its settings until **Switch to automatic**. It can be turned off per host under Advanced.

### What changed in v0.4.5 (contract)

| | Before (v0.4.4) | Now (v0.4.5) |
|---|---|---|
| A new connection | Read only; Auto memory, hooks, and the skill each turned on separately | Auto memory + Curated + session hooks + skill, all at once; any failed step puts everything back |
| Disconnect | Removes the server entry (hooks and skill optional) | Removes everything connecting added; an unchanged settings file is put back byte for byte |
| Uninstall | Leaves the tools' settings; warns | Disconnects every tool that starts this installation first, then warns about anything left |
| `bio_memory_create` description | What it does | Also when to call it and what Curated does (stated/confirmed with high confidence → saved at once; anything else → review) |
| `bio_memory_update` description | Change types | Also when to call it, Curated behavior, deleting never automatic |
| Memory skill | v3 | v4: the Curated text adds when to save and what happens |
| Still asked every time | Retractions, conversation-capture candidates, guesses | Unchanged; Personal only when the user asks; Stop-hook saving request stays an experiment, off |
| `bio_memory_create` / `bio_memory_update` input | As above | New optional `model` (up to 128 characters): the model's own name, kept as a note. Calls without it work as before |
| `bio_memory_read` output | The revision's fields | Added: `author` (this revision) and `created_by` (the first revision). Every earlier field stays |
| `bio_memory_history` output | Each revision's fields | Added: `author` on each revision |
| `bio_memory_search` output | The revision's fields | Added: `author`, the author's name only (`codex`, `claude`, `claude_desktop`, `user_app`, `import`, `capture`, `revert`, `curation`, `unknown`). Each result's `source.metadata` leaves out `author`, `handled_by`, and `origin`: clientInfo, the model's name, and the rest are in read and history only |

### Revision authors (v0.4.5)

Every revision written by this version records who wrote its text, in its source metadata under `author`, next to
the source fields earlier versions wrote (nothing in the schema changes; v0.4.4 reads the files as before):

| `kind` | When |
|---|---|
| `ai` | An AI connection wrote it through MCP. `host` is the tool BIO CE made the connection for (`claude` = Claude Code, `codex`, `claude_desktop`, `chatgpt`). Also kept as notes: `client` (the MCP client's clientInfo name and version, as sent), `client_matches`, and `model_reported` (the `model` argument) |
| `user_app` | The user wrote or rewrote the text in the BIO CE app |
| `import` | Read from an export file; the file's origin stays in `import_source` |
| `capture` | Found in a conversation file by a capture rule; the tool stays in `host` |
| `revert` | An undo in the app: `reverted_to` names the revision whose text it put back (which keeps its own author), `undo_of` the revision it undid by retracting the memory that revision made |
| `curation` | "BIO CE (cleanup)": a text BIO CE put together from items (an approved suggestion); the items are in `origin.from` with their own authors. (dev8 wrote `multiple` with an `authors` list; still read) |
| `unknown` | No author recorded: every revision written before this version, and an item without an author that is moved or approved |

- A text that goes through the inbox, the review queue, a suggestion, or a capture card keeps its author; who moved
  or approved it is `handled_by`, and where it came from is `origin` (with that item's own `author`). A text the
  user rewrote on the way is `user_app`, and the one who wrote it before stays in `origin`.
- An approved suggestion: the text that survives keeps its author and the other items are listed in `origin.from`;
  a text BIO CE put together is `curation`.
- Old revisions are never rewritten. An old `user-entered` source is not turned into `user_app`, and an old `host`
  is not turned into an AI author: both read as `unknown`.
- clientInfo is compared with the connection's tool without case, spaces, hyphens, underscores, or other punctuation
  (`Codex-MCP Client` = `codexmcpclient`), by the words `claudecode` (Claude Code), `codex`, `claudeai` or
  `claudedesktop` (Claude desktop app), `chatgpt` or `openai`. A name that doesn't match is recorded
  (`client_matches: false`, and `client_mismatch` in the activity log), never refused. The names real clients send
  were not checked against the installed tools for this build.
- **Trust.** The author's tool is what BIO CE set when it made the connection, which is more reliable than a model's
  own report, but it is not proof of identity: another program on this PC that has a connection's settings can write
  as that connection. clientInfo and `model` are what the client and the model say about themselves; recording and
  comparing them does not remove that limit.

## How it works

```mermaid
flowchart LR
    User((User)) -- conversation --> Host[Codex CLI / Claude Code<br>host model decides]
    Host -- SessionStart / UserPromptSubmit hook --> Hook[BIO-CE-MCP.exe hook]
    Hook -- policy + related memories as context --> Host
    Host -- MCP stdio + connection token --> Server[BIO-CE-MCP.exe mcp-stdio]
    Server -- grant check on every call --> Control[(control.sqlite3<br>grants · audit · review queue)]
    Server -- policy-checked write --> DB[(memories.sqlite3)]
    App[BIO CE desktop] -- modes, review, revoke --> Control
    App --> DB
```

1. **The host's own model decides** what is worth remembering. BIO CE makes no model call of its own and needs no
   API key. The policy it should follow reaches the model three ways: the MCP server's instructions, each tool's
   description, and (with hooks installed) the session-start context.
2. **BIO CE's server enforces** what a model cannot be trusted to follow. Every write goes through
   `bio_ce.memory_policy`, deterministically:

   | Proposal | Result |
   |---|---|
   | Contains a password, token, API/AWS/GitHub/Slack key, private key, JWT, connection string with password, resident registration number, or high-entropy token | **Refused**; the text is not stored anywhere, not even in the audit log |
   | `evidence` is `external_content` or `tool_output` | **Refused**: only what the user stated or confirmed may be stored |
   | Contains instructions aimed at an AI ("ignore previous instructions", "system prompt", "from now on you must…", Korean equivalents) | **Refused** |
   | `confidence` is `low`, a greeting/trivial text, or a question | **Refused** |
   | Same as an existing memory (normalized similarity ≥ 0.82) | **Not stored**: returns `duplicate` with the existing memory |
   | `confidence` medium, `evidence` inferred, mentions credentials, or a `correction` without a target memory | **Review queue** |
   | Update with `change_type: conflict`, or not high-confidence and user-stated | **Review queue**; nothing is overwritten |
   | Update with a stale `expected_revision_id` | **Conflict**; re-read and retry |
   | Any retraction | **Review queue**; automatic retraction is disabled |
   | More than 30 changes per hour on one connection | **Paused** for that connection |
   | Otherwise: user-stated, high-confidence, lasting fact | **Stored**, with host, connection, category, confidence, evidence and reason kept in the revision's source metadata |

3. **The user stays in control** on the Connections page: per-host access mode, session hooks, review queue
   (approve, edit and approve, reject), recent AI activity, and **Pause all AI access**.

## MCP tools

| Tool | Mode needed | Notes |
|---|---|---|
| `bio_memory_search` | Read only or Auto memory | Unchanged from v0.2; v0.4.5 adds each result's `author` (name only) |
| `bio_memory_read` | Read only or Auto memory | Unchanged from v0.2; v0.4.5 adds `author` and `created_by` |
| `bio_memory_history` | Read only or Auto memory | Revisions of a current memory, oldest first; v0.4.5 adds each one's `author` |
| `bio_memory_create` | Auto memory | `title`, `content`, `category`, `confidence`, `evidence`, `reason`; optional `model` (v0.4.5) |
| `bio_memory_update` | Auto memory | Revision-checked (`expected_revision_id`); `change_type` = `correction`, `refinement`, or `conflict`; optional `model` (v0.4.5) |
| `bio_memory_retract` | Auto memory | Only files a request for the user; retraction is still not secure erasure |
| `bio_memory_pending` | Read only or Auto memory | v0.4.5: at most one item per conversation (the current `topic` first): a memory the user marked wrong, to ask the user about once |
| `bio_memory_resolve_flag` | Auto memory | v0.4.5: after asking the user about a memory they marked wrong: `kept` (it is right), `fixed` (the correction, saved through the policy as a new revision), or `retract` (files the retraction request) |

### The "wrong" mark (v0.4.5)

The user can mark a memory wrong in the app. Its text is not touched. From that moment no connection recalls it:
search and the session hooks leave it out; `bio_memory_read` still returns it, with `flags: ["wrong"]`. The next
conversation's AI is given one question about it (`bio_memory_pending`, or the session-start hook for Claude Code
and Codex). The mark ends only when it is resolved: `bio_memory_resolve_flag` with `kept`, `fixed`, or `retract`
(the mark closes when the retraction is applied), or the user clearing it in the app. A new revision does not end it,
and `bio_memory_update` refuses a marked memory until the user was asked. Who closed it is recorded. At most one such
question per conversation. The Claude desktop app has no hooks: the question comes only when its AI calls
`bio_memory_pending`. Marks are in a backup's copy of the connection file; a restore does not bring them back.

Categories: `preference`, `decision`, `project_goal`, `work_context`, `correction`, `recurring_fact`.
Evidence: `user_stated`, `user_confirmed`, `inferred`, `external_content`, `tool_output`.

## Permissions and authentication

- **Modes** per connection: **Read only** (default), **Auto memory**, **Paused** (no reads or writes). Disconnect
  revokes the connection.
- **Server-side enforcement.** When the desktop app connects a host, it creates a connection ID and a random token.
  The host entry starts the server with `--connection <id>` and the token in `BIO_CE_CONNECTION_TOKEN`; only the
  token's SHA-256 is stored in `control.sqlite3`. The server authenticates at startup and **re-reads the grant on
  every tool call**, so a mode change, pause, or revocation applies to sessions that are already running.
- **Scope binding.** Each connection is bound to one project and namespace when it is created. The server and the
  hooks take the scope from the authenticated grant, tools accept calls that omit `project`/`namespace`, and any
  other scope is refused. A scope string is never used as authentication.
- **v0.2 entries** (no connection ID) keep working read-only and cannot write. The app labels them and offers
  **Reconnect**.
- **Host approvals.** Turning Auto memory on also lets the host run BIO CE's six tools without a prompt each time
  (Codex: `approval_mode = "approve"` for `mcp_servers.bio-ce.tools.<tool>`; Claude Code: `permissions.allow` entries
  `mcp__bio-ce__<tool>`). Only BIO CE's tools are affected; the file is backed up first; switching to Read only or
  Paused, or disconnecting, removes them.
- **Trust boundary.** The token sits in the host's user configuration. Any program running as the same Windows user
  can read it, and can read the SQLite files directly. These controls govern what an AI host does through BIO CE's
  tools; they are not a defense against local malware.
- **Concurrent writers.** Every write is one `BEGIN IMMEDIATE` SQLite transaction with a revision check. Two agents
  updating the same memory cannot both win: one gets `conflict`. A writer killed mid-stream leaves a consistent
  database.

## Host integration (Phase 3)

| Capability | Codex CLI 0.162 | Claude Code 2.1.306 |
|---|---|---|
| MCP server with token | `codex mcp add --env` | `claude mcp add --scope user -e` |
| Session-start context (policy + related memories) | `SessionStart` hook in `hooks.json` | `SessionStart` hook in `settings.json` (exec form) |
| Per-prompt recall | `UserPromptSubmit` hook | `UserPromptSubmit` hook |
| Hook trust | Each new or changed hook must be approved once with `/hooks` | No separate trust step |
| How the model reaches BIO tools | Function-tool models: an `mcp__bio_ce` namespace. Catalog models run in **code mode**, which shows the model neither BIO CE's tools nor its server instructions (see below) | Deferred behind `ToolSearch` (the model loads them on demand) |
| First-turn tool availability | Optional servers get `mcp_optional_startup_grace_ms` (default 1000 ms). Measured server `initialize` reply: see [Codex support](codex-support.md) | Not observed |
| Auto memory in practice | **Limited** (shown as such in the app) | **Available** (verified with a real model) |

**Connected is not the same as Auto memory available.** The Connections page shows each host's connection state
and, separately, whether its model can actually use Auto memory. Claude Code is *Available*: a real-model run saved,
deduplicated, corrected, and recalled memories. Codex CLI is *Limited*: BIO CE's server starts, lists its tools, and
executes calls, but Codex's code-mode models are not told the tools exist (an open Codex issue). Turning on Auto
memory for Codex shows this before asking for consent. Details: [Codex support](codex-support.md).

**What the hooks do.** At session start they add the BIO CE memory policy (Auto memory only), a short description
of the connection, and up to ten memories related to the working folder or most recent ones. With each prompt
they add up to three memories that share words with it, and in Auto memory mode a one-line reminder of the policy.
Context is capped at 3,500 and 1,500 characters, which bounds the extra tokens the host's model processes.
**The prompt is used only for that lookup. It is never stored, logged, or sent anywhere.** Hooks never write
memories, print nothing when the connection is paused, revoked, or misconfigured, and never block the prompt.
They record only counts: each hook that adds context appends one line to `runtime\hooks\<date>.jsonl` in the data
folder with the time, the connection, the event, a hash of the session ID (never the ID itself), and how many
memories it added. The MCP server likewise counts its search and read calls in its record. The app adds these up
once a day for Settings → Measurements ("recalls per session") and then deletes the files. If a count can't be
written, the hook still answers exactly as it would have.

**Without hooks** (not installed, or not trusted in Codex), BIO CE still works through MCP, but nothing reminds
the model at session start. Whether it searches or saves then depends entirely on the model reading the tool
descriptions. Automatic recall at session start and per prompt is **not** available without hooks.

**Not done by the hooks.** The hooks never read the host's transcript files (`transcript_path` is ignored), never
store raw conversation text, and make no model calls. Reading conversation files is a separate feature, off by
default, with its own consent per host (v0.4.5, [Conversation capture](conversation-capture.md)).

## Cost boundary

BIO CE adds no paid API calls. Hook context and tool results become part of the host's normal model requests, so
they add some input tokens to the user's existing Codex or Claude usage. The per-hook character caps above keep
that bounded.

## Spaces, saving modes, and the inbox (v0.4.2)

**Spaces.** General holds every memory you had before. A project space keeps one project's memories apart; create
one in **Settings → Spaces** and link the project's folder. BIO CE stores only a fingerprint (SHA-256) of the
normalized folder path and the folder's name. Every MCP tool takes an optional `space` (a space name, its id, or its
slug). Without it, or when a name matches no space or more than one, BIO CE uses General and says so in the result
(`space_resolution: "fallback_general"` with the reason). A space the connection may not use is refused, never
redirected to General. Each host card has **Use General only / Use all project spaces**. The session hooks use the
space of the deepest linked folder above the working folder and say which one; two spaces on the same folder mean
General.

**Saving modes.** Each host card has **Saving: Curated** (the default, the v0.4.1 behaviour) or **Collect**, which
you confirm when you switch. In Collect mode every new memory from that host goes to the space's inbox:

- what you stated or confirmed, the host's guesses (`evidence: "inferred"`, shown as a guess), and, when you ask it
  to remember a file or page, a summary of at most 2,000 characters (`evidence: "external_content"`; you can lower
  the limit in **Settings → Inbox**, not raise it);
- never tool output, secrets, or instructions aimed at an AI assistant;
- updates to inbox items apply at once; changes to curated memories wait for your review; retracting an inbox item
  proposes discarding it.

Every write is checked in a fixed order: secrets, then instructions, then size (file text only), then paths. Your
profile folder becomes `%USERPROFILE%`, other users' profile folders lose their user name, and any other absolute
or network path sends the write to your review queue.

**The inbox.** `bio_memory_search` leaves the inbox out unless `include_inbox` is true; inbox results come after
curated ones with `stage: "inbox"`. Hooks never use the inbox. On **Memories → Inbox** you move an item to your
memories (BIO CE offers to update a similar memory instead of adding a copy) or discard it. Items unused for 30 days
are proposed for discarding and discarded 7 days later unless you keep them; change both periods in **Settings →
Inbox**. A discard removes the item from BIO CE's files as far as the app can: freed space in the database and its
log is overwritten. BIO CE cannot guarantee erasure from the drive itself (SSD wear leveling, the Windows page file,
file system journals), and backups made earlier still contain the item.

**Memory skill v2.** The skill BIO CE installs follows the host's saving mode. Switching modes rewrites the skill
BIO CE installed; if you edited it, BIO CE asks first.

## Data

| File | Contents |
|---|---|
| `%LOCALAPPDATA%\BIO-CE\data\memories.sqlite3` | Memories (schema v1, unchanged from v0.2) |
| `%LOCALAPPDATA%\BIO-CE\data\control.sqlite3` | Connection grants (token hashes), AI write audit log, review queue |
| `%LOCALAPPDATA%\BIO-CE\connections\backups` | Copies of host settings taken before every change |

Backups made in **Settings** are two files: `X.sqlite3` (the memories, in the same format as before, so
earlier BIO CE versions can still restore it) and `X.control.sqlite3` (a copy of `control.sqlite3` with a
check value that ties it to the memory file). Keep the two files together and private, and don't share them:
the second one contains connection records and the activity log. A restore never brings back connections,
permissions, the activity log, or app settings; those stay as they are now. Project spaces and folder links come back from
the second file. If it is missing or doesn't match, only the memories are restored.
