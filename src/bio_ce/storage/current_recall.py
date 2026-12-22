# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Opt-in current FTS search. The ordinary and duplicate-detection paths are unchanged."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
import json

from bio_ce.core.models import MemoryScope, SearchHit
from bio_ce.project_state import Evidence
from bio_ce.retrieval.fts5 import CONTENT_WEIGHT, TITLE_WEIGHT, _recency, search_terms
from bio_ce.storage.replacement_store import ReplacementStore, _Changed
from bio_ce.storage.sqlite_store import SQLiteMemoryStore, _row_to_revision
from bio_ce.supersession import RankStatus, Refused


@dataclass(frozen=True, slots=True, repr=False)
class RecallResult:
    status: RankStatus
    rows: tuple[tuple[MemoryScope, SearchHit], ...] = ()
    total: int | None = None


class CurrentRecall:
    def __init__(self, store: SQLiteMemoryStore, links: ReplacementStore):
        if links._store is not store:
            raise Refused()
        self._store = store
        self._links = links

    def current(self, ref: Evidence) -> Evidence | None:
        """Explicit ID reads must not follow replacements."""
        return self._links.current(ref)

    def search_checked(
        self, scopes: Sequence[MemoryScope], query: str, *, limit: int = 10,
        exclude: Collection[str] = (), budget: int = 4096,
    ) -> RecallResult:
        """Count unique eligible terminals before cutting a page. Never certify a partial scan."""
        try:
            if (type(query) is not str or len(query) > 8192 or type(limit) is not int or not 1 <= limit <= 50
                    or type(budget) is not int or budget <= 0 or isinstance(exclude, str)):
                raise Refused()
            requested = frozenset(scopes)
            blocked = frozenset(exclude)
            if any(type(scope) is not MemoryScope for scope in requested) or any(
                    type(key) is not str for key in blocked):
                raise Refused()
            with self._links._read_view() as view:
                terms = search_terms(query)
                allowed = {}
                mapping = {}
                for ref in view.rights.readable:
                    if ref.space not in mapping:
                        mapping[ref.space] = view.scope_of(ref.space)
                    if mapping[ref.space] in requested and ref.memory_id not in blocked:
                        allowed[ref.memory_id] = ref
                entries = self._entries(view, allowed, terms, mapping)
                ranked = view.ranked(entries, budget, blocked)
                rows = tuple(self._hit(view, mapping[ref.space], ref, rank, score)
                             for rank, (ref, score) in enumerate(ranked[:limit], 1))
            return RecallResult(RankStatus.COMPLETE, rows, len(ranked))
        except _Changed:
            return RecallResult(RankStatus.INVALIDATED)
        except Exception:
            return RecallResult(RankStatus.UNAVAILABLE)

    @staticmethod
    def _entries(view, allowed, terms, mapping):
        if not allowed or not terms:
            return
        # Only identifiers and ranking inputs cross the FTS boundary. Never
        # fetch predecessor text, historic FTS rows or an already cut top k.
        found = view.db.execute(
            """SELECT m.memory_id, m.project, m.namespace, r.revision_id, r.recorded_at,
                      bm25(memory_fts,0.0,0.0,0.0,0.0,?,?) AS raw_score
               FROM memory_fts
               JOIN memories m ON m.memory_id=memory_fts.memory_id
               JOIN revisions r ON r.revision_id=m.current_revision_id AND r.memory_id=m.memory_id
               WHERE memory_fts MATCH ? AND memory_fts.revision_id=m.current_revision_id
                 AND m.memory_id IN (SELECT value FROM json_each(?))
                 AND r.kind IN ('assertion','revision')
                 AND (r.valid_from IS NULL OR r.valid_from<=?)
                 AND (r.valid_until IS NULL OR r.valid_until>?)""",
            (TITLE_WEIGHT, CONTENT_WEIGHT, " OR ".join(terms), json.dumps(list(allowed)), view.now, view.now))
        for row in found:
            ref = allowed[row["memory_id"]]
            scope = mapping[ref.space]
            if (ref.revision_id == row["revision_id"] and scope.project == row["project"]
                    and scope.namespace == row["namespace"]):
                yield ref, -row["raw_score"] * _recency(row["recorded_at"], view.now)

    def _hit(self, view, scope, ref, rank, score):
        if not view.eligible(ref) or view.edge(ref.memory_id) is not None:
            raise Refused()
        row = self._store._current_row(scope, ref.memory_id)
        if row["revision_id"] != ref.revision_id or row["memory_id"] != ref.memory_id:
            raise _Changed()
        revision = _row_to_revision(row, scope)
        text = revision.content or ""
        return scope, SearchHit(memory_id=ref.memory_id, revision_id=ref.revision_id, rank=rank,
                                score=round(score, 12), title=revision.title, preview=text[:240],
                                source=revision.source, recorded_at=revision.recorded_at,
                                valid_from=revision.valid_from, valid_until=revision.valid_until,
                                truncated=len(text) > 240)
