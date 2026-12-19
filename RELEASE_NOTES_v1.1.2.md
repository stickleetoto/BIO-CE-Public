<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# BIO CE v1.1.2 — Security Release Notes (draft)

v1.1.2 is a security release for 1.1.1, 1.1.0 and 1.0.0. It fixes how BIO CE applied each AI connection's read
access in three places. Nothing else changes: no new features, the same search, the same data files. Your data files
keep their format; 1.1.1, 1.1.0 and 1.0.0 still open what 1.1.2 writes.

**Who should update:** everyone. It matters most if you use Personal, if you turned "all project spaces" off for a
connection, or if you archived a space, and you have marked a memory wrong.

## What was wrong

1. **The "marked wrong" question ignored the connection's read access.** When you marked a memory wrong, BIO CE offered
   it as the one question for the next conversation to every connected AI tool, at the start of a conversation
   (`bio_memory_start`, the session-start hook), in `bio_memory_pending`, and in the message hook. It did so even when
   that connection was not allowed to read the space the memory is in: for example a Personal memory, for a connection
   that was never given Personal access; a memory in a project space, for a connection with "all project spaces" off;
   or a memory in an archived space. The question includes the memory's title and text (the MCP tools the whole text,
   the hooks the first 220 characters) and its ID. The tool's own model provider received it as part of the
   conversation. BIO CE also noted that connection as having asked about it.
2. **A memory's move history named spaces the connection may not read.** `bio_memory_history` listed the names of
   the spaces a memory had been moved from or to, including spaces hidden from that connection.
3. **The start of a conversation recalled General even for a connection not allowed to read it.** The app cannot set
   this up; it could only happen with a control file edited by hand.

Searching, listing and reading a memory by its ID already followed each connection's access, and still do.

## What 1.1.2 changes

- A connection is asked only about a memory it may read the ordinary way. BIO CE narrows the marked memories to the
  spaces that connection may read before it chooses one, so a memory it may not read is never offered, is not noted as
  asked, and does not use up the conversation's one question. If BIO CE cannot tell what a connection may read, it
  asks nothing.
- A move history names a space only when the connection may read it; otherwise it says "a space this connection can't
  read".
- The start of a conversation and the message hook recall the connection's own space (General for most) only when
  that connection may read it.
- A memory marked wrong is still left out of every connection's recall until you resolve it, as before.

## What you need to do

Install 1.1.2 over your current version. Your memories, spaces, connections and marks stay as they are; you do not need
to reconnect your AI tools.

What an AI tool already received in an earlier conversation cannot be taken back by BIO CE. If you marked a Personal
memory wrong (or one in a space a connection may not read) while that tool was connected, you can review that tool's
conversation history and its provider's data settings.

## Checked for 1.1.2

(Filled in from the candidate's release qualification run and the developer checks before release.)

## Not checked

(Filled in before release.)
