<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# BIO CE v1.1.2 — Security patch candidate

This patch corrects how BIO CE applies connection permissions. It adds no features and changes
neither the database schema nor the search algorithm.

**Who should update:** everyone. It matters most if you use Personal, if you turned "all project spaces" off for a
connection, or if you archived a space, and you have marked a memory wrong.

## What was wrong

1. **The "marked wrong" question ignored the connection's read access.** When you marked a memory wrong, BIO CE offered
   it as the one question for the next conversation to every connected AI tool, at the start of a conversation
   (`bio_memory_start`, the session-start hook), in `bio_memory_pending`, and in the message hook. It did so even when
   that connection was not allowed to read the space the memory is in: for example a Personal memory, for a connection
   that was never given Personal access; a memory in a project space, for a connection with "all project spaces" off;
   or a memory in an archived space. The question includes the memory's title and text (the MCP tools the whole text,
   the hooks the first 220 characters) and its ID. Depending on the host, these details could reach its
   model provider. BIO CE also noted that connection as having asked about it.
2. **A memory's move history showed moves from or to spaces the connection may not read**, with those spaces' names.
3. **The start of a conversation recalled General even for a connection not allowed to read it.** The app cannot set
   this up; it could only happen with a control file edited by hand.
4. **Some answers told a connection about spaces it may not read.** Resolving a mark (`bio_memory_resolve_flag`) on a
   memory in such a space named that space; a space name that matched nothing suggested such spaces' names; creating a
   space named or listed similar ones among them; and naming such a space (by its name, id or project value) was
   refused differently from a space that does not exist, which showed that it exists (and, through the project value,
   its name).

A paused write or a folder hint could also reveal whether a project existed.

## What 1.1.2 changes

- A connection is asked only about a memory it may read the ordinary way. BIO CE narrows the marked memories to the
  spaces that connection may read before it chooses one, so a memory it may not read is never offered, is not noted as
  asked, and does not use up the conversation's one question. If BIO CE cannot tell what a connection may read, it
  asks nothing.
- A move history lists a move only when the connection may read both spaces; any other move is left out entirely.
- The start of a conversation and the message hook recall the connection's own space (General for most) only when
  that connection may read it.
- Active connections get the same lookup refusal for an unreadable project and an unknown project.
  Suggestions include only readable spaces. A mark outside the connection's scope is treated as absent.
  The built-in General and Personal spaces retain their own access messages.
- Paused connections receive a pause notice before a write looks up a project. These requests cannot
  change memories or fall back to General.
- Session start considers only readable project links. With no visible link, it gives the same General
  guidance as an unlinked folder. Hidden links cannot make a visible folder choice ambiguous.
- A memory marked wrong is still left out of every connection's recall until you resolve it, as before.

## Known limitations

- Creating a space with a name or alias already used by a hidden project returns `name_unavailable`.
  This reveals that the requested name is taken. See [Known limitations](docs/known-limitations.md).

## What you can do

What an AI tool already received in an earlier conversation cannot be taken back by BIO CE. If you marked a Personal
memory wrong (or one in a space a connection may not read) while that tool was connected, you can review that tool's
conversation history and its provider's data settings.

## Checked for 1.1.2

On a developer PC, sandboxed source tests with synthetic data checked structured refusals for name
collisions, paused writes, and session guidance for both visible and hidden folder links. The checks
included the general non-UI suite, time-sensitive tests and data-safety tests on SQLite 3.49.1.
These are developer checks. Final build qualification and independent review are separate.

## Still to verify

The final source needs an independent security review. Desktop screens, exports, packaged behavior,
installer upgrades and rollback, and release qualification on a clean Windows runner remain open.
