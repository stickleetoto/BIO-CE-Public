# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The space list an AI tool gets (v0.5 V2, owner 2026-11-24; BIO_CE_V05_MODEL.md §6.4).

Name, description, kind (always / project / personal) and how many memories, for the spaces this connection may
read. The server instructions and the session-start hook show at most ``LIST_LIMIT`` (always first, then the
folder's project space, then by count) with descriptions cut at ``DESCRIPTION_LIMIT``; ``bio_space_list`` gives all.
Personal is listed only when the connection may read it, without a count.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping

from bio_ce.core.models import MemoryScope
from bio_ce.spaces import PERSONAL_SPACE, Space

LIST_LIMIT = 20
DESCRIPTION_LIMIT = 80


@dataclass(frozen=True, slots=True)
class SpaceEntry:
    space: Space
    aliases: tuple[str, ...]
    can_read: bool
    can_write: bool
    count: int | None  # None for Personal (its size is not shown to an AI tool)

    @property
    def kind(self) -> str:
        return self.space.recall_kind

    def as_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {"name": self.space.display_name, "description": self.space.description,
                                  "aliases": list(self.aliases), "kind": self.kind, "can_read": self.can_read,
                                  "can_write": self.can_write}
        if self.count is not None:
            result["count"] = self.count
        return result


def readable(control, connection_id: str) -> list[tuple[Space, bool, bool]]:
    """(space, can_read, can_write) for every space this connection may read, Personal last."""
    found = []
    for space in (*control.spaces(), PERSONAL_SPACE):
        can_read, can_write = control.space_access(connection_id, space)
        if can_read:
            found.append((space, bool(can_read), bool(can_write)))
    return found


def entries(spaces: Iterable[tuple[Space, bool, bool]], aliases: Mapping[str, Iterable[str]],
            count: Callable[[MemoryScope], int]) -> list[SpaceEntry]:
    result = []
    for space, can_read, can_write in spaces:
        number = None if space.is_personal else count(space.curated)
        result.append(SpaceEntry(space, tuple(aliases.get(space.space_id, ())), can_read, can_write, number))
    return result


def ordered(items: Iterable[SpaceEntry], *, folder_space_id: str | None = None) -> list[SpaceEntry]:
    def key(entry: SpaceEntry):
        kind = entry.kind
        rank = 0 if kind == "always" else 1 if entry.space.space_id == folder_space_id else \
            3 if kind == "personal" else 2
        return (rank, -(entry.count or 0), entry.space.display_name.casefold())
    return sorted(items, key=key)


def describe(items: Iterable[SpaceEntry], *, folder_space_id: str | None = None,
             limit: int = LIST_LIMIT) -> list[str]:
    """Lines for the instructions and the hook; empty when there is only General."""
    listed = ordered(items, folder_space_id=folder_space_id)
    if len(listed) <= 1:
        return []
    lines = ["BIO CE spaces (save a memory into the space it belongs to; pass space=<name>):"]
    for entry in listed[:limit]:
        if entry.kind == "personal":
            lines.append(f"- {entry.space.display_name} — personal: only when the user raises a personal matter")
            continue
        description = entry.space.description
        if len(description) > DESCRIPTION_LIMIT:
            description = description[: DESCRIPTION_LIMIT - 1].rstrip() + "…"
        also = f" (also: {', '.join(entry.aliases)})" if entry.aliases else ""
        lines.append(f"- {entry.space.display_name}{also} — {entry.kind} — {entry.count} memories"
                     + (f" — {description}" if description else ""))
    if len(listed) > limit:
        lines.append(f"- …and {len(listed) - limit} more spaces: call bio_space_list for all of them.")
    return lines
