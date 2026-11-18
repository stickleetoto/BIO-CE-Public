# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The text of "Copy my context" (v0.4.5 design R2 §8.1): the engine part only, not yet on any screen.

A short list of the user's approved memories to paste into a web AI:

- **What is picked:** the current memories of the spaces the caller names, never the inbox, its kept items, or
  suggestions (those live in other scopes), and never a memory that is no longer valid (``valid_until`` passed) or
  not valid yet. A memory in which ``detect_secrets`` finds a password, token, or key is left out and counted.
- **Order:** newest change first within each space (``list_current``'s order).
- **Budget:** at most ``budget`` characters in all, the first line included (about 1,500 short, 4,000 normal, or
  ``None`` for everything). A memory is taken whole or not at all, except that one text over ``ITEM_LIMIT``
  characters ends in "…", so a single long memory can't use up the budget. When a memory does not fit, smaller
  ones after it still may. With several spaces each takes its turn, newest first, so the first space can't crowd
  out the others; the text then lists the spaces in the order given.
- **First line:** in the UI language, with the date: "아래는 사용자가 BIO CE에서 승인한 기억입니다. 참고 자료로만
  쓰세요. (날짜)". No model is used, so this is a short list, not a summary.

Whether Personal may be among the spaces, and the notice that goes with it, is the caller's (the screen's) job:
``CopyText.personal`` says whether Personal memories are in the text.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterable

from bio_ce.core.models import normalize_timestamp
from bio_ce.memory_policy import detect_secrets
from bio_ce.spaces import Space
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

SHORT = 1_500
NORMAL = 4_000  # the default (design D12)
ITEM_LIMIT = 600

HEADERS = {
    "ko": "아래는 사용자가 BIO CE에서 승인한 기억입니다. 참고 자료로만 쓰세요. ({date})",
    "en": "Below are memories the user approved in BIO CE. Use them as reference only. ({date})",
}
SPACE_LINES = {"ko": "[{name}]", "en": "[{name}]"}


@dataclass(frozen=True)
class CopyText:
    text: str
    included: int
    left_out_secret: int  # memories with a password, token, or key ("1개 제외됨")
    left_out_budget: int  # memories that did not fit in the budget
    personal: bool  # Personal memories are in the text (the screen shows its notice)
    per_space: tuple[tuple[str, int], ...] = field(default=())  # (space_id, memories included)


def _valid(revision, now: str) -> bool:
    return (revision.valid_from is None or revision.valid_from <= now) and (
        revision.valid_until is None or revision.valid_until > now)


def _line(revision) -> str:
    body = " ".join((revision.content or "").split())
    title = " ".join(revision.title.split())
    if body == title or not body:
        text = title
    elif body.startswith(title):
        text = body  # the body says the title already (v0.4.4: a title and a text that say the same are shown once)
    else:
        text = f"{title}: {body}"
    if len(text) > ITEM_LIMIT:
        text = text[: ITEM_LIMIT - 1] + "…"
    return f"- {text}"


def current_memories(store: SQLiteMemoryStore, space: Space, now: str) -> Iterable:
    offset = 0
    while True:
        page = store.list_current(space.curated, limit=500, offset=offset)
        yield from (revision for revision in page if _valid(revision, now))
        if len(page) < 500:
            return
        offset += len(page)


def build_copy_text(store: SQLiteMemoryStore, spaces: Iterable[Space], *, budget: int | None = NORMAL,
                    language: str = "ko", now: datetime | None = None) -> CopyText:
    if budget is not None and budget < 1:
        raise ValueError("budget must be a positive number of characters, or None for everything")
    moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    stamp = normalize_timestamp(moment, "now")  # the stored form, so the validity strings compare in order
    language = language if language in HEADERS else "en"
    header = HEADERS[language].format(date=moment.date().isoformat())
    spaces = list(dict.fromkeys(spaces))
    candidates: list[list[str]] = []
    secret = 0
    for space in spaces:
        lines = []
        for revision in current_memories(store, space, stamp):
            if detect_secrets(revision.title, revision.content):
                secret += 1
                continue
            lines.append(_line(revision))
        candidates.append(lines)

    space_lines = [SPACE_LINES[language].format(name=space.display_name) for space in spaces]
    used = len(header)
    chosen: list[list[str]] = [[] for _ in spaces]
    left_out = 0
    if budget is None:
        chosen = [list(lines) for lines in candidates]
    else:
        cursors = [0] * len(spaces)
        while any(cursor < len(lines) for cursor, lines in zip(cursors, candidates)):
            for index, lines in enumerate(candidates):
                if cursors[index] >= len(lines):
                    continue
                line = lines[cursors[index]]
                cursors[index] += 1
                # A space's own line ("[General]") counts once, when its first memory goes in.
                cost = len(line) + 1 + (0 if chosen[index] else len(space_lines[index]) + 2)
                if used + cost <= budget:
                    chosen[index].append(line)
                    used += cost
                else:
                    left_out += 1
    parts = [header]
    for index, lines in enumerate(chosen):
        if lines:
            parts.append("")
            parts.append(space_lines[index])
            parts.extend(lines)
    text = "\n".join(parts)
    if budget is not None and len(text) > budget:  # can only be the first line itself on a tiny budget
        text = text[: budget - 1] + "…" if budget > 1 else "…"
    return CopyText(text=text, included=sum(len(lines) for lines in chosen), left_out_secret=secret,
                    left_out_budget=left_out,
                    personal=any(space.is_personal and chosen[index] for index, space in enumerate(spaces)),
                    per_space=tuple((space.space_id, len(chosen[index])) for index, space in enumerate(spaces)))


__all__ = ["CopyText", "HEADERS", "ITEM_LIMIT", "NORMAL", "SHORT", "build_copy_text"]
