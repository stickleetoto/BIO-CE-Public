# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Moving memories between spaces (v0.5 V2, owner 2026-11-24; BIO_CE_V05_MODEL.md §6.1).

A move changes only where a memory lives: no new revision, text and history stay. Each moved memory is one row in
``space_moves`` (control.sqlite3), so it shows in the history and can be undone. Rules:

- out of Personal only the person moves (the caller refuses an AI tool); into Personal needs Personal write access;
- a memory marked wrong is not moved (the mark follows the memory ID);
- when the same text (``same_text``) is already in the target space the memory is not moved (both stay);
- no count limit (owner 2026-11-30: the hourly move brake, M3, was removed).
"""

from __future__ import annotations

from dataclasses import dataclass
import secrets
from typing import Any, Callable, Iterable

from bio_ce.core.models import MemoryNotFoundError, SnapshotChangedError, utc_now
from bio_ce.exact_candidates import _generation
from bio_ce.memory_policy import normalize_same, same_text
from bio_ce.spaces import Space


@dataclass(frozen=True)
class MoveLookup:
    """One call on one handle. Keep references only, never an authority or visibility decision."""

    generation: tuple
    observed: str
    expires: str | None
    revisions: dict[str, str]
    matches: dict[str, tuple[tuple[str, str], ...]]

    def check_time(self):
        now = utc_now()
        if now < self.observed or (self.expires is not None and now >= self.expires):
            raise SnapshotChangedError()


def prepare_move(store, source: Space, target: Space, memory_ids: Iterable[str]) -> MoveLookup:
    """Rank outside the writer locks. Fence misses as well as hits against commits and validity changes."""
    generation = _generation(store)
    observed = utc_now()
    revisions, matches = {}, {}
    expires = None
    for key in dict.fromkeys(memory_ids):
        try:
            current = store.read(source.curated, key)
        except MemoryNotFoundError:
            continue
        revisions[key] = current.revision_id
        # An earlier member can become a target candidate for a later member.
        # Its validity can change even while the destination is still empty.
        for bound in (current.valid_from, current.valid_until):
            if bound is not None and bound > observed and (expires is None or bound < expires):
                expires = bound
        query = " ".join(part for part in (current.title, current.content or "") if part)[:4000]
        candidates = []
        for hit in store.search(target.curated, query, limit=10, valid_at=observed):
            try:
                other = store.read(target.curated, hit.memory_id)
            except MemoryNotFoundError:
                raise SnapshotChangedError() from None
            if other.revision_id != hit.revision_id:
                raise SnapshotChangedError()
            if same_text(current.title, current.content, other.title, other.content):
                candidates.append((other.memory_id, other.revision_id))
        matches[key] = tuple(candidates)

    # A future head can become searchable without a write. Expiry can change the first ten hits too.
    # Read just the two time bounds once per batch, outside BEGIN IMMEDIATE.
    with store._read_transaction():
        bounds = store._connection.execute(
            """SELECT MIN(CASE WHEN r.valid_from > ? THEN r.valid_from END),
                      MIN(CASE WHEN r.valid_until > ? THEN r.valid_until END)
               FROM memories m JOIN revisions r
                 ON r.revision_id=m.current_revision_id AND r.memory_id=m.memory_id
               WHERE m.project=? AND m.namespace=? AND r.kind IN ('assertion','revision')""",
            (observed, observed, target.curated.project, target.curated.namespace)).fetchone()
    expires = min((stamp for stamp in (*bounds, expires) if stamp is not None), default=None)
    return MoveLookup(generation, observed, expires, revisions, matches)


def _prepared_twin(store, space, current, lookup, placed, visible):
    # Earlier successful moves in this batch were absent from the original search.
    candidates = lookup.matches[current.memory_id]
    earlier = placed.get((normalize_same(current.title), normalize_same(current.content)))
    if earlier is not None:
        candidates = (*candidates, earlier)
    for key, expected in candidates:
        try:
            other = store.read(space.curated, key)
        except MemoryNotFoundError:
            raise SnapshotChangedError() from None
        if other.revision_id != expected:
            raise SnapshotChangedError()
        if ((other.valid_from is None or other.valid_from <= lookup.observed)
                and (other.valid_until is None or lookup.observed < other.valid_until)
                and (visible is None or visible(space, other))):
            return key
    return None


def normalize_text(text: str) -> str:
    """The narrow "same text" rule, shared with writes and imports (memory_policy.normalize_same)."""
    return normalize_same(text)


def find_same(store, space: Space, title: str, content: str | None, *,
              visible: Callable | None = None) -> str | None:
    """A current memory in ``space`` with the same text, or None."""
    query = " ".join(part for part in (title, content or "") if part)[:4000]
    for hit in store.search(space.curated, query, limit=10):
        try:
            other = store.read(space.curated, hit.memory_id)
        except MemoryNotFoundError:
            continue
        if same_text(title, content, other.title, other.content) and (visible is None or visible(space, other)):
            return other.memory_id
    return None


def move_memories(store, control, *, connection_id: str | None, source: Space, target: Space,
                  memory_ids: Iterable[str], marked: set[str] | frozenset = frozenset(),
                  visible: Callable | None = None, lookup: MoveLookup | None = None) -> dict[str, Any]:
    """Move what can be moved and say what was not (the caller checked access, Personal and the limit)."""
    if lookup is not None:
        # BEGIN IMMEDIATE now excludes any later peer writes. Never replay a changed source.
        if _generation(store) != lookup.generation:
            raise SnapshotChangedError()
        lookup.check_time()
    placed = {}
    moved, already, refused, missing = [], [], [], []
    for memory_id in dict.fromkeys(memory_ids):
        try:
            current = store.read(source.curated, memory_id)
        except MemoryNotFoundError:
            if lookup is not None and memory_id in lookup.revisions:
                raise SnapshotChangedError() from None
            missing.append(memory_id)
            continue
        if lookup is not None and lookup.revisions.get(memory_id) != current.revision_id:
            raise SnapshotChangedError()
        if memory_id in marked:
            refused.append({"memory_id": memory_id, "code": "marked_wrong",
                            "reason": "The user marked this memory wrong; ask the user first (bio_memory_pending)."})
            continue
        if visible is not None and not visible(source, current):
            missing.append(memory_id)
            continue
        if lookup is None:
            twin = find_same(store, target, current.title, current.content, visible=visible)
        else:
            twin = _prepared_twin(store, target, current, lookup, placed, visible)
        if twin is not None:
            already.append({"memory_id": memory_id, "existing_id": twin})
            continue
        if store.move(source.curated, target.curated, [memory_id]) != 1:
            missing.append(memory_id)
            continue
        move_id = control.record_space_move(memory_id=memory_id, source=source.curated, target=target.curated,
                                            connection_id=connection_id)
        moved.append({"memory_id": memory_id, "move_id": move_id})
        if lookup is not None:
            placed[normalize_same(current.title), normalize_same(current.content)] = (memory_id, current.revision_id)
    if lookup is not None:
        lookup.check_time()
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
