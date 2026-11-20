# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The comparison preview for the owner's evaluation (design R2 stage C3, §5.7). Nothing is saved but counts.

For each Claude Code conversation since a date, side by side:

- **A**: what the rules R1-R8 find in what the person typed (``sources`` → ``sanitize`` → ``extract``);
- **A9**: what R9a and R9b find in short replies to the AI (R9b shown here even though it is off by default);
- **C**: what the Stop hook spike saved to the inbox (Collect) from Claude Code while that conversation ran.

The person marks each "useful" or "noise". ``tally`` turns the marks into counts per list and per rule, the only
thing written (``write_tally``): no sentence, no session ID, no path. The preview itself lives in memory and on the
screen (``ui/capture_preview.py``) only. Run it with ``python -m bio_ce.capture.preview --since 2026-12-02``.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

from bio_ce.capture.extract import extract_person, extract_reply
from bio_ce.capture.records import CLAUDE
from bio_ce.capture.sanitize import clean_person
from bio_ce.capture.sources import find, new_state, read_new
from bio_ce.inbox import inbox_scope
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

A, A9, C = "A", "A9", "C"
LISTS = (A, A9, C)
_KEY = b"preview-only"  # file keys are never stored by the preview
_WINDOW_AFTER = timedelta(hours=1)  # an inbox item saved this long after the last thing said still belongs


@dataclass(frozen=True, slots=True)
class Item:
    list_name: str
    rule_id: str  # R1 … R9b, or "spike" for C
    text: str


@dataclass(frozen=True, slots=True)
class Conversation:
    label: str  # "1", "2", … in the order of their first sentence: never the session ID
    first: str
    last: str
    items: tuple[Item, ...]


def _time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _all(store, scope):
    offset = 0
    while True:
        page = store.list_current(scope, limit=500, offset=offset)
        yield from page
        if len(page) < 500:
            return
        offset += len(page)


def _inbox(database: Path, spaces) -> list[tuple[datetime, str]]:
    """(saved at, title and text) of inbox items Claude Code saved through Collect."""
    if not database.is_file():
        return []
    found = []
    store = SQLiteMemoryStore(database, read_only=True)
    try:
        for space in spaces:
            for revision in _all(store, inbox_scope(space.curated)):
                metadata = dict(revision.source.metadata)
                when = _time(str(revision.recorded_at))
                if metadata.get("host") == "claude" and when is not None:
                    content = (revision.content or "").strip()
                    text = content if content.startswith(revision.title) else f"{revision.title}: {content}"
                    found.append((when, text.strip()))
    finally:
        store.close()
    return found


def build(claude_dir: Path, database: Path, spaces, *, since: datetime, profile: str | None) -> list[Conversation]:
    sessions: dict[str, list] = defaultdict(list)
    for path in find(CLAUDE, claude_dir):
        state = new_state(_KEY, CLAUDE, claude_dir, path, from_now=False)
        result = read_new(state, claude_dir, with_ai=True, since=since, budget=1 << 40)
        sessions[result.state.session_id].extend(result.said)
    inbox = _inbox(database, spaces)
    conversations = []
    ordered = sorted((said for said in sessions.values() if said), key=lambda said: said[0].said_at or "")
    for index, said in enumerate(ordered, start=1):
        items: list[Item] = []
        for one in said:
            for found in extract_person(clean_person(one.text, profile=profile).sentences).found:
                items.append(Item(A, found.rule_id, found.content))
            if one.ai_before:
                for found in extract_reply(one.text, one.ai_before, profile=profile, r9b=True).found:
                    items.append(Item(A9, found.rule_id, found.content))
        times = [moment for moment in (_time(one.said_at) for one in said) if moment is not None]
        if times:
            start, end = min(times), max(times) + _WINDOW_AFTER
            items += [Item(C, "spike", text) for when, text in inbox if start <= when <= end]
        first = min(times).isoformat() if times else ""
        last = max(times).isoformat() if times else ""
        conversations.append(Conversation(str(index), first, last, tuple(items)))
    return conversations


def tally(marks: dict[tuple[str, str, int], str], conversations: list[Conversation]) -> dict:
    """Counts of "useful" and "noise" per list and per rule, from marks keyed (conversation label, list, index)."""
    per_list: dict[str, Counter] = {name: Counter() for name in LISTS}
    per_rule: dict[str, Counter] = defaultdict(Counter)
    shown = Counter()
    for conversation in conversations:
        for item in conversation.items:
            shown[item.list_name] += 1
    for (label, list_name, index), mark in marks.items():
        conversation = next((c for c in conversations if c.label == label), None)
        if conversation is None or mark not in ("useful", "noise"):
            continue
        items = [item for item in conversation.items if item.list_name == list_name]
        if not 0 <= index < len(items):
            continue
        per_list[list_name][mark] += 1
        per_rule[items[index].rule_id][mark] += 1
    return {"conversations": len(conversations), "shown": dict(shown),
            "lists": {name: dict(counter) for name, counter in per_list.items()},
            "rules": {rule: dict(counter) for rule, counter in sorted(per_rule.items())}}


def write_tally(path: Path, counts: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(counts, indent=2, sort_keys=True), encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    """``python -m bio_ce.capture.preview --since 2026-12-02``: the window of ``ui/capture_preview.py``."""
    import argparse
    import os
    import tkinter as tk

    from bio_ce.control_store import ControlStore, control_database_for
    from bio_ce.ui.capture_preview import CapturePreview
    from bio_ce.ui.i18n import t
    from bio_ce.ui.theme import Theme

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    parser.add_argument("--since", required=True, help="YYYY-MM-DD: conversations from this day")
    parser.add_argument("--claude-dir", type=Path, default=Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude"))
    local = os.environ.get("LOCALAPPDATA") or str(home)
    parser.add_argument("--data-dir", type=Path, default=Path(local) / "BIO-CE" / "data")
    args = parser.parse_args(argv)
    since = datetime.fromisoformat(args.since).replace(tzinfo=timezone.utc)
    database = args.data_dir / "memories.sqlite3"
    with ControlStore(control_database_for(database)) as control:
        spaces = control.spaces()
    conversations = build(args.claude_dir, database, spaces, since=since, profile=os.environ.get("USERPROFILE"))
    root = tk.Tk()
    root.title(t("capture.preview.title"))
    theme = Theme(root)
    root.configure(background=theme.colors.bg)
    root.geometry(f"{theme.px(1200)}x{theme.px(760)}")
    CapturePreview(root, theme, conversations, save_to=args.data_dir / "runtime" / "capture-eval.json").pack(
        fill="both", expand=True)
    root.mainloop()
    return 0


__all__ = ["A", "A9", "C", "Conversation", "Item", "LISTS", "build", "main", "tally", "write_tally"]


if __name__ == "__main__":
    import sys

    sys.exit(main())
