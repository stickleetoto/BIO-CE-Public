# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Complete search status must survive the bounded provider layer."""

from dataclasses import replace

import pytest

from bio_ce.latest_evidence import LatestEvidence
from bio_ce.project_state import Evidence
from bio_ce.supersession import Action, Change, Projection, Rights


A, B, C = (Evidence("blue", f"mem_{i:08d}", f"rev_{i:064x}") for i in range(3))
ROWS = frozenset((A, B, C))
VIEW = Rights(0, ROWS, ROWS)


@pytest.mark.parametrize("fault", ["rights", "graph", "fault", "budget", "scan", "epoch-gap"])
def test_outer_reader_does_not_treat_aborted_acquisition_as_a_miss(fault):
    view = VIEW
    reader = LatestEvidence(lambda: view, lambda _: True)
    if fault == "epoch-gap":
        view = replace(VIEW, epoch=2)

    def acquire():
        nonlocal view
        yield A, 4
        if fault == "rights":
            view = replace(VIEW, epoch=1)
            reader.advance()
        elif fault == "graph":
            reader.apply(Change("ab", 0, Action.LINK, (A,), B))
        elif fault == "fault":
            raise OSError("synthetic confidential marker")
        yield C, 1

    result = reader.search_checked("blue", acquire, budget=1 if fault == "budget" else 2,
                                   scan_limit=1 if fault == "scan" else 2)
    assert result.status.name == ("INVALIDATED" if fault in ("rights", "graph") else "UNAVAILABLE")
    assert result.rows == ()
    assert "confidential" not in repr(result)


def test_only_a_verified_zero_and_a_complete_hit_are_interpretable():
    reader = LatestEvidence(lambda: VIEW, lambda _: True)
    reader.apply(Change("ab", 0, Action.LINK, (A,), B))
    hidden = replace(C, space="red")
    for hits, expected in [([], ()), ([(hidden, 8)], ()), ([(A, 8), (C, 4)], (B, C))]:
        result = reader.search_checked("blue", lambda: hits)
        assert result.status.name == "COMPLETE"
        assert result.rows == expected


@pytest.mark.parametrize("score", [float("nan"), float("inf"), True, "1"])
def test_invalid_authorized_score_is_never_a_verified_miss(score):
    graph = Projection(lambda: VIEW, lambda _: True)
    result = graph.rank_checked(((A, 3), (B, score)))
    assert result.status.name == "UNAVAILABLE"
    assert result.rows == ()
