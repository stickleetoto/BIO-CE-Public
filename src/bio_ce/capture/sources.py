# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Reading the AI tools' conversation files (design R2 stage C1: §3.2-§3.5, §3.7). Read only; nothing is kept.

- **Finding:** Claude Code ``<config>/projects/*/*.jsonl`` (``subagents`` folders are never listed); Codex
  ``<home>/sessions/**/rollout-*.jsonl``.
- **Reading new lines** (``read_new``) from the position a ``FileState`` remembers, always to a line end: a last
  line still being written stays for the next pass. A file that got shorter, or whose first 4,096 bytes changed, is
  read again from the start (its sentences then come again; their signatures keep them from becoming second
  candidates). A Codex file whose first line says the thread is not the user's (a sub-agent, a guardian review) is
  ``skipped`` after its first line and never opened again. A line over 8 MB is skipped and counted. At most
  ``budget`` bytes a pass (64 MB); the rest is read next time.
- **A person's text** and **the AI's text just before it** (R9, only with ``with_ai``): ``records.py``. The AI's text
  is held in memory for the next person's text only; on disk only its line's position is remembered
  (``last_assistant_offset``), so a pass that stopped between the AI's text and the reply still pairs them.
- **Backfill** (``since``): sentences said before it are left out (the "include the last 30 days" choice).
- A file of more than 200 records without any person's text becomes ``unknown_format`` (§3.7).

Nothing here writes anything, and no text goes into an exception, a log, or the state (tested with markers).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
import hashlib
import hmac
import json
from pathlib import Path
from typing import Iterator

from bio_ce.capture.records import (
    CLAUDE,
    CODEX,
    claude_ai_text,
    claude_person_text,
    codex_ai_text,
    codex_person_text,
    codex_thread_source,
    worth_parsing,
)

BUDGET = 64 * 1024 * 1024  # §3.2: new bytes a pass
BIG_LINE = 8 * 1024 * 1024  # §3.3
HEAD = 4096
UNKNOWN_AFTER = 200  # §3.7
AI_LIMIT = 20_000  # §3.5: only the last 20,000 characters of the AI's text


@dataclass(frozen=True, slots=True)
class FileState:
    """What is remembered of one conversation file (``capture_files``, §11.1): positions and a hash, no text."""

    file_key: str
    host: str
    session_id: str
    rel_path: str
    state: str = "active"  # active | skipped | unknown_format
    skip_reason: str = ""
    read_offset: int = 0
    last_assistant_offset: int | None = None
    head_sha256: str = ""
    size_seen: int = 0


@dataclass(frozen=True, slots=True)
class Said:
    """One text a person typed, in memory only."""

    host: str
    session_id: str
    record_ref: str
    said_at: str | None
    text: str
    cwd: str
    ai_before: str | None = None  # the AI's text just before it (R9), only when asked for


@dataclass(frozen=True, slots=True)
class Pass:
    said: tuple[Said, ...]
    state: FileState
    big_lines: int = 0


def find(host: str, root: Path) -> list[Path]:
    if host == CLAUDE:
        projects = root / "projects"
        return sorted(projects.glob("*/*.jsonl")) if projects.is_dir() else []
    sessions = root / "sessions"
    return sorted(sessions.rglob("rollout-*.jsonl")) if sessions.is_dir() else []


def file_key(key: bytes, host: str, rel_path: str) -> str:
    """HMAC of the host and the path under its folder (§11.1): the row's key without the path itself."""
    return hmac.new(key, f"{host}\n{rel_path}".encode("utf-8"), hashlib.sha256).hexdigest()


def new_state(key: bytes, host: str, root: Path, path: Path, *, from_now: bool) -> FileState:
    """The state of a file seen for the first time: from its start, or (``from_now``, "only from now on") from its
    current end, so what was said before is never read."""
    rel = path.relative_to(root).as_posix()
    session = path.stem if host == CLAUDE else "-".join(path.stem.split("-")[-5:])  # rollout-<time>-<thread id>
    size = path.stat().st_size if from_now else 0
    offset = _line_end_before(path, size) if from_now else 0
    return FileState(file_key(key, host, rel), host, session, rel, read_offset=offset, head_sha256=_head(path),
                     size_seen=size)


def _head(path: Path) -> str:
    try:
        with path.open("rb") as handle:
            return hashlib.sha256(handle.read(HEAD)).hexdigest()
    except OSError:
        return ""


def _line_end_before(path: Path, size: int) -> int:
    """The last line end at or before ``size`` (a line being written when collection was turned on is skipped)."""
    if size <= 0:
        return 0
    with path.open("rb") as handle:
        position = size
        while position > 0:
            step = min(65536, position)
            handle.seek(position - step)
            block = handle.read(step)
            found = block.rfind(b"\n")
            if found >= 0:
                return position - step + found + 1
            position -= step
    return 0


