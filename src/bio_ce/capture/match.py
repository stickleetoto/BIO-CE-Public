# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The quick check of a captured candidate against existing memories (design R2 §7.3a, owner 2026-11-20).

Before a candidate is shown, it is compared with the memories the search found for it (the same space). The quick
check decides only the cases that are certain from the words; everything else goes to the user with the search
results (Q1: in v0.4.5 the user judges, not the host AI).

Direction decides (Q3), and "inside" means a contiguous run of words (owner, 2026-11-20; release-blocking), never a
set of words: "cats more than dogs" and "dogs more than cats" have the same words.

- the candidate's words are a contiguous run of a memory's words -> ``EXISTS`` (no candidate is made);
- a memory's words are a contiguous run of the candidate's, which says more -> ``UPDATE`` (an update suggestion, so
  what the candidate adds is never thrown away);
- otherwise nothing is decided.

A negation on one side only ("커피를 안 마신다" / "커피를 마신다", "never" / no "never") holds every decision for
the user, whatever the words: the quick check must never take a different fact for one already there (Q4).

v0.4.4's ``memory_policy.decide_create`` (the MCP write path) is not changed (Q1).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import re
from typing import Iterable

from bio_ce.memory_policy import normalize

EXISTS = "exists"
UPDATE = "update"
MIN_CHARS = 12  # a word or two inside a memory says nothing to compare (the import check's length)

# Negation markers. English on the text as typed (normalize() splits "doesn't" into "doesn" and "t"); Korean on
# normalized words: a whole word (안, 못, 마), a prohibitive 말다 form at the start of a word (말고, 말라고, 마세요),
# or a negative predicate inside a word (않는다, 없다, 아니다).
_NEGATION_EN = re.compile(r"\b(?:not|no|never|nor|none|nothing|without|cannot)\b|n['’]t\b", re.IGNORECASE)
_KO_WORDS = frozenset({"안", "못", "마"})
_KO_STARTS = ("말고", "말자", "말아", "말라", "마라", "마세요", "마십시오")
_KO_INSIDE = ("않", "없", "아니", "아닌", "아님")


@dataclass(frozen=True, slots=True)
class QuickMatch:
    kind: str  # EXISTS or UPDATE
    memory_id: str
    judged_by: str = "quick"  # who decided (Q5): "quick", "user", or "host_ai" (v0.5)


def negations(text: str) -> Counter:
    """How many of each negation marker ``text`` has (compared, not interpreted)."""
    found = Counter(match.group(0).casefold().replace("’", "'") for match in _NEGATION_EN.finditer(text))
    for word in normalize(text).split():
        if word in _KO_WORDS:
            found[word] += 1
        elif word.startswith(_KO_STARTS):
            found["말-"] += 1
        for part in _KO_INSIDE:
            if part in word:
                found[part] += 1
    return found


def _inside(run: list[str], words: list[str]) -> bool:
    """``run`` appears in ``words`` as a contiguous run of whole words."""
    size = len(run)
    return 0 < size <= len(words) and any(words[start:start + size] == run for start in range(len(words) - size + 1))


def _judge(candidate: str, title: str, content: str) -> str | None:
    mine, theirs = normalize(candidate).split(), normalize(content).split()
    if len(" ".join(mine)) < MIN_CHARS or not theirs:
        return None
    if negations(candidate) != negations(content):
        return None  # a negation on one side only: maybe the opposite fact; the user judges
    if mine == theirs or _inside(mine, theirs) or _inside(mine, normalize(title).split()):
        return EXISTS
    if len(mine) > len(theirs) and _inside(theirs, mine):
        return UPDATE  # the memory and more
    return None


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


__all__ = ["EXISTS", "MIN_CHARS", "QuickMatch", "UPDATE", "negations", "quick_match"]
