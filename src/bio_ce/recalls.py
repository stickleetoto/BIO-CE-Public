# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Recalls per session (design R2 §10.3): how often an AI tool got memories from BIO CE, counted, never read.

Two sources, both small files in the data folder's ``runtime`` folder, outside the databases (no write contention):

- **MCP calls:** each server's record counts its ``bio_memory_search`` and ``bio_memory_read`` calls
  (``server_registry``); an ended server's counts wait in ``runtime/servers/ended/``. One server is about one
  conversation.
- **Hook recalls:** each SessionStart and UserPromptSubmit hook that adds context appends one line to
  ``runtime/hooks/<YYYY-MM-DD>.jsonl`` (``note_hook``; the local day): when, the connection, the event, a hash of the
  session ID and how many memories it added. Never the prompt, a memory's text, or the session ID itself. A write
  that fails is ignored: the hook prints what it would have and exits 0.

The app's daily maintenance (``collect``) sums every day before today into ``capture_metrics`` and deletes the
files it summed; today's are left for the next day, so each day is summed once, from both sources together:

- ``recall.hook_items``: memories the hooks added; ``recall.mcp_calls``: search and read calls;
- ``recall.sessions``: per connection, the hook sessions (distinct session hashes) or, where that connection's
  hooks counted fewer (hooks off, or not trusted in Codex), its servers that ended that day: the larger of the two
  (decision record, dev7 2026-11-21: a conversation with both is counted once).

"Recalls per session" is (``recall.mcp_calls`` + ``recall.hook_items``) ÷ ``recall.sessions``.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import time

from bio_ce.server_registry import COUNTED_TOOLS, ended_records, running

HOOKS_FOLDER = ("runtime", "hooks")
RECALL_EVENTS = ("session-start", "user-prompt")  # the hooks that recall (host_hooks.HOOK_EVENTS)
MISSED_PREFIX = "recall.missed."  # + connection ID, across all supported interruption reasons
MISSED_REASONS = ("locked", "changed", "error")
LOCK_WAIT = 0.5  # seconds a hook waits for another hook's line; then its line is left out
KEYS = ("sessions", "mcp_calls", "hook_items")


def hooks_folder(data_folder: str | Path) -> Path:
    return Path(data_folder).joinpath(*HOOKS_FOLDER)


def session_hash(session_id: str) -> str:
    """A hash of the host's session ID: the same session gives the same hash; the ID itself is never kept."""
    if not session_id:
        return ""
    return hashlib.sha256(b"bio-ce-recall\n" + session_id.encode("utf-8")).hexdigest()[:32]


def note_hook(data_folder: str | Path, *, connection_id: str, event: str, session_id: str, items: int,
              now: datetime | None = None, missed: str | None = None) -> bool:
    """Append one line for one hook call; False when it could not be written. Never raises, and never makes the
    data folder: only ``runtime/hooks`` inside an existing one. ``missed`` (D-111): the hook gave up ("locked":
    another program held a file, "changed": a stale result, "error": an internal failure) and added nothing."""
    try:
        data = Path(data_folder)
        if not data.is_dir():
            return False
        moment = (now or datetime.now()).astimezone()
        record = {"at": moment.astimezone().isoformat(timespec="seconds"), "connection_id": connection_id,
                  "event": event, "session_hash": session_hash(session_id), "items": int(items)}
        if missed:
            record["missed"] = str(missed)[:16]
        line = json.dumps(record, sort_keys=True) + "\n"
        folder = hooks_folder(data)
        folder.mkdir(parents=True, exist_ok=True)
        from bio_ce.host_hooks import _extract_lock  # the hooks' one-byte lock (several hooks may run at once)

        with _extract_lock(folder, LOCK_WAIT):
            with open(folder / f"{moment.date().isoformat()}.jsonl", "ab") as handle:
                handle.write(line.encode("utf-8"))
        return True
    except Exception:  # noqa: BLE001 - a count never fails the hook
        return False


def _day(value: str) -> date | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone().date()
    except (TypeError, ValueError):
        return None


