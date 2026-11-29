<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# Finding memory candidates in conversations (v0.4.5 only; removed in v0.5)

v0.4.5 could look for sentences worth remembering in the conversation files that Codex and Claude Code keep on this
PC, when you turned it on for a tool. **v0.5 removed this feature.** BIO CE v0.5 does not read conversation files
in any setting; memories come only from what you save in the app and from what a connected AI tool saves under the
memory policy ([Auto Memory](auto-memory.md)).

What v0.4.5 left behind:

- **Candidates** still waiting stay in `control.sqlite3`. Their text is erased 14 days after they were found, as
  before. The one-time migration in the app exports them with everything else an older version left, then turns
  them into memories or puts them away, as you choose.
- **Excluded folders and capture settings** are no longer read. They stay in the file, so going back to v0.4.5 still
  finds them.
- **Settings → Measurements** keeps the counts of "Copy my context"; the capture counts are no longer added to.

The v0.4.5 description of what capture read, kept and never did is in that version's release notes and in this
file's history.
