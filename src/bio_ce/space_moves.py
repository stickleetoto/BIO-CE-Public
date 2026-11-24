# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Moving memories between spaces (v0.5 V2, owner 2026-11-24; BIO_CE_V05_MODEL.md §6.1).

A move changes only where a memory lives: no new revision, text and history stay. Each moved memory is one row in
``space_moves`` (control.sqlite3), so it shows in the history and can be undone. Rules:

- out of Personal only the person moves (the caller refuses an AI tool); into Personal needs Personal write access;
- a memory marked wrong is not moved (its mark names its space);
- when the same text (``same_text``) is already in the target space the memory is not moved (both stay);
- an AI tool moves at most ``MOVE_LIMIT`` memories per hour (M3); the next request past it is refused and the limit
  frees itself in the next hour.
"""

from __future__ import annotations

from datetime import timedelta
import re
import secrets
import unicodedata
from typing import Any, Iterable

from bio_ce.core.models import MemoryNotFoundError
from bio_ce.spaces import Space

MOVE_LIMIT = 30
MOVE_WINDOW = timedelta(hours=1)
_TRAILING = re.compile(r"[.。!?！？…]+$")


def normalize_text(text: str) -> str:
    """The narrow "same text" rule (owner 2026-11-24): NFKC, runs of whitespace and surrounding whitespace, and
    full stops / question and exclamation marks / ellipses at the very end are ignored; case and every other symbol
    count ("-R" and "-r", "C++" and "C", "1.0" and "10" differ)."""
    value = " ".join(unicodedata.normalize("NFKC", str(text or "")).split())
    return _TRAILING.sub("", value).rstrip()


def same_text(title: str, content: str | None, other_title: str, other_content: str | None) -> bool:
    return (normalize_text(title), normalize_text(content or "")) == (normalize_text(other_title),
                                                                       normalize_text(other_content or ""))


def find_same(store, space: Space, title: str, content: str | None) -> str | None:
    """A current memory in ``space`` with the same text, or None."""
    query = " ".join(part for part in (title, content or "") if part)[:4000]
    for hit in store.search(space.curated, query, limit=10):
        try:
            other = store.read(space.curated, hit.memory_id)
        except MemoryNotFoundError:
            continue
        if same_text(title, content, other.title, other.content):
            return other.memory_id
    return None


def move_memories(store, control, *, connection_id: str | None, source: Space, target: Space,
                  memory_ids: Iterable[str], marked: set[str] | frozenset = frozenset()) -> dict[str, Any]:
    """Move what can be moved and say what was not (the caller checked access, Personal and the limit)."""
    moved, already, refused, missing = [], [], [], []
    for memory_id in dict.fromkeys(memory_ids):
        if memory_id in marked:
            refused.append({"memory_id": memory_id, "code": "marked_wrong",
                            "reason": "The user marked this memory wrong; ask the user first (bio_memory_pending)."})
            continue
        try:
            current = store.read(source.curated, memory_id)
        except MemoryNotFoundError:
            missing.append(memory_id)
            continue
        twin = find_same(store, target, current.title, current.content)
        if twin is not None:
            already.append({"memory_id": memory_id, "existing_id": twin})
            continue
        if store.move(source.curated, target.curated, [memory_id]) != 1:
            missing.append(memory_id)
            continue
        move_id = control.record_space_move(memory_id=memory_id, source=source.curated, target=target.curated,
                                            connection_id=connection_id)
        moved.append({"memory_id": memory_id, "move_id": move_id})
    return {"status": "done", "moved": moved, "already_in_target": already, "refused": refused,
            "not_found": missing}


def undo_move(store, control, move_id: str, *, connection_id: str | None = None) -> dict[str, Any]:
    """Move it back, as a new move row that names the one it undoes. Refused when the memory has moved since or is
    gone; a second undo says so."""
    row = control.space_move(move_id)
    if row is None:
        return {"status": "rejected", "code": "unknown_move"}
    if row["undone_by"]:
        return {"status": "already_undone", "undone_by": row["undone_by"]}
    from bio_ce.core.models import MemoryScope

    here = MemoryScope(row["to_project"], row["to_namespace"])
    back = MemoryScope(row["from_project"], row["from_namespace"])
    try:
        store.read(here, row["memory_id"])
    except MemoryNotFoundError:
        return {"status": "rejected", "code": "moved_since"}
    if store.move(here, back, [row["memory_id"]]) != 1:
        return {"status": "rejected", "code": "moved_since"}
    new_id = control.record_space_move(memory_id=row["memory_id"], source=here, target=back,
                                       connection_id=connection_id, undoes=move_id)
    return {"status": "undone", "move_id": new_id}


def new_move_id() -> str:
    return f"move_{secrets.token_hex(8)}"
