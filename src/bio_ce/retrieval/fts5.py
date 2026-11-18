# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
# BIO CE-7 candidate modification: licensing/provenance header added; behavior unchanged.

"""Deterministic lexical retrieval over the current revision of exact-scope rows.

Ranking (night 2026-11-19, query time only; the index and what is stored are unchanged):

- Korean words are matched by their stem as a prefix ("자전거" finds "자전거를"; ``bio_ce.korean.stem``), English
  words of four letters or more as a prefix too ("monitor" finds "monitors"). The word as typed still counts, so an
  exact match ranks above a prefix match.
- bm25 with the title counted ``TITLE_WEIGHT`` times the text.
- A small boost for recently changed memories, so that of two that match about equally, the newer comes first.
"""

from __future__ import annotations

from datetime import datetime
import math
import re
import sqlite3
import json

from bio_ce.core.models import MemoryScope, SearchHit, SourceProvenance
from bio_ce.korean import search_prefixes, stem


_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)
_HANGUL = re.compile(r"^[가-힣]+$")

TITLE_WEIGHT = 5.0
CONTENT_WEIGHT = 1.0
RECENCY_WEIGHT = 0.2  # a memory changed just now scores up to 20% higher than a very old one
RECENCY_HALF_LIFE_DAYS = 180.0
PREFIX_MATCH = True


def query_terms(query: str) -> tuple[str, ...]:
    """The FTS5 terms for ``query``: each word as typed, plus its stem as a prefix (see the module notes)."""
    words = tuple(dict.fromkeys(token.casefold() for token in _TOKEN.findall(query)))[:32]
    terms: dict[str, None] = {}
    for word in words:
        terms.setdefault(f'"{word}"')
        if not PREFIX_MATCH:
            continue
        if _HANGUL.match(word):
            for prefix in search_prefixes(word):
                terms.setdefault(f'"{prefix}"*')
            base = stem(word)
            if len(base) < 2 and base != word:  # a one-syllable verb stem ("탄다" → "타") as a whole word
                terms.setdefault(f'"{base}"')
        elif word.isascii() and word.isalpha() and len(word) >= 4:
            base = word[:-1] if len(word) >= 5 and word.endswith("s") and not word.endswith("ss") else word
            terms.setdefault(f'"{base}"*')
    return tuple(terms)


def _age_days(recorded_at: str, valid_at: str) -> float:
    try:
        then = datetime.fromisoformat(recorded_at.replace("Z", "+00:00"))
        now = datetime.fromisoformat(valid_at.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return math.inf
    # Whole days: memories saved the same day tie as before (then the memory ID decides), so the order of a
    # quick series of saves doesn't depend on microseconds.
    return float(max(0, (now - then).days))


def _recency(recorded_at: str, valid_at: str) -> float:
    if RECENCY_WEIGHT <= 0:
        return 1.0
    age = _age_days(recorded_at, valid_at)
    return 1.0 + RECENCY_WEIGHT * (0.0 if math.isinf(age) else 0.5 ** (age / RECENCY_HALF_LIFE_DAYS))


class FTS5Retriever:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def search(
        self,
        scope: MemoryScope,
        query: str,
        *,
        limit: int,
        valid_at: str,
    ) -> tuple[SearchHit, ...]:
        terms = query_terms(query)
        if not terms:
            return ()
        expression = " OR ".join(terms)
        # A few more rows than asked for, so the recency boost can lift a newer memory that bm25 put just below.
        pool = min(200, max(limit * 4, 20)) if RECENCY_WEIGHT > 0 else limit
        rows = self._connection.execute(
            f"""SELECT m.memory_id, r.revision_id, r.title, r.content,
                      r.source_type, r.source_ref, r.source_metadata_json,
                      r.recorded_at, r.valid_from, r.valid_until,
                      bm25(memory_fts, 0.0, 0.0, 0.0, 0.0, {float(TITLE_WEIGHT)!r}, {float(CONTENT_WEIGHT)!r})
                          AS raw_score
               FROM memory_fts
               JOIN memories AS m ON m.memory_id = memory_fts.memory_id
               JOIN revisions AS r ON r.revision_id = m.current_revision_id
               WHERE memory_fts MATCH ?
                 AND memory_fts.revision_id = m.current_revision_id
                 AND m.project = ?
                 AND m.namespace = ?
                 AND r.kind IN ('assertion', 'revision')
                 AND (r.valid_from IS NULL OR r.valid_from <= ?)
                 AND (r.valid_until IS NULL OR r.valid_until > ?)
               ORDER BY raw_score ASC, m.memory_id COLLATE BINARY ASC
               LIMIT ?""",
            (expression, scope.project, scope.namespace, valid_at, valid_at, pool),
        ).fetchall()
        scored = sorted(((-float(row["raw_score"]) * _recency(str(row["recorded_at"]), valid_at), row)
                         for row in rows), key=lambda pair: (-pair[0], str(pair[1]["memory_id"])))[:limit]
        hits: list[SearchHit] = []
        for rank, (score, row) in enumerate(scored, start=1):
            source = SourceProvenance(
                source_type=str(row["source_type"]),
                source_ref=str(row["source_ref"]),
                metadata=json.loads(row["source_metadata_json"]),
            )
            content = str(row["content"] or "")
            hits.append(SearchHit(
                memory_id=str(row["memory_id"]),
                revision_id=str(row["revision_id"]),
                rank=rank,
                score=round(score, 12),
                title=str(row["title"]),
                preview=content[:240],
                source=source,
                recorded_at=str(row["recorded_at"]),
                valid_from=None if row["valid_from"] is None else str(row["valid_from"]),
                valid_until=None if row["valid_until"] is None else str(row["valid_until"]),
            ))
        return tuple(hits)


__all__ = ["FTS5Retriever", "query_terms"]
