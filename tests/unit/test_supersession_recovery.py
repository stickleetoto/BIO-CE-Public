# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Repairs need explicit approval of the current revisions and the correct old pair."""

from dataclasses import replace

import pytest

from bio_ce.project_state import Evidence
from bio_ce.supersession import Action, Change, Projection, Refused, Rights


A, B, C, D = (Evidence("blue", f"mem_{i:08d}", f"rev_{i:064x}") for i in range(4))
A2 = replace(A, revision_id="rev_" + "a" * 64)
B2 = replace(B, revision_id="rev_" + "b" * 64)


def snapshot(*refs, epoch=0):
    rows = frozenset(refs)
    return Rights(epoch, rows, rows)


@pytest.mark.parametrize("a,b", [(A, B2), (A2, B), (A2, B2)])
@pytest.mark.parametrize("action", [Action.CANCEL, Action.REPLACE, Action.RECONFIRM])
def test_repair_after_revision_change_requires_current_endpoints_and_a_new_action(a, b, action):
    view = snapshot(A, B, C, D)
    approved = []

    def accept(request):
        approved.append(request)
        return True

    graph = Projection(lambda: view, accept)
    original = Change("initial", 0, Action.LINK, (A,), B)
    graph.apply(original)
    view = snapshot(a, b, C, D, epoch=1)
    assert graph.rank([(a, 2)]) == ()
    target = {Action.CANCEL: None, Action.REPLACE: C, Action.RECONFIRM: b}[action]
    request = Change("repair", 1, action, (a,), target, None if action is Action.RECONFIRM else b)
    with pytest.raises(Refused):
        graph.apply(original)
    with pytest.raises(Refused):
        graph.apply(replace(request, target=D) if action is Action.RECONFIRM else replace(request, previous=D))
    assert approved == [original]
    assert graph.apply(request) == graph.apply(request) == 2
    assert approved == [original, request]
    assert graph.rank([(a, 2)]) == (() if target is None else (target,))
    if a != A:
        assert graph.rank([(A, 2)]) == ()


def test_two_current_edges_require_separate_confirmation_after_middle_revision_changes():
    view = snapshot(A, B, C)
    graph = Projection(lambda: view, lambda _: True)
    graph.apply(Change("ab", 0, Action.LINK, (A,), B))
    graph.apply(Change("bc", 1, Action.LINK, (B,), C))
    view = snapshot(A, B2, C, epoch=1)
    assert graph.rank([(A, 3), (B2, 2)]) == ()
    graph.apply(Change("bc2", 2, Action.RECONFIRM, (B2,), C))
    assert graph.rank([(A, 3)]) == ()
    assert graph.rank([(B2, 2)]) == (C,)
    graph.apply(Change("ab2", 3, Action.RECONFIRM, (A,), B2))
    assert graph.rank([(A, 3)]) == (C,)


@pytest.mark.parametrize("operation", [Action.CANCEL, Action.REPLACE, Action.RECONFIRM])
def test_current_ids_do_not_authorize_repair_in_a_different_space(operation):
    view = snapshot(A, B, C)
    graph = Projection(lambda: view, lambda _: True)
    graph.apply(Change("ab", 0, Action.LINK, (A,), B))
    a, b, c = (replace(ref, space="red") for ref in (A, B, C))
    view = snapshot(a, b, c, epoch=1)
    target = {Action.CANCEL: None, Action.REPLACE: c, Action.RECONFIRM: b}[operation]
    with pytest.raises(Refused):
        graph.apply(Change("cross", 1, operation, (a,), target, None if operation is Action.RECONFIRM else b))
    assert graph.generation == 1 and graph.rank([(a, 5)]) == ()


def test_no_repair_with_stale_revision_or_loss_of_write_authority_during_review():
    view = snapshot(A, B, C)

    def revoke(request):
        nonlocal view
        if request.action is Action.REPLACE:
            view = replace(view, epoch=2, writable=frozenset((A, C)))
        return True

    graph = Projection(lambda: view, revoke)
    graph.apply(Change("ab", 0, Action.LINK, (A,), B))
    view = snapshot(A, B2, C, epoch=1)
    with pytest.raises(Refused):
        graph.apply(Change("stale", 1, Action.REPLACE, (A,), C, B))
    with pytest.raises(Refused):
        graph.apply(Change("current", 1, Action.REPLACE, (A,), C, B2))
    assert graph.generation == 1 and graph.rank([(A, 8)]) == ()
    assert view.epoch == 2
