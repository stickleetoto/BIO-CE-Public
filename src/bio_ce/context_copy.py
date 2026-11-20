# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The text of "Copy my context" (v0.4.5 design R2 §8.1): the engine part only, not yet on any screen.

A short list of the user's approved memories to paste into a web AI:

- **What is picked:** the current memories of the spaces the caller names, never the inbox, its kept items, or
  suggestions (those live in other scopes), and never a memory that is no longer valid (``valid_until`` passed) or
  not valid yet. A memory in which ``detect_secrets`` finds a password, token, or key is left out and counted.
- **Order:** newest change first within each space (``list_current``'s order).
- **Budget:** at most ``budget`` characters in all, the first line included (about 1,500 short, 4,000 normal, or
  ``None`` for everything). A memory is taken whole or not at all, except that one memory may take at most
  ``ITEM_SHARE`` (40%) of the budget (owner, 2026-11-19): a longer one is cut at the last sentence end that fits
  and ends in ``CUT_MARKS`` ("…(뒷부분 생략, 앱에서 확인)"), never in the middle of a sentence. One whose first
  sentence alone is too long is left out and counted. With ``None`` nothing is cut. When a memory does not fit,
  smaller ones after it still may. With several spaces each takes its turn, newest first, so the first space
  can't crowd out the others; the text then lists the spaces in the order given.
- **Left out:** ``left_out_budget`` (did not fit) and ``left_out_period`` (not valid now) are counted apart;
  ``left_out`` is the one number the screen shows ("n개 제외(분량·유효 기간)", owner 2026-11-19). Memories with
  a secret are counted in ``left_out_secret``.
- **First line:** in the UI language, with the date: "아래는 사용자가 BIO CE에서 승인한 기억입니다. 참고 자료로만
  쓰세요. (날짜)". No model is used, so this is a short list, not a summary.

Whether Personal may be among the spaces, and the notice that goes with it, is the caller's (the screen's) job:
``CopyText.personal`` says whether Personal memories are in the text.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import re
from typing import Iterable

from bio_ce.core.models import normalize_timestamp
from bio_ce.memory_policy import detect_secrets
from bio_ce.spaces import Space
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

SHORT = 1_500
NORMAL = 4_000  # the default (design D12)
ITEM_SHARE = 0.4  # one memory takes at most this share of the budget (owner, 2026-11-19)

HEADERS = {
    "ko": "아래는 사용자가 BIO CE에서 승인한 기억입니다. 참고 자료로만 쓰세요. ({date})",
    "en": "Below are memories the user approved in BIO CE. Use them as reference only. ({date})",
}
SPACE_LINES = {"ko": "[{name}]", "en": "[{name}]"}
# General and Personal as the screen names them in each language (the app's ``space.general``/``space.personal``).
BUILT_IN_NAMES = {"ko": {"general": "일반", "personal": "개인"}, "en": {"general": "General", "personal": "Personal"}}


def space_name(space: Space, language: str) -> str:
    if space.is_general:
        return BUILT_IN_NAMES[language]["general"]
    if space.is_personal:
        return BUILT_IN_NAMES[language]["personal"]
    return space.display_name
CUT_MARKS = {"ko": "…(뒷부분 생략, 앱에서 확인)", "en": "… (the rest is left out; see it in the app)"}
# Where a sentence ends: after . ! ? (or their full-width forms) and before a space or the end of the text.
_SENTENCE_END = re.compile(r"[.!?。！？](?=\s|$)")


@dataclass(frozen=True)
class CopyText:
    text: str
    included: int
    left_out_secret: int  # memories with a password, token, or key ("1개 제외됨")
    left_out_budget: int  # memories that did not fit in the budget (also a first sentence over the item limit)
    personal: bool  # Personal memories are in the text (the screen shows its notice)
    per_space: tuple[tuple[str, int], ...] = field(default=())  # (space_id, memories included)
    left_out_period: int = 0  # memories not valid now (valid_until passed or valid_from ahead)
    cut: int = 0  # memories cut at a sentence end (they end in CUT_MARKS)

    @property
    def left_out(self) -> int:
        """The one number the screen shows: "n개 제외(분량·유효 기간)" (owner, 2026-11-19)."""
        return self.left_out_budget + self.left_out_period


def _valid(revision, now: str) -> bool:
    return (revision.valid_from is None or revision.valid_from <= now) and (
        revision.valid_until is None or revision.valid_until > now)


def item_limit(budget: int | None) -> int | None:
    """The most characters one memory's line may take (``None``: no limit)."""
    return None if budget is None else int(budget * ITEM_SHARE)


def cut_at_sentence(text: str, limit: int, mark: str) -> str | None:
    """``text`` cut after its last sentence that fits ``limit`` with ``mark``; None when not even one does."""
    room = limit - len(mark)
    ends = [match.end() for match in _SENTENCE_END.finditer(text) if match.end() <= room]
    return text[: ends[-1]] + mark if ends else None


def _line(revision, limit: int | None, mark: str) -> tuple[str | None, bool]:
    """The memory's line, and whether it was cut; (None, False) when it can't be cut at a sentence end."""
    body = " ".join((revision.content or "").split())
    title = " ".join(revision.title.split())
    if body == title or not body:
        text = title
    elif body.startswith(title):
        text = body  # the body says the title already (v0.4.4: a title and a text that say the same are shown once)
    else:
        text = f"{title}: {body}"
    if limit is None or len("- ") + len(text) <= limit:
        return f"- {text}", False
    cut = cut_at_sentence(text, limit - len("- "), mark)
    return (f"- {cut}", True) if cut is not None else (None, False)


def current_memories(store: SQLiteMemoryStore, space: Space) -> Iterable:
    offset = 0
    while True:
        page = store.list_current(space.curated, limit=500, offset=offset)
        yield from page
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
    limit, mark = item_limit(budget), CUT_MARKS[language]
    candidates: list[list[str]] = []
    secret = period = too_long = 0
    cut_lines: set[str] = set()
    for space in spaces:
        lines = []
        for revision in current_memories(store, space):
            if not _valid(revision, stamp):
                period += 1
                continue
            if detect_secrets(revision.title, revision.content):
                secret += 1
                continue
            line, was_cut = _line(revision, limit, mark)
            if line is None:
                too_long += 1  # its first sentence alone is over the item limit: never cut inside a sentence
                continue
            if was_cut:
                cut_lines.add(line)
            lines.append(line)
        candidates.append(lines)

    space_lines = [SPACE_LINES[language].format(name=space_name(space, language)) for space in spaces]
    used = len(header)
    chosen: list[list[str]] = [[] for _ in spaces]
    left_out = too_long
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
                    per_space=tuple((space.space_id, len(chosen[index])) for index, space in enumerate(spaces)),
                    left_out_period=period, cut=sum(line in cut_lines for lines in chosen for line in lines))


__all__ = ["CUT_MARKS", "CopyText", "HEADERS", "ITEM_SHARE", "NORMAL", "SHORT", "build_copy_text",
           "cut_at_sentence", "item_limit"]
