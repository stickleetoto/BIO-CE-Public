# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""An inactive search entry with no eligible route cannot crowd out a hit."""

from dataclasses import replace

import pytest

from bio_ce.latest_evidence import LatestEvidence
from bio_ce.project_state import Evidence
from bio_ce.supersession import Action, Change, RankResult, RankStatus, Rights


A, B, C, D = (Evidence("blue", f"mem_{i:08d}", f"rev_{i:064x}") for i in range(4))
ALL = frozenset((A, B, C, D))


@pytest.mark.parametrize("reason", ["cancel", "revoked", "revision", "intermediate"])
@pytest.mark.parametrize("score", [100, float("nan")])
def test_blocked_entry_spends_no_candidate_budget_and_contributes_no_score(reason, score):
    view = Rights(0, ALL, ALL)
    reader = LatestEvidence(lambda: view, lambda _: True)
    reader.apply(Change("ab", 0, Action.LINK, (A,), B))
    if reason == "cancel":
        reader.apply(Change("cancel", 1, Action.CANCEL, (A,), previous=B))
    else:
        if reason == "intermediate":
            reader.apply(Change("bc", 1, Action.LINK, (B,), C))
        visible = ALL - {B}
        if reason == "revision":
            visible |= {replace(B, revision_id="rev_" + "a" * 64)}
        view = Rights(1, visible, visible)
        reader.advance()

    for hits in ([(A, score), (C, 2), (D, 3)], [(D, 3), (C, 2), (A, score)]):
        result = reader.search_checked("blue", lambda: hits, limit=1, budget=2, scan_limit=3)
        assert result == RankResult(RankStatus.COMPLETE, (D,))


def test_live_predecessor_still_spends_budget_even_if_its_terminal_also_matches():
    reader = LatestEvidence(lambda: Rights(0, ALL, ALL), lambda _: True)
    reader.apply(Change("ab", 0, Action.LINK, (A,), B))
    result = reader.search_checked("blue", lambda: [(A, 3), (B, 2)], budget=1)
    assert result == RankResult(RankStatus.UNAVAILABLE)


def test_rights_and_relation_change_during_acquisition_discard_even_a_direct_match():
    view = Rights(0, ALL, ALL)
    reader = LatestEvidence(lambda: view, lambda _: True)

    def acquire():
        nonlocal view
        yield D, 3
        reader.apply(Change("ab", 0, Action.LINK, (A,), B))
        view = Rights(1, ALL - {B}, ALL - {B})
        reader.advance()
        yield A, 4

    assert reader.search_checked("blue", acquire) == RankResult(RankStatus.INVALIDATED)
