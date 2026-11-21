<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# Finding memory candidates in conversations (v0.4.5, off by default)

From v0.4.5, BIO CE can look for sentences worth remembering in the conversation files that **Codex** and **Claude
Code** keep on this PC. It is **off** unless you turn it on, separately for each tool, on its card in
**Connections → Capture**. While it is off, BIO CE does not read those files at all, as in earlier versions.

Nothing found becomes a memory by itself: each sentence waits as a candidate in **Memories → Suggestions → Found in
conversations** until you choose **Already there**, **Update this memory**, or **Save as new**.

## What it reads

- **What you typed**, from the conversation files of the tool you turned it on for (Claude Code:
  `<CLAUDE_CONFIG_DIR or %USERPROFILE%\.claude>\projects`; Codex: `<CODEX_HOME or %USERPROFILE%\.codex>\sessions`).
  Tool output, pasted blocks, reminders, the tools' own notices, sub-agents, and Codex threads that are not yours
  are not used.
- **Excluded folders** (Settings → Capture): a conversation held in a folder you excluded, or below it, is not
  used. Only the folder's name and a hash of its path are kept, not the path.
- **The AI's answers are not used**, with one exception: when you pick or agree briefly ("2", "1번", "ok"), the
  matching proposal from the AI's answer just before (at most 300 characters) is taken, cleaned strictly. Taking a
  plain "ok" as agreement to a proposal (R9b) is off unless turned on separately.
- **Where it starts:** "only from now on" (the default: nothing said before you turned it on is read), or "include
  the last 30 days". Older candidates come up 10 a day like the others and go after 14 days.
- It runs only while the BIO CE app is open: 5 seconds after it opens, then every 10 minutes, and when you press
  **Read now**. **Pause** (1 hour, today, or until you resume) applies to every tool, and what is said during a
  pause is never read.
- **Candidates wait for the conversation to stop.** One found in a conversation still going shows in Suggestions
  once the tool has not written that conversation for 15 minutes, up to 10 a day (at most 3 of them from short
  replies). Saying something again on the same topic replaces nothing: "I like ramen", then "I don't like
  tonkotsu" are both kept. Only when the earlier sentence is wholly part of the later one (the same words in the
  same order, no "not" on one side only) does the later one take its place. Candidates on the same topic share one
  card that shows each of them in full; you choose the one to save, and the others wait as the next card.
  Each card says how many days are left before its candidate is erased. The 14 days also run while capture is
  off: the app checks once a day and whenever it opens.

## What it keeps

- Candidates: the sentence, the rule that found it, and where it was said (tool, session, time), in BIO CE's
  `control.sqlite3`. **Conversations are not copied.** A decided candidate (approved, already there, discarded, or
  expired after 14 days) keeps no text; an approved one's sentence goes into the memory's source details.
- For each conversation file: how far it was read (a byte position and a hash of its first 4 KB), never text.
- For a message of 40 characters or more: its signature (a keyed hash), the tool, session, time and length, for 14
  days, never its text. A message typed again in another session becomes a candidate ("you keep telling the AI
  this"); 200 characters or more typed again in the other tool is counted as moved by hand (a number). "Again"
  means the same text once punctuation, extra spaces and letter case are left out (Unicode NFC); a message edited
  even a little is a different one.
- Counts of what was dropped (for example "2 sentences with a token"), never the sentences.
- Backups made by v0.4.5 contain no candidate.

## What it never does

- Send anything over the internet, or call an AI model. The rules run on this PC.
- Show a candidate to any AI tool before you approve it (search, read, and the session hooks never see them).
- Change or delete the tools' own conversation files. BIO CE cannot delete them; delete them in the tool if needed.

## Secrets and paths

Before anything is kept, in memory: a sentence with something that looks like a password, key, or token, an
account or card number, or a credential in an address is dropped whole; your profile folder becomes
`%USERPROFILE%`; a sentence that still names a folder is marked and approved one by one; an instruction aimed at an
AI is marked and saved only after you edit it. These checks follow patterns and can miss a form they don't know,
so look once more when you approve. When you approve, BIO CE's memory policy checks the text again.

## Turning it off

- **Turn off**: stops reading; candidates and positions stay. Turning on again skips what was said while off.
- **Turn off and clear**: also removes the candidates you haven't decided and the positions; turning on again asks
  for consent again. Memories you approved stay.

## Limits

- The rules catch plain statements ("다크 모드는 별로야", "we decided to use SQLite"); they miss what is only
  implied, and they don't polish sentences (edit them on the card).
- The conversation file formats are the tools' own and undocumented; a file BIO CE can't read is reported as an
  unknown format and skipped.
- See also [Known limitations](known-limitations.md).

## The tests behind these promises

| Promise | Test |
|---|---|
| Off unless turned on; nothing is read before consent; a pause is never read | `tests/integration/test_capture_collector.py`, `test_capture_switches.py`, `test_capture_connections_ui.py` |
| Only what you typed: no tool output, pasted blocks, notices, sub-agents, or other threads | `tests/integration/test_capture_c0_records.py`, `test_capture_c1_sources.py` (marker sentences) |
| The AI's text only for a short pick or agreement, cleaned strictly | `tests/unit/test_capture_c3_rules.py`, `tests/unit/test_capture_sanitize.py` |
| Conversations are not copied; positions hold no text; decided candidates keep no text | `test_capture_collector.py`, `test_capture_candidates.py` (byte search) |
| Secrets dropped whole before anything is kept | `tests/unit/test_capture_sanitize.py` |
| No candidate in backups; the memories file untouched until you approve | `test_capture_candidates.py`, `test_capture_collector.py` |
| The tools' files are never changed | `test_capture_c1_sources.py`, `test_capture_c0_records.py` |
| Approved once, also side by side or after a crash | `test_capture_candidates.py` |
| No AI tool sees a candidate before you approve it | `tests/integration/test_capture_not_visible_to_ai.py` |
| A candidate waits until its conversation is quiet 15 minutes; text gone after 14 days, capture off too | `tests/integration/test_capture_upkeep.py`, `test_capture_connections_ui.py` (daily maintenance) |
| Said again on the same topic: both kept, one card shows both with their days left, you choose | `tests/integration/test_capture_restated_kept.py`, `test_capture_grouped_ui.py` |
| A backup restored and the files read again: no candidate twice | `tests/integration/test_capture_restore_reread.py` |
