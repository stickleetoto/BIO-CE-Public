# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Synthetic conversation files of Claude Code and Codex for the capture tests (design R2 stage C0).

Shaped like the records R2 §2.2-§2.3 counted on the owner's PC (kinds and fields only); every text is made up. Each
text a person typed is listed in ``Fixture.person``; every text that must never become a candidate (tool results,
thinking, request copies, tagged notices, pasted parts, sub-agents, compaction, other threads) carries ``MARK``, so
a test can search any output or file for it. Cases (C0 completion criterion: every case of §2.2 and §2.3):

- Claude Code: a new conversation; one continued later in the same file (``append_claude``); a sub-agent file;
  tool results; ``isMeta``; a compaction summary; ``origin.kind`` task-notification; texts that start with a tag;
  a ``<system-reminder>`` and a ``<pasted_content>`` inside a person's text; an array of content blocks; the AI's
  text with thinking and tool use beside it; a request copy (``api-request-blob``); a line over 8 MB; a short reply
  ("2번", "ㅇㅇ") after the AI's numbered proposal.
- Codex: a user thread; its environment-context item; reasoning, a function call and its output; a compaction with
  its replacement history; a sub-agent and a guardian-review thread; a forked thread (two ``session_meta``, the
  earlier messages copied); a short reply after the AI's proposal.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import time

MARK = "MARKER-not-a-person-9c41"
CLAUDE_SESSION = "11111111-aaaa-4bbb-8ccc-000000000001"
CODEX_THREAD = "019a0000-0000-7000-8000-000000000001"


@dataclass
class Fixture:
    claude_dir: Path
    codex_home: Path
    person: dict[str, list[str]] = field(default_factory=lambda: {"claude-code": [], "codex": []})
    ai: dict[str, list[str]] = field(default_factory=lambda: {"claude-code": [], "codex": []})
    claude_file: Path | None = None
    codex_file: Path | None = None


