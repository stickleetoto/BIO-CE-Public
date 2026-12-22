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

from bisect import insort
from collections.abc import Collection, Sequence
from dataclasses import replace
from datetime import datetime
import heapq
import math
import re
import sqlite3
import json
import unicodedata

from bio_ce.core.models import MemoryScope, SearchHit, SourceProvenance
from bio_ce.korean import search_prefixes, stem


_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)
_HANGUL = re.compile(r"^[가-힣]+$")
_HAS_HANGUL = re.compile(r"[가-힣]")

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


def search_terms(query: str) -> tuple[str, ...]:
    """What the search matches: ``query_terms(query)`` as it is, then the same terms in the other Hangul form.

    DAY 2026-11-19 item F: the index keeps each text as it was saved, and unicode61 does not compose Hangul, so a
    text saved decomposed (NFD, as some Mac and web copies are) and a query typed composed (NFC), or the other way
    round, never met, while the duplicate checks (NFKC) call them the same. The terms of the composed query (with
    its stem prefixes) and the decomposed form of every Hangul term are added after the usual ones. A term no row
    has adds 0.0 to bm25, so for text in one form the scores and the order stay exactly as before. Only Hangul gets
    a second form: unicode61 already folds a Latin letter and its accent (remove_diacritics), so "café"
    decomposed is the same token and would be counted twice.
    """
    terms = dict.fromkeys(query_terms(query))
    terms.update(dict.fromkeys(query_terms(unicodedata.normalize("NFC", query))))
    for term in list(terms):
        if _HAS_HANGUL.search(term):
            terms.setdefault(unicodedata.normalize("NFD", term))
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
        exclude: Collection[str] = (),
    ) -> tuple[SearchHit, ...]:
        """The best ``limit`` current memories of ``scope`` for ``query``. ``exclude`` (v1.2, owner 2026-12-18): memory
        ids left out before the limit (the ones the person marked wrong), so they never take a place."""
        terms = search_terms(query)
        if not terms:
            return ()
        expression = " OR ".join(terms)
        # A few more rows than asked for, so the recency boost can lift a newer memory that bm25 put just below.
        pool = min(200, max(limit * 4, 20)) if RECENCY_WEIGHT > 0 else limit
        left_out = "AND m.memory_id NOT IN (SELECT value FROM json_each(?))" if exclude else ""
        extra = (json.dumps(sorted(exclude)),) if exclude else ()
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
                 {left_out}
               ORDER BY raw_score ASC, m.memory_id COLLATE BINARY ASC
               LIMIT ?""",
            (expression, scope.project, scope.namespace, valid_at, valid_at, *extra, pool),
        ).fetchall()
        return _hits(rows, [float(row["raw_score"]) for row in rows], limit=limit, valid_at=valid_at)

    def search_by_scope(
        self,
        scopes: Sequence[MemoryScope],
        query: str,
        *,
        limit: int,
        valid_at: str,
        exclude: Collection[str] = (),
    ) -> tuple[tuple[MemoryScope, SearchHit], ...]:
        """One MATCH, with the raw cut and final ranking of a separate search in each scope.

        The caller holds a read snapshot across scoring and fetching the selected revisions.
        Stream keys only, retaining at most one pool per allowed (project, namespace) pair.
        """
        terms = search_terms(query)
        if not scopes or not terms:
            return ()
        allowed = {(s.project, s.namespace): s for s in scopes}
        pools: dict[MemoryScope, list[tuple[float, str, str]]] = {s: [] for s in allowed.values()}
        pool = min(200, max(limit * 4, 20)) if RECENCY_WEIGHT > 0 else limit
        left_out = "AND m.memory_id NOT IN (SELECT value FROM json_each(?))" if exclude else ""
        extra = (json.dumps(sorted(exclude)),) if exclude else ()
        cursor = self._connection.execute(
            f"""SELECT m.project, m.namespace, m.memory_id, r.revision_id,
                       bm25(memory_fts, 0.0, 0.0, 0.0, 0.0, {float(TITLE_WEIGHT)!r}, {float(CONTENT_WEIGHT)!r})
                FROM memory_fts
                JOIN memories AS m ON m.memory_id = memory_fts.memory_id
                JOIN revisions AS r ON r.revision_id = m.current_revision_id
                WHERE memory_fts MATCH ?
                  AND memory_fts.revision_id = m.current_revision_id
                  AND (m.project, m.namespace) IN (
                      SELECT json_extract(value, '$[0]'), json_extract(value, '$[1]') FROM json_each(?))
                  AND r.kind IN ('assertion', 'revision')
                  AND (r.valid_from IS NULL OR r.valid_from <= ?)
                  AND (r.valid_until IS NULL OR r.valid_until > ?)
                  {left_out}""",
            (" OR ".join(terms), json.dumps(list(allowed)), valid_at, valid_at, *extra),
        )
        for project, namespace, memory_id, revision_id, raw in cursor:
            best = pools[allowed[project, namespace]]
            # Memory IDs are ASCII. Their order here is SQLite's BINARY order.
            key = (float(raw), memory_id, revision_id)
            if len(best) < pool or key < best[-1]:
                insort(best, key)
                if len(best) > pool:
                    best.pop()

        found = []
        for scope, best in pools.items():
            if not best:
                continue
            rows = self._connection.execute(
                """SELECT r.memory_id, r.revision_id, r.title, r.content, r.source_type, r.source_ref,
                          r.source_metadata_json, r.recorded_at, r.valid_from, r.valid_until
                   FROM revisions AS r WHERE r.revision_id IN (SELECT value FROM json_each(?))""",
                (json.dumps([revision for _, _, revision in best]),),
            )
            by_id = {row["revision_id"]: row for row in rows}
            hits = _hits([by_id[revision] for _, _, revision in best], [score for score, _, _ in best],
                         limit=limit, valid_at=valid_at)
            found.extend((scope, hit) for hit in hits)
        return tuple(found)

    def search_scopes(
        self,
        scopes: Sequence[MemoryScope],
        query: str,
        *,
        limit: int,
        valid_at: str,
        exclude: Collection[str] = (),
    ) -> tuple[tuple[MemoryScope, SearchHit], ...]:
        """``search`` over several scopes at once (v1.2, owner 2026-12-18): one FTS query, ranked together by the same
        rules as one scope (the bm25 pool of ``limit * 4`` rows, at least 20 and at most 200, then the recency boost).
        Ties: the later last change (its day), then the memory id. Each hit comes with the scope it is in."""
        terms = search_terms(query)
        if not terms or not scopes:
            return ()
        expression = " OR ".join(terms)
        pool = min(200, max(limit * 4, 20)) if RECENCY_WEIGHT > 0 else limit
        pairs = list(dict.fromkeys((scope.project, scope.namespace) for scope in scopes))
        where = " OR ".join("(m.project = ? AND m.namespace = ?)" for _ in pairs)
        left_out = "AND m.memory_id NOT IN (SELECT value FROM json_each(?))" if exclude else ""
        extra = (json.dumps(sorted(exclude)),) if exclude else ()
        rows = self._connection.execute(
            f"""SELECT m.memory_id, r.revision_id, r.title, r.content,
                      r.source_type, r.source_ref, r.source_metadata_json,
                      r.recorded_at, r.valid_from, r.valid_until, m.project, m.namespace,
                      bm25(memory_fts, 0.0, 0.0, 0.0, 0.0, {float(TITLE_WEIGHT)!r}, {float(CONTENT_WEIGHT)!r})
                          AS raw_score
               FROM memory_fts
               JOIN memories AS m ON m.memory_id = memory_fts.memory_id
               JOIN revisions AS r ON r.revision_id = m.current_revision_id
               WHERE memory_fts MATCH ?
                 AND memory_fts.revision_id = m.current_revision_id
                 AND ({where})
                 AND r.kind IN ('assertion', 'revision')
                 AND (r.valid_from IS NULL OR r.valid_from <= ?)
                 AND (r.valid_until IS NULL OR r.valid_until > ?)
                 {left_out}
               ORDER BY raw_score ASC, m.memory_id COLLATE BINARY ASC
               LIMIT ?""",
            (expression, *(value for pair in pairs for value in pair), valid_at, valid_at, *extra, pool),
        ).fetchall()
        scope_of = {str(row["memory_id"]): MemoryScope(str(row["project"]), str(row["namespace"])) for row in rows}
        hits = _hits(rows, [float(row["raw_score"]) for row in rows], limit=len(rows), valid_at=valid_at)
        ranked = sorted(hits, key=_together)[:limit]
        return tuple((scope_of[hit.memory_id], replace(hit, rank=rank)) for rank, hit in enumerate(ranked, start=1))

    def count(self, scope: MemoryScope, query: str, *, valid_at: str, exclude: Collection[str] = ()) -> int:
        """How many current memories of ``scope`` match ``query`` (v1.2, owner 2026-12-18): the rows ``search`` ranks,
        counted without a limit; ``exclude`` as in ``search``."""
        terms = search_terms(query)
        if not terms:
            return 0
        left_out = "AND m.memory_id NOT IN (SELECT value FROM json_each(?))" if exclude else ""
        extra = (json.dumps(sorted(exclude)),) if exclude else ()
        row = self._connection.execute(
            f"""SELECT COUNT(DISTINCT m.memory_id)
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
                 {left_out}""",
            (" OR ".join(terms), scope.project, scope.namespace, valid_at, valid_at, *extra),
        ).fetchone()
        return int(row[0])

    def search_many(
        self,
        scope: MemoryScope,
        queries: list[str] | tuple[str, ...],
        *,
        limit: int,
        valid_at: str,
    ) -> list[tuple[SearchHit, ...]]:
        """``search`` for many queries at once, with the same result for each (DAY 2026-11-19 item C).

        FTS5's bm25 for an OR query is the sum, over the query's phrases in order, of one value per phrase and row
        that does not depend on the other phrases (the phrase's idf, its weighted count in the row, the row's
        length). So each distinct phrase of all the queries is looked up once, and each query's bm25 is that sum
        again, added in the same order (adding a phrase the row lacks adds 0.0, which changes nothing), so the
        values are the same doubles SQLite computes. Ranking and the recency step are the ones ``search`` uses.
        """
        term_lists = [search_terms(query) for query in queries]
        pool = min(200, max(limit * 4, 20)) if RECENCY_WEIGHT > 0 else limit
        # The rows ``search`` may return, by the same conditions as its joins (current revision of a memory in the
        # scope, an assertion or revision, valid now): memory id -> its current revision id. Read once, so each
        # phrase is looked up on the index alone (bm25 is the index's own value; a join only decides which rows
        # count). Text columns are read at the end, only for the rows a query ranks.
        eligible = {str(memory_id): str(revision_id) for memory_id, revision_id in self._connection.execute(
            """SELECT m.memory_id, r.revision_id FROM memories AS m
               JOIN revisions AS r ON r.revision_id = m.current_revision_id
               WHERE m.project = ? AND m.namespace = ?
                 AND r.kind IN ('assertion', 'revision')
                 AND (r.valid_from IS NULL OR r.valid_from <= ?)
                 AND (r.valid_until IS NULL OR r.valid_until > ?)""",
            (scope.project, scope.namespace, valid_at, valid_at))}
        parts: dict[str, dict[str, float]] = {}
        for phrase in dict.fromkeys(term for terms in term_lists for term in terms):
            found: dict[str, float] = {}
            if eligible:
                for memory_id, revision_id, raw in self._connection.execute(
                        f"""SELECT memory_id, revision_id,
                                  bm25(memory_fts, 0.0, 0.0, 0.0, 0.0, {float(TITLE_WEIGHT)!r},
                                       {float(CONTENT_WEIGHT)!r})
                           FROM memory_fts WHERE memory_fts MATCH ?""", (phrase,)):
                    if eligible.get(memory_id) == revision_id:
                        found[memory_id] = -float(raw)  # bm25 returns -1.0 * the sum: exact to undo
            parts[phrase] = found
        ranked_lists: list[list[tuple[float, str]]] = []
        for terms in term_lists:
            if not terms:
                ranked_lists.append([])
                continue
            # The first phrase's values as they are: SQLite starts from 0.0, and 0.0 + x is x for every x > 0.
            sums = dict(parts[terms[0]])
            for phrase in terms[1:]:
                get = sums.get
                for memory_id, value in parts[phrase].items():
                    sums[memory_id] = get(memory_id, 0.0) + value
            ranked_lists.append(heapq.nsmallest(pool, ((-1.0 * total, memory_id)
                                                       for memory_id, total in sums.items())))
        rows_by_id: dict[str, sqlite3.Row] = {}
        wanted = list(dict.fromkeys(memory_id for ranked in ranked_lists for _raw, memory_id in ranked))
        for start in range(0, len(wanted), 500):
            chunk = wanted[start:start + 500]
            marks = ", ".join("?" for _ in chunk)
            for row in self._connection.execute(
                    f"""SELECT m.memory_id, r.revision_id, r.title, r.content,
                              r.source_type, r.source_ref, r.source_metadata_json,
                              r.recorded_at, r.valid_from, r.valid_until
                       FROM memories AS m JOIN revisions AS r ON r.revision_id = m.current_revision_id
                       WHERE m.memory_id IN ({marks})""", chunk):
                rows_by_id[str(row["memory_id"])] = row
        results: list[tuple[SearchHit, ...]] = []
        for ranked in ranked_lists:
            if not ranked:
                results.append(())
                continue
            results.append(_hits([rows_by_id[memory_id] for _raw, memory_id in ranked],
                                 [raw for raw, _memory_id in ranked], limit=limit, valid_at=valid_at))
        return results


def _together(hit: SearchHit) -> tuple[float, int, str]:
    """The order of hits from several scopes: the higher score; on a tie, the later last change (its day), then the
    memory id (v1.2, owner 2026-12-18)."""
    try:
        day = datetime.fromisoformat(str(hit.recorded_at)[:10]).toordinal()
    except ValueError:
        day = 0
    return -hit.score, -day, hit.memory_id


def _hits(rows, raw_scores: list[float], *, limit: int, valid_at: str) -> tuple[SearchHit, ...]:
    """The final ranking: bm25 times the recency boost, ties by memory id; the best ``limit`` as hits."""
    scored = sorted(((-raw * _recency(str(row["recorded_at"]), valid_at), row)
                     for raw, row in zip(raw_scores, rows)),
                    key=lambda pair: (-pair[0], str(pair[1]["memory_id"])))[:limit]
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
            truncated=len(content) > 240,
        ))
    return tuple(hits)


__all__ = ["FTS5Retriever", "query_terms", "search_terms"]
