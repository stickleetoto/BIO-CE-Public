# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The person's "wrong" flag on a memory and the one question an AI asks about it (LLM-only stage 1, owner
2026-11-22).

- A flag is in force while it is open and the memory's current revision is the one flagged: any later revision (the
  AI fixed it, or the person went back to an earlier version) ends it without a write here.
- A memory under a flag in force is left out of every connection's recall: search and the session hooks. Reading it
  by its id still works and says it is flagged, so the AI that asks can fix it.
- One question per conversation at most, the current topic first (``pick``). The question says what the person
  marked and asks the user what is right; the fix goes through bio_memory_update like any other change.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

from bio_ce.core.models import MemoryNotFoundError, MemoryRevision, MemoryScope

QUESTION = ("The user marked this BIO CE memory wrong. When it fits the conversation, ask the user (once) what is "
            "right, then fix it with bio_memory_update (or, if the user says it is right after all, call "
            "bio_memory_resolve_flag with outcome 'kept'). Do not rely on it until then.")
_WORD = re.compile(r"\w{3,}", re.UNICODE)


def in_force(control, store, flags: Iterable[Mapping[str, Any]] | None = None) -> dict[str, dict[str, Any]]:
    """Open flags still in force, by memory id, each with its memory's current revision under ``revision``."""
    found: dict[str, dict[str, Any]] = {}
    for flag in (flags if flags is not None else control.open_flags()):
        scope = MemoryScope(str(flag["project"]), str(flag["namespace"]))
        try:
            current = store.read(scope, str(flag["memory_id"]))
        except (MemoryNotFoundError, ValueError):
            continue
        if current.revision_id == flag["revision_id"]:
            found[str(flag["memory_id"])] = {**dict(flag), "revision": current}
    return found


def flagged_ids(control, store) -> set[str]:
    """Memory ids no connection recalls now. Never raises: without the control file nothing is left out."""
    if control is None:
        return set()
    try:
        return set(in_force(control, store))
    except Exception:  # noqa: BLE001 - recall goes on without the flags rather than failing
        return set()


def pick(found: Mapping[str, Mapping[str, Any]], topic: str = "") -> dict[str, Any] | None:
    """The one flag to ask about: the one sharing the most words with ``topic``, else the oldest."""
    if not found:
        return None
    words = {word.casefold() for word in _WORD.findall(topic or "")}

    def score(flag: Mapping[str, Any]) -> tuple[int, str]:
        revision: MemoryRevision = flag["revision"]
        text = f"{revision.title} {revision.content or ''} {flag.get('note') or ''}".casefold()
        shared = sum(1 for word in words if word in text)
        return (-shared, str(flag.get("created_at") or ""))
    return dict(min(found.values(), key=score))


def item(flag: Mapping[str, Any]) -> dict[str, Any]:
    """What an AI is given for one question."""
    revision: MemoryRevision = flag["revision"]
    return {"kind": "wrong", "memory_id": revision.memory_id, "revision_id": revision.revision_id,
            "title": revision.title, "content": revision.content, "note": str(flag.get("note") or ""),
            "question": QUESTION}


__all__ = ["QUESTION", "flagged_ids", "in_force", "item", "pick"]