def _parse(line: bytes):
    try:
        record = json.loads(line)
    except ValueError:
        return None
    return record if isinstance(record, dict) else None


def _line_at(path: Path, offset: int) -> bytes:
    with path.open("rb") as handle:
        handle.seek(offset)
        return handle.readline(BIG_LINE + 1)


def _lines(path: Path, start: int, budget: int) -> Iterator[tuple[int, int, bytes]]:
    """(position, position after, line) of complete lines from ``start``, within about ``budget`` bytes; never a line without its
    line end."""
    with path.open("rb") as handle:
        handle.seek(start)
        position, used = start, 0
        while used < budget:
            line = handle.readline(BIG_LINE + 1)
            if not line:
                return
            if len(line) > BIG_LINE and not line.endswith(b"\n"):
                rest = 0  # a line over 8 MB: find its end without keeping it
                while True:
                    chunk = handle.readline(BIG_LINE)
                    if not chunk:
                        return  # still being written: next pass
                    rest += len(chunk)
                    if chunk.endswith(b"\n"):
                        break
                yield position, position + len(line) + rest, b""  # an empty line stands for a skipped big one
                position += len(line) + rest
                used += len(line) + rest
                continue
            if not line.endswith(b"\n"):
                return  # the last line is still being written
            yield position, position + len(line), line
            position += len(line)
            used += len(line)


def read_new(state: FileState, root: Path, *, with_ai: bool = False, since: datetime | None = None,
             budget: int = BUDGET) -> Pass:
    """New texts a person typed since ``state``; the state to remember after."""
    path = root / state.rel_path
    try:
        size = path.stat().st_size
    except OSError:
        return Pass((), state)
    if state.state == "skipped":
        return Pass((), state)
    head = _head(path)
    start, ai_offset = state.read_offset, state.last_assistant_offset
    if size < state.read_offset or (state.head_sha256 and head != state.head_sha256 and state.read_offset >= HEAD):
        start, ai_offset = 0, None  # a different file now: read it again
    said: list[Said] = []
    big = records = 0
    pending_ai: str | None = None
    if with_ai and ai_offset is not None:  # a pass that stopped between the AI's text and the reply
        record = _parse(_line_at(path, ai_offset))
        pending_ai = _ai_text(state.host, record) if record else None
    end = start
    thread = None
    cwd = ""
    session = state.session_id
    if state.host == CODEX and start > 0:  # a continued Codex file: its first line says where it runs
        first = _parse(_line_at(path, 0))
        payload = (first or {}).get("payload") if isinstance((first or {}).get("payload"), dict) else {}
        cwd = str(payload.get("cwd") or "")
    for position, after_line, line in _lines(path, start, budget):
        end = after_line
        if not line:
            big += 1
            continue
        records += 1
        if state.host == CODEX and position == 0:
            record = _parse(line)
            thread = codex_thread_source(record) if record else None
            if thread != "user":
                reason = "not a user thread" if thread else "no thread record"
                return Pass((), replace(state, state="skipped", skip_reason=reason, read_offset=len(line),
                                        head_sha256=head, size_seen=size), big)
            payload = record.get("payload") or {}
            session = str(payload.get("id") or session)[:80]
            cwd = str(payload.get("cwd") or "")
            continue
        if not worth_parsing(state.host, line):
            continue
        record = _parse(line)
        if record is None:
            continue
        if state.host == CLAUDE:
            cwd = str(record.get("cwd") or cwd)
            person = claude_person_text(record)
        else:
            person = codex_person_text(record)
        if person is None:
            ai = _ai_text(state.host, record)
            if ai is not None:
                pending_ai, ai_offset = ai[-AI_LIMIT:], position
            continue
        when = str(record.get("timestamp") or "") or None
        if since is None or (when is not None and _time(when) is not None and _time(when) >= since):
            ref = str(record.get("uuid") or (record.get("payload") or {}).get("id") or record.get("ordinal") or position)
            said.append(Said(state.host, session, ref[:120], when, person, cwd,
                             pending_ai if with_ai else None))
        pending_ai, ai_offset = None, None
    after = replace(state, read_offset=max(end, start), last_assistant_offset=ai_offset, head_sha256=head,
                    size_seen=size, session_id=session)
    if start == 0 and records > UNKNOWN_AFTER and not said and since is None:
        after = replace(after, state="unknown_format", skip_reason="no text a person typed")
    return Pass(tuple(said), after, big)


def _ai_text(host: str, record: dict) -> str | None:
    return claude_ai_text(record) if host == CLAUDE else codex_ai_text(record)


def _time(value: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


__all__ = ["BIG_LINE", "BUDGET", "FileState", "Pass", "Said", "file_key", "find", "new_state", "read_new"]
