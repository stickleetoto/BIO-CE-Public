# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The person's "wrong" flag on a memory and the one question an AI asks about it (LLM-only stage 1, owner
2026-11-22).

- A mark is in force while it is open and the memory is in use (owner, dev9 review: a new revision does not end it;
  only resolving does — the user says it is right, a fixed revision replaces it, it is retracted — or the person
  clearing it). An AI's ordinary update of a marked memory is refused until the user was asked.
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
            "right, then call bio_memory_resolve_flag: outcome 'fixed' with the corrected text, 'kept' if the user "
            "says it is right after all, or 'retract' if it should go. Do not rely on it until then.")
REFUSED = ("The user marked this memory wrong. Ask the user about it first (bio_memory_pending), then use "
           "bio_memory_resolve_flag to fix, keep, or retract it.")
_WORD = re.compile(r"\w{3,}", re.UNICODE)


def in_force(control, store, flags: Iterable[Mapping[str, Any]] | None = None) -> dict[str, dict[str, Any]]:
    """Open flags still in force, by memory id, each with its memory's current revision under ``revision``."""
    found: dict[str, dict[str, Any]] = {}
    for flag in (flags if flags is not None else control.open_flags()):
        scope = MemoryScope(str(flag["project"]), str(flag["namespace"]))
        try:
            current = store.read(scope, str(flag["memory_id"]))
        except (MemoryNotFoundError, ValueError):
            continue  # retracted or gone: not recalled anyway
        found[str(flag["memory_id"])] = {**dict(flag), "revision": current}
    return found


def is_marked(control, store, memory_id: str) -> bool:
    """Whether ``memory_id`` is under a mark in force. Never raises (no control file: no mark)."""
    if control is None:
        return False
    try:
        flags = [flag for flag in control.open_flags() if flag["memory_id"] == memory_id]
        return bool(flags) and memory_id in in_force(control, store, flags)
    except Exception:  # noqa: BLE001
        return False


def flagged_ids(control, store) -> set[str]:
    """Memory ids no connection recalls now. Never raises: without the control file nothing is left out."""
    if control is None:
        return set()
    try:
        return set(in_force(control, store))
    except Exception:  # noqa: BLE001 - recall goes on without the flags rather than failing
        return set()


def askable(control, connection_id: str | None,
            found: Mapping[str, Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Security fix (owner 2026-12-19; v1.1.2, v1.2): the flags in ``found`` this connection may be asked about: only those on a memory in
    a scope it may read the ordinary way (ControlStore.readable_scopes). Narrowed before one is chosen, so a memory it
    may not read is never chosen, never noted as asked, and never uses the conversation's one question. Never raises:
    anything unclear (no control file, no connection, a failure) gives none."""
    if control is None or not connection_id or not found:
        return {}
    try:
        readable = control.readable_scopes(connection_id)
        return {memory_id: dict(flag) for memory_id, flag in found.items()
                if (str(flag["project"]), str(flag["namespace"])) in readable}
    except Exception:  # noqa: BLE001 - no question rather than a question the connection may not see
        return {}


def pick(found: Mapping[str, Mapping[str, Any]], topic: str = "") -> dict[str, Any] | None:
    """The one flag to ask about: the one sharing the most words with ``topic``, else the oldest."""
    if not found:
        return None
    words = {word.casefold() for word in _WORD.findall(topic or "")}

    def score(flag: Mapping[str, Any]) -> tuple[int, str]:
        revision: MemoryRevision = flag["revision"]
        text = f"{revision.title} {revision.content or ''}".casefold()
        shared = sum(1 for word in words if word in text)
        return (-shared, str(flag.get("created_at") or ""))
    return dict(min(found.values(), key=score))


def item(flag: Mapping[str, Any]) -> dict[str, Any]:
    """What an AI is given for one question."""
    revision: MemoryRevision = flag["revision"]
    return {"kind": "wrong", "memory_id": revision.memory_id, "revision_id": revision.revision_id,
            "title": revision.title, "content": revision.content, "question": QUESTION}


__all__ = ["QUESTION", "REFUSED", "askable", "flagged_ids", "in_force", "is_marked", "item", "pick"]