def collect(data_folder: str | Path, control, *, today: date | None = None) -> dict[str, int]:
    """Sum the days before ``today`` (local) into ``capture_metrics`` and delete what was summed; returns the
    totals added. Makes no folder. A line or file that can't be read is skipped (a file is deleted with its day)."""
    today = today or datetime.now().astimezone().date()
    totals = {key: 0 for key in KEYS}
    data = Path(data_folder)
    if not (data / HOOKS_FOLDER[0]).is_dir():
        return totals
    running(data)  # records of servers found gone move to ``ended`` with their counts
    sessions: dict[tuple[date, str], set[str]] = defaultdict(set)
    servers: dict[tuple[date, str], int] = defaultdict(int)
    missed: dict[tuple[date, str], int] = defaultdict(int)
    days: dict[date, dict[str, int]] = defaultdict(lambda: {key: 0 for key in KEYS})
    summed: list[Path] = []
    hooks = hooks_folder(data)
    for path in sorted(hooks.glob("*.jsonl")) if hooks.is_dir() else ():
        try:
            day = date.fromisoformat(path.stem)
        except ValueError:
            continue
        if day >= today:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for raw in text.splitlines():
            try:
                line = json.loads(raw)
                items = int(line["items"])
                connection = str(line["connection_id"])
                session = str(line.get("session_hash") or "")
            except (ValueError, KeyError, TypeError):
                continue
            if line.get("missed"):  # D-111: a hook that gave up; kept per connection, not a recall
                if line.get("missed") in MISSED_REASONS and line.get("event") in RECALL_EVENTS:
                    missed[(day, connection)] += 1
                continue
            days[day]["hook_items"] += max(0, items)
            if session:
                sessions[(day, connection)].add(session)
        summed.append(path)
    for path, record in ended_records(data):
        if record is None:
            summed.append(path)  # unreadable: nothing to count
            continue
        day = _day(record.ended_at or record.last_request_at)
        if day is None or day >= today:
            continue
        calls = record.calls if isinstance(record.calls, dict) else {}
        for tool in COUNTED_TOOLS:
            value = calls.get(tool, 0)
            if isinstance(value, int) and value > 0:
                days[day]["mcp_calls"] += value
        servers[(day, str(record.connection_id or ""))] += 1
        summed.append(path)
    for day, connection in set(sessions) | set(servers):
        days[day]["sessions"] += max(len(sessions.get((day, connection), ())), servers.get((day, connection), 0))
    for day, values in sorted(days.items()):
        for key in KEYS:
            if values[key]:
                control.bump_metric(f"recall.{key}", values[key], day=day.isoformat())
                totals[key] += values[key]
    for (day, connection), count in sorted(missed.items()):
        control.bump_metric(f"{MISSED_PREFIX}{connection}", count, day=day.isoformat())
    for path in summed:
        _remove(path)
    return totals


def missed_recalls(data_folder: str | Path, control, connection_id: str, *, days: int = 7,
                   today: date | None = None) -> int:
    """Recalls this connection's hooks could not safely finish in the last ``days`` days, today included (D-111): the
    daily sums (``control`` may be None: today's lines only) and the lines not summed yet. Never raises."""
    today = today or datetime.now().astimezone().date()
    since = today - timedelta(days=days - 1)
    total = 0
    try:
        if control is not None:
            key = f"{MISSED_PREFIX}{connection_id}"[:120]
            total += sum(value for day, name, value in control.metrics(since.isoformat())
                         if name == key and day <= today.isoformat())
        folder = hooks_folder(data_folder)
        for path in sorted(folder.glob("*.jsonl")) if folder.is_dir() else ():
            try:
                day = date.fromisoformat(path.stem)
            except ValueError:
                continue
            if not since <= day <= today:
                continue
            for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    line = json.loads(raw)
                except ValueError:
                    continue
                if line.get("missed") in MISSED_REASONS and line.get("event") in RECALL_EVENTS and \
                        line.get("connection_id") == connection_id:
                    total += 1
    except Exception:  # noqa: BLE001 - a count never breaks the screen
        return total
    return total


def _remove(path: Path) -> None:
    deadline = time.monotonic() + 1.0  # a hook may have the file open for a moment
    while True:
        try:
            os.remove(path)
            return
        except FileNotFoundError:
            return
        except OSError:
            if time.monotonic() >= deadline:
                # Rare (a past day's file is no longer written; a scanner may hold it): it stays and is summed
                # again next time, counting that day twice. Numbers only, so this errs on the side of the data.
                return
            time.sleep(0.02)


__all__ = ["HOOKS_FOLDER", "KEYS", "MISSED_PREFIX", "RECALL_EVENTS", "collect", "hooks_folder", "missed_recalls",
           "note_hook", "session_hash"]
