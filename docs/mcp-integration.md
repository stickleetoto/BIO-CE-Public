<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# MCP Integration

BIO CE uses the official Python MCP SDK and stdio transport. The server opens an existing SQLite
database for reading. A desktop connection's grant determines its scope and whether it can use
spaces. A server without a connection (v0.2 entries and the synthetic demo) takes its fixed
scope from `--project` and `--namespace`.

**Ordinary memory requests work with the desktop app closed.** Codex and Claude Code start BIO CE's MCP server
(`BIO-CE-MCP.exe mcp-stdio`) themselves; it opens the database directly. You can close the BIO CE app: connected AI
tools keep using your memories.

**Server lifetime (0.4.1).** A server ends when its host closes stdin or when the process that started it ends.
Hosts that keep one server per conversation open, such as the Codex desktop app, do not start a new server if it
ends on its own, so an idle server is not ended (`BIO_CE_MCP_IDLE_SECONDS` can set a limit; the default `0` means
none). Instead, after 60 seconds without a request (`BIO_CE_MCP_RELEASE_SECONDS`) it closes its database
connections and folds the write-ahead log back into the database file, so it does not block a restore or an
upgrade; the next request opens them again. A request in progress always finishes first.

## Exposed tools

| Tool | Inputs | Output |
|---|---|---|
| bio_memory_search | lexical query, limit 1–50, optional project/namespace | scoped current hits with memory ID, revision ID, rank, score, preview, source metadata, and time fields |
| bio_memory_read | memory ID, optional revision ID, optional project/namespace | one active current or selected historical revision with ID, revision number, content, provenance, and time fields |
| bio_memory_history | memory ID, optional project/namespace | every revision of a current memory |
| bio_memory_create / _update / _retract (v0.3) | see [Auto memory](auto-memory.md), optional project/namespace | Policy-checked writes require Auto memory mode. An accepted retraction hides the memory immediately and keeps its history. |
| `bio_memory_project_state` | `space` | Reads the approved state of the specified space with read access. A writer may receive only a filtered or withdrawn revision ID. |
| `bio_memory_propose_state` | `space`, complete JSON string `payload`, `base_revision` (null for the first proposal) | Requests desktop review with read and write access. A `pending` response means the request is awaiting review. |

The two project tools require an installed build with [project handoff](project-handoff.md) enabled.
Handoff is off by default. Leave it off for real data in 1.3.0. Specify an exact shared space.
Keep the desktop app open for review. A proposal cannot save a state on its own. Only your
approval in the desktop app can do that. After withdrawal, use the exact withdrawal revision ID
as the base for a new complete proposal.

For a fixed-scope server, `project` and `namespace` are optional on the memory tools that accept them.
When a client passes them, they must match the bound scope exactly. A mismatch is refused with a
message that names the bound scope. v0.2 clients that always send both values keep working.

Without a desktop connection the server refuses every write and does not expose the project tools. Tool errors fail closed on scope mismatch, invalid identifiers, missing/retracted memories, and stale reads. Storage failures return generic tool errors. Logs do not include query text, memory contents, or credential values.

## Scope trust boundary

A scope string never grants access by itself. The server authenticates the token and uses the
connection's grant in `control.sqlite3`. If the host configuration asks for a different
`--project`/`--namespace`, the server refuses to start and the session hooks return nothing.
Connections that support spaces also need permission for the requested space. A fixed-scope
server cannot find, read, change or retract memories outside its scope
(`tests/integration/test_mcp_scope_binding.py`). Control databases created before scope binding
(schema v1) are upgraded in place with the original default scope.

For servers without a connection, the scope is trusted only as local startup configuration. None of this is a defense against another program running as the same Windows user, which can open the SQLite files directly.

## Local SDK-client proof

tests/integration/test_mcp_stdio.py starts the actual package server process over stdio, uses the official SDK Client, discovers tools, searches the synthetic on-disk CE database, reads the returned ID, checks revision equality, rejects mismatched scopes and IDs, checks retraction blocking, verifies a clean stderr marker check, then starts a second server/client session after the first exits. This is synthetic SDK-client integration, not a model-issued call through Codex CLI or Claude Code.
