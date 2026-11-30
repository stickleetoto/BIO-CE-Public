# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Undo what one AI connection moved in a period (owner 2026-11-30, for dev6).

It sits beside "undo what one tool wrote" (bio_ce.bulk_revert), which works on revisions; a move makes no revision,
so the moves need their own pass. ``preview`` takes every move the connection made in ``start`` <= moved_at < ``end``
(not its undos), newest first, and says for each:

- ``undo``: the memory is where that move put it (counting the undos before it in this pass), so it goes back;
- ``skipped``: ``already_undone`` (someone undid it), ``moved_since`` (moved on, by anyone, or deleted since).

It also names the spaces the connection created in the period that would hold no current memory afterwards, counting
the memory changes undone in the same pass too (dev7); those are archived (their deleted memories stay in the file,
and bringing one back un-archives the space). Nothing changes until ``apply``, which makes an
automatic backup, undoes each move through bio_ce.space_moves.undo_move (a new move row naming the one it undoes, by
the person: no revision, text and history stay) and archives the spaces that are empty then. There is no undo of
this undo (owner): each memory's moves stay in its history and can still be moved by hand.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from bio_ce.core.models import MemoryNotFoundError, MemoryScope

UNDO, SKIPPED = "undo", "skipped"
ALREADY_UNDONE, MOVED_SINCE = "already_undone", "moved_since"


@dataclass
class MovePlan:
    connection_id: str
    start: str
    end: str
    items: list[dict[str, Any]] = field(default_factory=list)
    archive: list[dict[str, Any]] = field(default_factory=list)


def _stamp(value) -> str:
    if isinstance(value, datetime):
        value = value.astimezone(timezone.utc).isoformat(timespec="microseconds")
    return str(value).replace("+00:00", "Z")


def _current_at(store, memory_id: str) -> tuple[str, str] | None:
    """Where a memory lives now, only while it is current (a deleted one is not)."""
    location = store.location(memory_id)
    if location is None:
        return None
    try:
        store.read(MemoryScope(*location), memory_id)
    except MemoryNotFoundError:
        return None
    return location


def preview(store, control, connection_id: str, start, end, revisions=None) -> MovePlan:
    """``revisions``: the plan of the memory changes undone in the same pass (bio_ce.bulk_revert.preview), applied
    first. Owner 2026-11-30 (dev7): which spaces end up empty is decided from the final state of both, and this
    preview is that calculation, so what it lists is what ``apply`` archives."""
    plan = MovePlan(connection_id, _stamp(start), _stamp(end))
    # Each touched memory: (where it is, whether it is current), now and as the pass leaves it.
    start_state: dict[str, tuple[tuple[str, str] | None, bool]] = {}
    state: dict[str, tuple[tuple[str, str] | None, bool]] = {}

    def touch(memory_id: str) -> None:
        if memory_id not in state:
            location = store.location(memory_id)
            current = _current_at(store, memory_id) is not None
            start_state[memory_id] = state[memory_id] = (tuple(location) if location else None, current)

    from bio_ce.bulk_revert import RESTORE, RETRACT

    for item in getattr(revisions, "items", ()) or ():
        touch(item.memory_id)
        location, current = state[item.memory_id]
        if item.action == RETRACT:
            state[item.memory_id] = (location, False)
        elif item.action == RESTORE:
            state[item.memory_id] = ((item.scope.project, item.scope.namespace), True)
    for row in control.space_moves_by(connection_id, plan.start, plan.end):
        memory_id = row["memory_id"]
        touch(memory_id)
        here = (row["to_project"], row["to_namespace"])
        back = (row["from_project"], row["from_namespace"])
        title = ""
        try:
            now = _current_at(store, memory_id)
            if now is not None:
                title = store.read(MemoryScope(*now), memory_id).title
        except MemoryNotFoundError:
            pass
        item = {"move_id": row["move_id"], "memory_id": memory_id, "title": title, "from": back, "to": here,
                "moved_at": row["moved_at"]}
        location, current = state[memory_id]
        if row["undone_by"]:
            item.update(action=SKIPPED, reason=ALREADY_UNDONE)
        elif not current or location != here:
            item.update(action=SKIPPED, reason=MOVED_SINCE)
        else:
            item.update(action=UNDO)
            state[memory_id] = (back, True)  # an earlier move of the same memory in this pass starts from here
        plan.items.append(item)
    delta: dict[tuple[str, str], int] = {}
    for memory_id, (location, current) in state.items():
        before_location, before_current = start_state[memory_id]
        if before_current and before_location:
            delta[before_location] = delta.get(before_location, 0) - 1
        if current and location:
            delta[location] = delta.get(location, 0) + 1
    for space_id in dict.fromkeys(control.spaces_created_by(connection_id, plan.start, plan.end)):
        try:
            space = control.space(space_id)
        except Exception:  # noqa: BLE001 - a space that is gone has nothing to archive
            continue
        if getattr(space, "archived_at", None):
            continue
        key = (space.curated.project, space.curated.namespace)
        if store.count_current(space.curated) + delta.get(key, 0) <= 0:
            plan.archive.append({"id": space.space_id, "name": space.display_name})
    return plan


def apply(store, control, plan: MovePlan) -> dict[str, Any]:
    """Undo the planned moves newest first, then archive the spaces that are empty now. Each move is checked again
    (``undo_move`` refuses one moved or deleted since); what fails is skipped and counted."""
    from bio_ce.space_moves import undo_move

    undone, skipped, archived = 0, 0, 0
    for item in plan.items:
        if item["action"] != UNDO:
            skipped += 1
            continue
        result = undo_move(store, control, item["move_id"], connection_id=None)
        if result.get("status") == "undone":
            undone += 1
        else:
            skipped += 1
    for entry in plan.archive:
        try:
            space = control.space(entry["id"])
        except Exception:  # noqa: BLE001
            continue
        if not getattr(space, "archived_at", None) and store.count_current(space.curated) == 0:
            control.archive_space(space.space_id)
            archived += 1
    control.record(host="bio-ce-desktop", connection_id=None, action="move-undo", outcome="done",
                   detail={"of_connection": plan.connection_id, "undone": undone, "skipped": skipped,
                           "archived": archived})
    return {"undone": undone, "skipped": skipped, "archived": archived}


__all__ = ["ALREADY_UNDONE", "MOVED_SINCE", "MovePlan", "SKIPPED", "UNDO", "apply", "preview"]
