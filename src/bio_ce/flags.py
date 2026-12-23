# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The person's "wrong" flag on a memory and the one question an AI asks about it (LLM-only stage 1, owner
2026-11-22).

- A mark is in force while it is open and the memory is in use (owner, dev9 review: a new revision does not end it;
  only the person can clear the mark in the app). An AI cannot change or retract a marked memory.
- A memory under a flag in force is left out of every connection's recall: search and the session hooks. Reading it
  by its id still works and says it is flagged, so the AI can ask about it.
- One question per conversation at most, the current topic first (``pick``). The question says what the person
  marked and asks what is right. A conversational answer never clears the mark.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any, Iterable, Mapping

from bio_ce.core.models import MemoryNotFoundError, MemoryRevision, MemoryScope

FLAG_NEXT_STEP = ("Ask the user to open BIO CE → Memories and review the marked memory. "
                  "Only the user can choose Clear the mark. Leave it marked if it is still wrong.")
QUESTION = ("The user marked this BIO CE memory wrong. Ask once what is right when it fits. "
            "Do not rely on it. Only the user can clear the mark in BIO CE → Memories.")
REFUSED = ("The user marked this memory wrong. Check bio_memory_pending before asking about it once. "
           + FLAG_NEXT_STEP)
_WORD = re.compile(r"\w{3,}", re.UNICODE)


def in_force(control, store, flags: Iterable[Mapping[str, Any]] | None = None, *,
             readable: Iterable[tuple[str, str]] | None = None) -> dict[str, dict[str, Any]]:
    """A mark follows its ID. The location when it was created is never a grant."""
    found: dict[str, dict[str, Any]] = {}
    for flag in (flags if flags is not None else control.open_flags()):
        key = str(flag["memory_id"])
        location = store.location(key)
        if location is None or (readable is not None and location not in readable):
            continue
        scope = MemoryScope(*location)
        try:
            current = store.read(scope, key)
        except MemoryNotFoundError:
            continue  # Retracted, gone or moved. The caller also fences concurrent changes.
        found[key] = {**flag, "project": scope.project, "namespace": scope.namespace, "revision": current}
    return found


def is_marked(control, store, memory_id: str) -> bool:
    """A failed query must not turn into permission to change a memory."""
    return memory_id in flagged_ids(control, store)


def flagged_ids(control, store) -> set[str]:
    """Exclusion needs no text. A connection without a control file has no marks by design."""
    return {row["memory_id"] for row in control.open_flags()} if control is not None else set()


def askable(control, connection_id: str | None,
            found: Mapping[str, Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Questions require a resolved current revision in a presently readable space."""
    if control is None or not connection_id or not found:
        return {}
    try:
        readable = control.readable_scopes(connection_id)
        return {key: dict(flag) for key, flag in found.items()
                if isinstance(row := flag.get("revision"), MemoryRevision) and row.memory_id == key
                and (row.scope.project, row.scope.namespace) in readable
                and (row.scope.project, row.scope.namespace) == (flag["project"], flag["namespace"])}
    except Exception:
        return {}


QUESTIONS_FILE = "questions.json"


def mark_key(flag: Mapping[str, Any]) -> str:
    # No raw identifiers or content in the bounded hook sidecar.
    from bio_ce.recalls import session_hash

    return "mark-" + session_hash(f"{flag['flag_id']}:{flag['created_at']}:{flag['memory_id']}")


def question_notes(path: Path) -> dict[str, str]:
    try:
        asked = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(asked, dict):
            return {key: value for key, value in asked.items() if isinstance(value, str)}
    except (OSError, ValueError):
        pass
    return {}


def pick(found: Mapping[str, Mapping[str, Any]], topic: str = "") -> dict[str, Any] | None:
    """The one flag to ask about: the one sharing the most words with ``topic``, else the oldest."""
    found = {key: flag for key, flag in found.items() if not flag.get("asked_at")}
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
            "flagged_revision_id": flag["revision_id"], "current_evidence": False,
            "title": revision.title, "content": revision.content, "question": QUESTION}


__all__ = ["FLAG_NEXT_STEP", "QUESTION", "REFUSED", "askable", "flagged_ids", "in_force", "is_marked", "item", "pick"]
