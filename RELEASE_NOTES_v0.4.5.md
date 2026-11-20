<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# BIO CE v0.4.5 — Release Notes (draft, not released)

**Status: draft.** v0.4.5 is in development. Development builds (0.4.5-devN) are for the owner's own tests and are
not published. This file is filled in before a candidate is built.

## A changed promise first

v0.3 said BIO CE never reads your AI tools' conversations. From v0.4.5 it **can**, for Codex and Claude Code,
**only if you turn it on** for that tool (Connections → Capture; off by default, also after an upgrade). With it off,
nothing changes. What it reads, keeps, and never does: [Conversation capture](docs/conversation-capture.md).

## Added

- **Capture** (Connections, per tool, off by default): finds sentences worth remembering in what you typed, and in
  the AI's proposal you picked or agreed to briefly; they wait as candidates for you to decide. Pause, Read now,
  Turn off and clear.
- **Copy my context** (memory screen and dashboard): a short list of your approved memories to paste into a web AI
  chat. Choose spaces and a length (short, normal, everything); the preview shows exactly what is copied, and the
  dialog says how many memories were left out (length, validity, or a password, token, or key in them).
- **Found in conversations** (Suggestions tab): a card for each sentence found in a conversation that may be worth
  keeping, with the memories most like it. Buttons: **Already there · Update this memory · Save as new**. The most
  similar memory is shown open when it is close; the others are folded. Each choice waits 8 seconds with Undo.
- A memory saved from a card records who judged it (you, or BIO CE's quick check).

## Changed

- The memory screen opens faster with many memories (a list index; the database keeps its version).
- Search finds more Korean words in their other forms (stems), and Korean text written in decomposed form.
- Imported text: line breaks and tabs are kept; other control characters become blanks, and the preview says how many.

## Fixed

- A memory moved to another space no longer leaves its kept inbox item behind when it is deleted or forgotten (V4).
- **Forget completely** of a deleted memory now says how many kept inbox items go with it (V5).
- Experimental Stop hook only: hooks running side by side no longer lose or fail a count, and a failure can never
  keep Claude from stopping.

## Verified

To be filled in for the candidate. So far, on development builds:

| What | How | Result |
|---|---|---|
| Unit and integration tests, data-safety bundle | the owner's PC, sandboxed | PASS (numbers in the candidate report) |
| Installer build, upgrade from v0.4.4-rc4, uninstall, reinstall | GitHub-hosted Windows runner (release qualification) | PASS for 0.4.5-dev1 and dev2 |
| The Stop hook's wrapper with the published v0.4.4-rc4 behind it | test on the owner's PC | exits 0, blocks nothing |
| Claude Code starts the Stop handler through `cmd.exe` (exec form) | Claude Code 2.1.329, sandboxed settings, SessionStart | PASS |

## Not verified

- A clean Windows PC without Python and Git.
- A real Claude Code session in which the Stop hook asks Claude to save (it needs a signed-in Claude Code; only the
  hook's own behavior and its start through Claude Code were checked).
- The Stop hook's time in the installed `BIO-CE-MCP.exe` (measured with the development Python: under 300 ms).
- The owner's GUI check of the new screens.
