# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Synthetic authority and candidate streams for the volatile current-only reader."""

from dataclasses import replace

import pytest

from bio_ce.latest_evidence import LatestEvidence
from bio_ce.project_state import Evidence
from bio_ce.supersession import MAX_EDGES, Action, Change, Refused, Rights


def ref(i):
    return Evidence("blue", f"mem_{i:08d}", f"rev_{i:064x}")


A, B, C, D = map(ref, range(4))


class Owner:
    def __init__(self):
        self.items = frozenset(map(ref, range(36)))
        self.live = Rights(0, self.items, self.items)
        self.confirm = lambda _: True
        self.reader = LatestEvidence(lambda: self.live, lambda request: self.confirm(request))

    def advance(self, items, **kwargs):
        self.live = Rights(self.live.epoch + 1, items, items)
        self.reader.advance(**kwargs)

    def change(self, sources, target=None, action=Action.LINK):
        n = self.reader.generation
        return self.reader.apply(Change(f"r{n}", n, action, sources, target))

    def resolve(self, *refs, **options):
        return self.reader.search("blue", lambda: ((e, -i) for i, e in enumerate(refs)), **options)


def test_latest_before_cut_refill_and_explicit_id_does_not_redirect():
    owner = Owner()
    owner.change((A, B), C)
    assert owner.resolve(A, B, C, D, limit=2) == (C, D)
    assert owner.reader.current(A) is None
    assert owner.reader.current(C) == C
    assert owner.resolve(A, B, C, D, limit=2, budget=3) == ()
    assert owner.resolve(A, B, C, D, limit=2, budget=4) == (C, D)
    assert owner.reader.search("blue", lambda: [(A, 1), (D, 2), (B, 4)], limit=1) == (C,)


def test_cycle_and_overlong_merge_preserve_prior_generation():
    owner = Owner()
    for i in range(MAX_EDGES - 1):
        owner.change((ref(i),), ref(i + 1))
    assert owner.resolve(A) == (ref(31),)
    owner.change((ref(31), ref(35)), ref(32))
    assert owner.resolve(A, ref(35)) == (ref(32),)
    for target in (A, ref(33)):
        with pytest.raises(Refused):
            owner.change((ref(32), ref(34)), target)
        assert owner.reader.generation == MAX_EDGES
        assert owner.resolve(A, ref(34)) == (ref(32), ref(34))


@pytest.mark.parametrize("removed", [A, B, C])
def test_revocation_regrant_never_repairs_a_chain_or_revives_a_predecessor(removed):
    owner = Owner()
    owner.change((A,), B)
    owner.change((B,), C)
    owner.advance(owner.items - {removed})
    assert owner.resolve(A, D) == (D,)
    owner.advance(owner.items)
    assert owner.resolve(A, removed, D) == (D,)
    if removed != C:
        assert owner.resolve(A, D, C) == (D, C)
    assert owner.reader.current(A) is None


def test_withdrawal_and_restore_in_one_interval_also_require_two_approvals():
    owner = Owner()
    owner.change((A,), B)
    owner.advance(owner.items, invalidated=(B,))
    assert owner.resolve(A, B) == ()
    owner.change((B,), action=Action.REACTIVATE)
    assert owner.resolve(A) == ()
    assert owner.resolve(B) == (B,)
    owner.change((A,), B, Action.RECONFIRM)
    assert owner.resolve(A) == (B,)


def test_changed_revision_cannot_inherit_a_link_or_block_an_independent_hit():
    owner = Owner()
    owner.change((A,), B)
    revised = replace(B, revision_id=ref(99).revision_id)
    owner.advance((owner.items - {B}) | {revised})
    assert owner.resolve(A, B) == ()
    assert owner.resolve(A, D, revised) == (D, revised)
    owner.advance(owner.items)
    assert owner.resolve(A) == ()  # a rollback to identical bytes cannot reconnect a stale edge


def test_moved_back_and_missing_authority_events_do_not_look_current():
    owner = Owner()
    owner.change((A,), B)
    moved = replace(B, space="red")
    owner.advance((owner.items - {B}) | {moved})
    assert owner.resolve(A, moved, D) == (D,)
    owner.advance(owner.items)
    assert owner.resolve(A, B) == ()
    owner.live = replace(owner.live, epoch=owner.live.epoch + 2)
    with pytest.raises(Refused):
        owner.reader.advance()
    assert owner.resolve(D) == ()
    with pytest.raises(Refused):
        owner.change((D,), C)


def test_snapshot_starts_before_candidate_acquisition_and_rechecks_before_return():
    owner = Owner()

    def mutate():
        owner.change((A,), B)
        return [(A, 4), (D, 2)]

    assert owner.reader.search("blue", mutate) == ()

    def revoke():
        yield A, 2
        owner.advance(owner.items - {B})
        yield D, 1

    assert owner.reader.search("blue", revoke) == ()
    assert owner.resolve(A, D) == (D,)
    owner.live = replace(owner.live, epoch=2)
    assert owner.reader.search("blue", lambda: pytest.fail("stale authority read")) == ()


def test_approval_cannot_outlive_revocation_and_ambiguous_authority_is_not_readable():
    owner = Owner()

    def revoke(_):
        owner.advance(owner.items - {B})
        return True

    owner.confirm = revoke
    with pytest.raises(Refused):
        owner.change((A,), B)
    assert owner.resolve(A, B) == (A,)
    owner.live = replace(owner.live, readable=owner.items | {replace(B, space="red")})
    with pytest.raises(Refused):
        LatestEvidence(lambda: owner.live, lambda _: True)


def test_bad_candidate_does_not_yield_a_partial_answer_or_echo_content():
    owner = Owner()

    def broken():
        yield A, 5
        raise RuntimeError("synthetic-sentinel")

    assert owner.reader.search("blue", broken) == ()
    assert owner.reader.search("blue", lambda: [(A, 1), (D, float("nan"))]) == ()
    assert owner.reader.search("blue", lambda: [(A, 1), (D, True)]) == ()
    assert owner.reader.search("red", lambda: [(A, 5)]) == ()


def test_live_snapshot_rejects_equality_spoofing_and_boolean_epoch():
    owner = Owner()
    owner.advance(owner.items)
    accepted = owner.live

    class Mirage:
        def __eq__(self, other):
            return True

    for invalid in (replace(accepted, epoch=True), Mirage()):
        owner.live = invalid
        assert owner.resolve(A, D) == ()
        with pytest.raises(Refused):
            owner.change((A,), B)


def test_ineligible_rows_do_not_spend_the_authorized_budget_or_contribute_scores():
    owner = Owner()
    owner.change((A,), B)
    hidden = ref(77)
    visible = [(A, 3), (D, 4)]
    mixed = [(hidden, float("nan")), (A, 3), (hidden, 1000), (D, 4), (hidden, 1)]
    for rows in (visible, mixed, list(reversed(mixed))):
        assert owner.reader.search("blue", lambda: rows, budget=2, scan_limit=5) == (D, B)
    assert owner.reader.search("blue", lambda: mixed, budget=1, scan_limit=5) == ()


def test_nonterminating_forbidden_provider_has_a_separate_hard_stop():
    owner = Owner()
    consumed = []

    def broken():
        yield A, 1
        while True:
            consumed.append(None)
            yield ref(77), 9

    assert owner.reader.search("blue", broken, budget=1, scan_limit=5) == ()
    assert len(consumed) == 5