def _write(path: Path, records: list, *, append: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a" if append else "w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write((record if isinstance(record, str) else json.dumps(record, ensure_ascii=False,
                                                                             separators=(",", ":"))) + "\n")


def _claude_user(text, *, at="2026-12-02T09:00:00Z", **extra):
    return {"parentUuid": None, "isSidechain": False, "type": "user", "message": {"role": "user", "content": text},
            "uuid": f"u-{abs(hash((str(text), at))) % 10**8}", "timestamp": at, "sessionId": CLAUDE_SESSION,
            "cwd": "C:\\work\\garden-planner", "version": "2.1.329", **extra}


def _claude_ai(blocks, at="2026-12-02T09:00:05Z"):
    return {"isSidechain": False, "type": "assistant", "timestamp": at, "sessionId": CLAUDE_SESSION,
            "message": {"id": f"msg_{abs(hash(at)) % 10**8}", "role": "assistant", "content": blocks,
                        "usage": {"input_tokens": 10, "output_tokens": 5}}, "version": "2.1.329"}


def write_claude(root: Path, fixture: Fixture) -> Path:
    folder = root / "projects" / "C--work-garden-planner"
    path = folder / f"{CLAUDE_SESSION}.jsonl"
    person = fixture.person["claude-code"]
    said = ["The user deploys the garden planner only on Fridays.",
            "다크 모드는 별로야",
            "The user keeps release notes in English.",
            "2번"]
    records = [
        {"type": "custom-title", "customTitle": f"title {MARK}", "sessionId": CLAUDE_SESSION},
        _claude_user(said[0], origin={"kind": "human"}),
        _claude_user([{"type": "text", "text": said[1]}, {"type": "image", "source": {"data": MARK}}]),
        _claude_user([{"type": "tool_result", "content": f"tool output {MARK}"}], toolUseResult={"stdout": MARK}),
        _claude_user(f"Caveat: {MARK}", isMeta=True),
        _claude_user(f"This session is being continued. {MARK}", isCompactSummary=True),
        _claude_user(f"<task-notification>done {MARK}</task-notification>", origin={"kind": "task-notification"}),
        _claude_user(f"<command-name>/clear</command-name> {MARK}"),
        _claude_user(f"<local-command-stdout>{MARK}</local-command-stdout>"),
        _claude_user(f"  <system-reminder>{MARK}</system-reminder>"),
        _claude_user(f"<bash-input>echo {MARK}</bash-input>"),
        _claude_user(f"<pasted_content id=\"p1\">{MARK}</pasted_content> {said[2]} "
                     f"<system-reminder>{MARK}</system-reminder>"),
        _claude_user(f"peer says {MARK}", origin={"kind": "peer"}),
        _claude_user(f"sidechain {MARK}", isSidechain=True),
        _claude_ai([{"type": "thinking", "thinking": f"thinking {MARK}"},
                    {"type": "text", "text": "Two ways to go:\n1. Ship on Friday.\n2. Ship on Monday after review."},
                    {"type": "tool_use", "name": "Bash", "input": {"command": f"echo {MARK}"}}]),
        _claude_user(said[3], at="2026-12-02T09:01:00Z"),
        {"type": "api-request-blob", "body": f"copy of the conversation {MARK} {said[0]}"},
        {"type": "attachment", "attachment": {"content": MARK}},
        {"type": "system", "subtype": "stop_hook_summary", "hookInfos": [{"command": "x", "durationMs": 1}]},
        "{not json " + MARK,
        json.dumps({"type": "api-request-blob", "body": MARK + "x" * (8 * 1024 * 1024 + 10)}),
    ]
    _write(path, records)
    person.extend([said[0], said[1], said[2], said[3]])
    fixture.ai["claude-code"].append("Two ways to go:\n1. Ship on Friday.\n2. Ship on Monday after review.")
    # A sub-agent's file: never read (R2 §3.3).
    _write(folder / CLAUDE_SESSION / "subagents" / "agent-1.jsonl",
           [_claude_user(f"sub-agent prompt {MARK}", isSidechain=False)])
    fixture.claude_file = path
    return path


def append_claude(fixture: Fixture) -> str:
    """The same conversation continued the next day (the file grows)."""
    text = "ㅇㅇ 그렇게 하자, v0.5는 12월 30일로 가자"
    _write(fixture.claude_file, [_claude_ai([{"type": "text", "text": "Shall we set v0.5 for December 30?"}],
                                            at="2026-12-03T10:00:00Z"),
                                 _claude_user(text, at="2026-12-03T10:00:30Z")], append=True)
    fixture.person["claude-code"].append(text)
    fixture.ai["claude-code"].append("Shall we set v0.5 for December 30?")
    return text


def _codex(kind, payload, ordinal, at="2026-12-02T09:00:00Z"):
    return {"timestamp": at, "type": kind, "ordinal": ordinal, "payload": payload}


def _codex_meta(thread_id, source, *, forked_from=None):
    payload = {"id": thread_id, "cwd": "C:\\work\\garden-planner", "cli_version": "0.169.0", "thread_source": source}
    if forked_from:
        payload["forked_from_id"] = forked_from
    if source != "user":
        payload["parent_thread_id"] = CODEX_THREAD
    return _codex("session_meta", payload, 0)


def _codex_user(texts, ordinal):
    return _codex("response_item", {"type": "message", "role": "user",
                                    "content": [{"type": "input_text", "text": text} for text in texts]}, ordinal)


def _codex_ai(text, ordinal):
    return _codex("response_item", {"type": "message", "role": "assistant",
                                    "content": [{"type": "output_text", "text": text}]}, ordinal)


def write_codex(root: Path, fixture: Fixture) -> Path:
    day = root / "sessions" / "2026" / "12" / "02"
    path = day / f"rollout-2026-12-02T09-00-00-{CODEX_THREAD}.jsonl"
    said = ["The user writes tests before the code.", "탭은 안 씀", "1번"]
    records = [
        _codex_meta(CODEX_THREAD, "user"),
        _codex("turn_context", {"cwd": "C:\\work\\garden-planner", "model": "x"}, 1),
        _codex_user([f"<environment_context>{MARK}</environment_context>", said[0]], 2),
        _codex("response_item", {"type": "reasoning", "encrypted_content": MARK}, 3),
        _codex("response_item", {"type": "function_call", "name": "shell", "arguments": json.dumps({"cmd": MARK})}, 4),
        _codex("response_item", {"type": "function_call_output", "output": MARK}, 5),
        _codex_user([f"<codex_internal_context>{MARK}</codex_internal_context>"], 6),
        _codex_user([said[1]], 7),
        _codex_ai("Options:\n1. Spaces.\n2. Tabs.", 8),
        _codex_user([said[2]], 9),
        _codex("compacted", {"message": MARK, "replacement_history": [
            {"type": "message", "role": "user", "content": [{"type": "input_text", "text": MARK}]}]}, 10),
        _codex("event_msg", {"type": "user_message", "message": MARK}, 11),
    ]
    _write(path, records)
    fixture.person["codex"].extend(said)
    fixture.ai["codex"].append("Options:\n1. Spaces.\n2. Tabs.")
    for name, source in (("019a0000-0000-7000-8000-00000000000a", "subagent"),
                         ("019a0000-0000-7000-8000-00000000000b", "guardian_review")):
        _write(day / f"rollout-2026-12-02T09-05-00-{name}.jsonl",
               [_codex_meta(name, source), _codex_user([f"{source} prompt {MARK}"], 1)])
    fork = "019a0000-0000-7000-8000-00000000000f"
    _write(day / f"rollout-2026-12-02T10-00-00-{fork}.jsonl", [
        _codex_meta(fork, "user", forked_from=CODEX_THREAD), _codex_meta(CODEX_THREAD, "user"),
        _codex_user([said[0]], 1), _codex_user(["The user prefers dark editor themes."], 2)])
    fixture.person["codex"].extend([said[0], "The user prefers dark editor themes."])
    fixture.codex_file = path
    return path


def make(root: Path) -> Fixture:
    """The conversations are over: their files were last written an hour ago (R2 §7.1 brings a session's
    candidates up once its file has been quiet for 15 minutes). A test that writes more sets its own times."""
    fixture = Fixture(root / "claude", root / "codex")
    write_claude(fixture.claude_dir, fixture)
    write_codex(fixture.codex_home, fixture)
    hour_ago = time.time() - 3600
    for path in (*fixture.claude_dir.rglob("*"), *fixture.codex_home.rglob("*")):
        if path.is_file():
            os.utime(path, (hour_ago, hour_ago))
    return fixture


__all__ = ["CLAUDE_SESSION", "CODEX_THREAD", "Fixture", "MARK", "append_claude", "make", "write_claude",
           "write_codex"]
