# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""An invalidated read is not an authoritative zero-hit search."""

from dataclasses import replace

import pytest

from bio_ce.project_state import Evidence
from bio_ce.supersession import Action, Change, Projection, Rights


A, B, C, D = (Evidence("blue", f"mem_{i:08d}", f"rev_{i:064x}") for i in range(4))
ROWS = frozenset((A, B, C, D))
VIEW = Rights(0, ROWS, ROWS)


def test_checked_and_legacy_reads_agree_on_complete_results():
    graph = Projection(lambda: VIEW, lambda _: True)
    graph.apply(Change("link", 0, Action.LINK, (A,), B))
    hidden = replace(C, space="red")
    for hits, expected in [([], ()), ([(hidden, 5)], ()), ([(A, 2), (D, 1), (B, 1)], (B,))]:
        result = graph.rank_checked(hits, limit=1)
        assert result.status.name == "COMPLETE"
        assert result.rows == graph.rank(hits, limit=1) == expected


@pytest.mark.parametrize("change", ["withdraw", "replace", "revoke", "regrant", "edit"])
@pytest.mark.parametrize("empty", [False, True])
def test_change_during_scan_discards_every_row_even_when_there_are_no_hits(change, empty):
    view = VIEW
    graph = Projection(lambda: view, lambda _: True)
    graph.apply(Change("ab", 0, Action.LINK, (A,), B))

    def scan():
        nonlocal view
        if not empty:
            yield A, 7
        if change == "withdraw":
            graph.withdraw(B)
        elif change == "replace":
            graph.apply(Change("ac", 1, Action.REPLACE, (A,), C, B))
        elif change == "revoke":
            view = Rights(1, ROWS - {B}, ROWS - {B})
        elif change == "regrant":
            view = Rights(1, ROWS - {B}, ROWS - {B})
            view = replace(VIEW, epoch=2)
        else:
            rows = (ROWS - {B}) | {replace(B, revision_id="rev_" + "b" * 64)}
            view = Rights(1, rows, rows)
        if not empty:
            yield D, 2

    result = graph.rank_checked(scan())
    assert result.status.name == "INVALIDATED"
    assert result.rows == ()
    assert graph.rank([(D, 2)]) == (D,)


@pytest.mark.parametrize("failure", ["before", "after", "provider", "limit"])
def test_unverifiable_read_never_claims_completeness_or_exposes_partial_rows(failure):
    reads = 0

    def authority():
        nonlocal reads
        reads += 1
        if failure == "before" or (failure == "after" and reads > 1):
            raise RuntimeError("synthetic-private")
        return VIEW

    def scan():
        yield A, 7
        if failure == "provider":
            raise RuntimeError("synthetic-private")

    graph = Projection(authority, lambda _: True)
    result = graph.rank_checked(scan(), limit=0 if failure == "limit" else 1)
    assert result.status.name == "UNAVAILABLE"
    assert result.rows == () and "synthetic-private" not in repr(result)
