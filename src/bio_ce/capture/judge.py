# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The duplicate check of a capture candidate (design R2 §7.3a, owner's Q1-Q5 of 2026-11-20), the part before a card.

For one candidate (a sentence found in a conversation) and its space:

1. **Look up the similar ones:** a search of the space's memories and its inbox with the candidate's words, the five
   with the most topic overlap (``curation.topic_overlap``) kept, each with that number.
2. **Quick check** (``capture.match.quick_match``, contiguous word runs, a one-sided negation holds) over those:
   candidate ⊆ memory is **already there** and needs no card (``judged_by`` = ``quick``); memory ⊆ candidate is
   **an update** of that memory, shown first on the card with "Update this memory" as the main button.
3. Otherwise the user judges on the card (``judged_by`` = ``user``). The top one is shown **open** with "A similar
   memory exists" when its overlap reaches ``RELATED`` (0.45, the related-card line of §7.3: no new number, Q2);
   the others stay folded. "Update this memory" is the main button from ``TOPIC_THRESHOLD`` (0.6) up, as in §7.3.

Nothing here writes. The card's choice is a ``Judgement``; saving it (``CaptureService.approve``, stage C4) puts
``Judgement.flags()`` in the candidate's ``flags_json`` and ``Judgement.provenance()`` in the approved memory's
source metadata (Q5). Host-AI judging (``host_ai``) is v0.5 (Q1).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from bio_ce.capture.match import EXISTS, UPDATE, quick_match
from bio_ce.curation import TOPIC_THRESHOLD, _keywords, topic_overlap
from bio_ce.inbox import inbox_scope
from bio_ce.spaces import Space

NEW = "new"
KINDS = (EXISTS, UPDATE, NEW)
QUICK, USER, HOST_AI = "quick", "user", "host_ai"
JUDGES = (QUICK, USER, HOST_AI)
RELATED = 0.45  # §7.3: from here a candidate is "related" to a memory (curation.UPDATE_LOW)
SHOWN = 5  # how many similar ones a card carries
_LOOKED_AT = 10  # search hits per scope before the overlap picks the five


@dataclass(frozen=True, slots=True)
class Similar:
    memory_id: str
    revision_id: str
    title: str
    content: str
    overlap: float  # topic overlap with the candidate, 0 to 1
    inbox: bool = False  # an inbox item, not a memory


@dataclass(frozen=True, slots=True)
class Judgement:
    """What was decided about one candidate, and by whom."""

    kind: str  # EXISTS | UPDATE | NEW
    judged_by: str  # QUICK | USER | HOST_AI
    memory_id: str | None = None  # the memory it is already in, or the one to update
    revision_id: str | None = None  # that memory's revision when it was judged (an update checks it is unchanged)
    inbox: bool = False
    title: str = ""  # the text to save (an update or a new memory), as the user left it on the card
    content: str = ""

    def __post_init__(self) -> None:
        if self.kind not in KINDS or self.judged_by not in JUDGES:
            raise ValueError("unknown judgement")
        if self.kind != NEW and not self.memory_id:
            raise ValueError("an existing or updated memory needs its ID")

    def flags(self) -> list[str]:
        """For the candidate's ``flags_json`` (§7.3a: ``judged_by_user`` and the like)."""
        return [f"judged_by_{self.judged_by}"]

    def provenance(self) -> dict[str, str]:
        """For the approved memory's source metadata (Q5): who judged, and what."""
        found = {"judged_by": self.judged_by, "judgement": self.kind}
        if self.memory_id and self.kind != NEW:
            found["related_memory_id"] = self.memory_id
        return found


@dataclass(frozen=True, slots=True)
class CardView:
    """What a candidate's card shows; ``quick`` set means no card (already there)."""

    similar: tuple[Similar, ...]
    expanded: bool  # the top one is shown open ("A similar memory exists")
    main: str  # the main button: UPDATE or NEW
    quick: Judgement | None = None  # the quick check's verdict, when it decided
    maybe_different: bool = False  # the open one is only loosely related: "may be a different fact" (§7.3)

    @property
    def needs_card(self) -> bool:
        return self.quick is None or self.quick.kind != EXISTS


def similar_memories(store, space: Space, title: str, content: str, *, limit: int = SHOWN) -> tuple[Similar, ...]:
    """The ``limit`` memories and inbox items of ``space`` with the most topic overlap with the candidate."""
    text = f"{title}\n{content}"
    query = _keywords(text)
    if not query:
        return ()
    found: dict[str, Similar] = {}
    for scope, inbox in ((space.curated, False), (inbox_scope(space.curated), True)):
        for hit in store.search(scope, query, limit=_LOOKED_AT):
            if hit.memory_id in found:
                continue
            try:
                revision = store.read(scope, hit.memory_id)  # the hit has a preview only; the quick check needs all
            except Exception:  # noqa: BLE001 - changed or gone since the search: leave it out
                continue
            overlap = topic_overlap(text, f"{revision.title}\n{revision.content or ''}")
            found.setdefault(revision.memory_id, Similar(revision.memory_id, revision.revision_id, revision.title,
                                                         revision.content or "", round(overlap, 3), inbox))
    # A hit that shares no word that matters (found by a stem or a common word) is not "similar" (self screen
    # check 2026-11-20: such hits filled "n more similar memories").
    ranked = sorted((item for item in found.values() if item.overlap > 0), key=lambda item: (-item.overlap, item.inbox))
    return tuple(ranked[:limit])


def card_view(store, space: Space, title: str, content: str, *,
              similar: Iterable[Similar] | None = None) -> CardView:
    """The quick check first, then what the card shows (module docstring)."""
    near = tuple(similar) if similar is not None else similar_memories(store, space, title, content)
    by_id = {item.memory_id: item for item in near}
    match = quick_match(title, content, ((item.memory_id, item.title, item.content) for item in near))
    if match is not None:
        item = by_id[match.memory_id]
        judgement = Judgement(match.kind, QUICK, item.memory_id, item.revision_id, item.inbox)
        if match.kind == EXISTS:
            return CardView(near, expanded=False, main=NEW, quick=judgement)
        first = (item,) + tuple(other for other in near if other.memory_id != item.memory_id)
        return CardView(first, expanded=True, main=UPDATE, quick=judgement)
    top = near[0].overlap if near else 0.0
    return CardView(near, expanded=top >= RELATED, main=UPDATE if top >= TOPIC_THRESHOLD else NEW,
                    maybe_different=RELATED <= top < TOPIC_THRESHOLD)


__all__ = ["CardView", "HOST_AI", "JUDGES", "Judgement", "KINDS", "NEW", "QUICK", "RELATED", "SHOWN", "Similar",
           "USER", "card_view", "similar_memories"]
