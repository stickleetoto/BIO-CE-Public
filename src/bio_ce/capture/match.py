# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The quick check of a captured candidate against existing memories (design R2 §7.3a, owner 2026-11-20).

Before a candidate is shown, it is compared with the memories the search found for it (the same space). The quick
check decides only the cases that are certain from the letters; everything else goes to the user with the search
results (Q1: in v0.4.5 the user judges, not the host AI).

Direction decides (Q3):

- the candidate says the same or less than a memory -> ``EXISTS`` (no candidate is made);
- a memory is said inside the candidate, which says more -> ``UPDATE`` (an update suggestion, so what the candidate
  adds is never thrown away);
- otherwise, when the texts read alike (``similarity`` at least ``DUPLICATE_THRESHOLD``): if the candidate only
  leaves words out, ``EXISTS``; if it only adds words, ``UPDATE``; if words were changed, nothing is decided. A
  changed word is how a different fact looks ("meets" / "deploys" on Fridays), and the quick check must never take
  a different fact for one already there (Q4, a release blocker).

v0.4.4's ``memory_policy.decide_create`` (the MCP write path) is not changed (Q1): it still calls a near copy that
adds a word a duplicate.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from bio_ce.memory_policy import DUPLICATE_THRESHOLD, normalize, similarity

EXISTS = "exists"
UPDATE = "update"
MIN_CHARS = 12  # a word or two inside a memory says nothing to compare (the import check's length)


@dataclass(frozen=True, slots=True)
class QuickMatch:
    kind: str  # EXISTS or UPDATE
    memory_id: str
    judged_by: str = "quick"  # who decided (Q5): "quick", "user", or "host_ai" (v0.5)


def _judge(candidate: str, title: str, content: str) -> str | None:
    mine, theirs = normalize(candidate), normalize(content)
    whole = normalize(f"{title}\n{content}")
    if len(mine) < MIN_CHARS or not theirs:
        return None
    if mine == theirs or mine in whole:
        return EXISTS
    if theirs in mine:
        return UPDATE  # the memory and more
    if similarity(candidate, f"{title}\n{content}") < DUPLICATE_THRESHOLD:
        return None
    my_words, their_words = set(mine.split()), set(theirs.split())
    if my_words <= their_words:
        return EXISTS  # it leaves words out, says nothing new
    if their_words <= my_words:
        return UPDATE  # it only adds words
    return None  # words were changed: maybe a different fact; the user judges


def quick_match(title: str, content: str, existing: Iterable[tuple[str, str, str]]) -> QuickMatch | None:
    """``existing``: ``(memory_id, title, content)`` of the memories the search found, best first. ``EXISTS`` for
    any of them wins over ``UPDATE``; among the same kind the first one is named. None: nothing certain."""
    update: QuickMatch | None = None
    for memory_id, their_title, their_content in existing:
        kind = _judge(content, their_title, their_content or "")
        if kind == EXISTS:
            return QuickMatch(EXISTS, memory_id)
        if kind == UPDATE and update is None:
            update = QuickMatch(UPDATE, memory_id)
    return update


__all__ = ["EXISTS", "MIN_CHARS", "QuickMatch", "UPDATE", "quick_match"]
