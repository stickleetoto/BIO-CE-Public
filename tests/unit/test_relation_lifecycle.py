# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""An authority change must break old links without retiring unrelated records."""

from dataclasses import replace

import pytest

from bio_ce.latest_evidence import LatestEvidence
from bio_ce.project_state import Evidence
from bio_ce.supersession import Action, Change, RankStatus, Refused, Rights


A, B, C, D = (Evidence("blue", f"mem_{i:08d}", f"rev_{i:064x}") for i in range(4))
ALL = frozenset((A, B, C, D))


@pytest.mark.parametrize("event", ["regrant", "move", "restore", "same_epoch_restore"])
def test_unrelated_record_is_searchable_again_without_write_access(event):
    live = Rights(0, ALL, ALL)
    reader = LatestEvidence(lambda: live, lambda _: True)
    reader.apply(Change("link", 0, Action.LINK, (A,), B))
    current = D
    if event == "move":
        current = replace(D, space="red")
        live = Rights(1, ALL - {D} | {current}, frozenset())
        reader.advance()
        assert reader.current(D) is None
    elif event == "same_epoch_restore":
        live = Rights(1, ALL, frozenset())
        reader.advance(invalidated=(D,))
    else:
        live = Rights(1, frozenset() if event == "regrant" else ALL - {D}, frozenset())
        reader.advance()
        assert reader.current(D) is None
        if event == "restore":
            current = replace(D, revision_id="rev_" + "f" * 64)
        live = Rights(2, ALL - {D} | {current}, frozenset())
        reader.advance()

    result = reader.search_checked(current.space, lambda: [(current, 1)])
    assert result.status is RankStatus.COMPLETE
    assert result.rows == (current,)
    assert reader.current(current) == current
    assert reader.search("blue", lambda: [(A, 1)]) == (() if event == "regrant" else (B,))
    if event == "regrant":
        assert reader.current(B) is None


@pytest.mark.parametrize("event", ["cancel", "withdraw_target"])
def test_reconfirm_cannot_redirect_a_removed_edge(event):
    live = Rights(0, ALL, ALL)
    approved = []

    def confirm(change):
        approved.append(change)
        return True

    reader = LatestEvidence(lambda: live, confirm)
    reader.apply(Change("link", 0, Action.LINK, (A,), B))
    if event == "cancel":
        reader.apply(Change("cancel", 1, Action.CANCEL, (A,), previous=B))
    else:
        live = Rights(1, ALL, ALL)
        reader.advance(invalidated=(B,))
        reader.apply(Change("restore", reader.generation, Action.REACTIVATE, (B,)))

    generation = reader.generation
    with pytest.raises(Refused):
        reader.apply(Change("redirect", generation, Action.RECONFIRM, (A,), C))
    assert len(approved) == 2
    assert reader.generation == generation
    assert reader.search("blue", lambda: [(A, 1)]) == ()
