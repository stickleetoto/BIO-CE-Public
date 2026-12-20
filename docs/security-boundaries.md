<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# Security Boundaries

## Guarantees implemented

- A connected server binds a local database and checks its connection on startup and on each
  tool call. A project or namespace selects a scope within the connection's grants. An unscoped
  search ranks readable project spaces and General together where permitted. Personal requires
  an explicit request and permission. A scoped search returns results only from the selected space.
  See [known limitations](known-limitations.md) for the effect of shared index statistics on ranking.
- A desktop connection uses a random token. The control database stores its SHA-256 digest.
  New connections normally start in **Auto memory**. If built-in approval setup fails, check for
  **Read only** on the card. **Paused** suspends access. Disconnecting or replacing a token
  blocks the old credential on the next call. Legacy servers without a connection are read-only.
- Read operations include search, read, history and listing. Memory changes such as create,
  update, move and retract require Auto memory and the necessary access.
  Writes pass BIO CE's memory policy (secrets, document- or tool-sourced content, and injected instructions are
  refused) and run in one revision-checked `BEGIN IMMEDIATE` transaction each. Only what the user stated or
  confirmed is stored; anything else, and a conflict the AI cannot settle, is refused with what to do next. An AI
  retraction happens at once and can be undone by the user; a connection that retracts or changes others' memories
  too fast is stopped until the user releases it. AI writes and refusals are recorded in a local activity log.
- Reads use a separate SQLite `mode=ro` connection.
- Retractions append a tombstone, leave the active FTS view, and block current and historical API reads.
- A selected search/read snapshot is revalidated in a fresh SQLite transaction before results return. A revision change or retraction observed at that final check causes a fail-closed retry error.
- The stdio adapter does not start an HTTP server or network listener. MCP frames use stdout; storage diagnostics are generic and go to logging.

## Limits

Scope strings never authenticate anyone. Connection tokens live in plain text in the host's user configuration, so they protect against an AI host doing more through BIO CE's tools than the user allowed, not against other programs running as the same Windows user. Security against other local processes depends on Windows account permissions, process isolation, and filesystem ACLs. The memory policy's secret and injection checks are heuristics, and the host model's own judgment comes first.

The freshness check defines a read's linearization point at the first SELECT of its final validation transaction. A write committed before that point is observed and blocks the read. A write committed after it is ordered after the read, even if response delivery occurs later. Strict real-time revocation at tombstone commit is not promised.

Retraction is not secure erasure: historical rows remain in SQLite and can be inspected by a process with direct database access. BIO CE stores memories and backups without encryption at rest. Protect them with your Windows account and file permissions.

BIO CE does not read host conversation files or call a model. A connected client may send
retrieved memories to its model provider. Memories enter through imports or requests from a tool
in Auto memory mode. See [Auto Memory](auto-memory.md) and [desktop security](desktop-security.md).
Manual connection snippets include the token. Clipboard history or sync can retain it after copying.

## Verification boundary

Unit and SDK subprocess tests validate the listed behavior against synthetic databases. They are not a penetration test, deployment assessment, or Windows 10 run. A short real-model check is described in the [real-model evaluation](real-model-memory-evaluation.md). Report vulnerabilities as described in the [security policy](../SECURITY.md). See the dated [public release-gate audit snapshot](audit/public-release-gates.md), and check GitHub directly for live repository state. The [CE-7 qualification report](audit/CE-7-report.md) is a historical snapshot and does not describe the current GitHub state.
