# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Synthetic checks for the in-memory projection of explicit replacements."""

from dataclasses import replace
from itertools import count

import pytest

from bio_ce.project_state import Evidence
from bio_ce.supersession import Action, Change, Projection, Refused, Rights


def ref(n):
    return Evidence("blue", f"mem_{n:08d}", f"rev_{n:064x}")


A, B, C, D = map(ref, range(4))


class Fixture:
    def __init__(self):
        self.read = set(map(ref, range(40)))
        self.write = self.read.copy()
        self.epoch = 0
        self.serial = count()
        self.approve = True
        self.confirmed = []

        def confirm(change):
            self.confirmed.append(change)
            return self.approve

        self.graph = Projection(self.rights, confirm)

    def rights(self):
        return Rights(self.epoch, frozenset(self.read), frozenset(self.write & self.read))

    def change(self, source, target, action=Action.LINK, previous=None):
        return Change(str(next(self.serial)), self.graph.generation, action,
                      source if isinstance(source, tuple) else (source,), target, previous)

    def link(self, source, target):
        return self.graph.apply(self.change(source, target))


def test_old_only_match_reaches_terminal_but_a_hidden_middle_cannot_be_skipped():
    f = Fixture()
    f.link(A, B)
    f.link(B, C)
    assert f.graph.rank([(A, 7.0)]) == (C,)
    assert f.graph.rank([(A, 7.0), (D, 7.0), (C, 1.0)], limit=1) == (D,)
    f.read.remove(B)
    assert f.graph.rank([(A, 10.0), (D, 2.0), (C, 1.0)]) == (D, C)
    f.read.remove(C)
    assert f.graph.rank([(A, 10.0), (C, 4.0)]) == ()


def test_merging_is_atomic_and_does_not_boost_the_destination():
    f = Fixture()
    f.write.remove(B)
    with pytest.raises(Refused):
        f.link((A, B), C)
    assert f.graph.generation == 0 and not f.confirmed
    f.write.add(B)
    f.link((A, B), C)
    assert f.graph.rank([(A, 4), (B, 4), (C, 3), (D, 5)]) == (D, C)
    f.graph.apply(f.change(A, None, Action.CANCEL, C))
    assert f.graph.rank([(A, 4), (B, 3)]) == (C,)
    assert f.graph.rank([(A, 4)]) == ()
    f.graph.apply(f.change(A, None, Action.REACTIVATE))
    assert f.graph.rank([(A, 4)]) == (A,)


def test_retraction_and_restore_do_not_revive_predecessors_or_reuse_old_links():
    f = Fixture()
    f.link(A, B)
    f.graph.withdraw(B)
    assert f.graph.rank([(A, 5), (B, 4)]) == ()
    restored = replace(B, revision_id=ref(101).revision_id)
    f.read.remove(B)
    f.read.add(restored)
    f.write.add(restored)
    assert f.graph.rank([(A, 5), (restored, 4)]) == ()
    f.graph.apply(f.change(restored, None, Action.REACTIVATE))
    assert f.graph.rank([(A, 5)]) == ()
    assert f.graph.rank([(restored, 4)]) == (restored,)
    f.graph.apply(f.change(A, restored, Action.RECONFIRM))
    assert f.graph.rank([(A, 5)]) == (restored,)


@pytest.mark.parametrize("operation", ["self", "fork", "cycle", "duplicate", "cross", "stale", "refused"])
def test_no_unapproved_or_ambiguous_transition(operation):
    f = Fixture()
    f.link(A, B)
    outside = replace(D, space="red")
    f.read.add(outside)
    f.write.add(outside)
    f.approve = operation != "refused"
    request = {"self": f.change(C, C), "fork": f.change(A, C), "cycle": f.change(B, A),
               "duplicate": f.change((C, C), D), "cross": f.change(C, outside),
               "stale": replace(f.change(C, D), expected=0), "refused": f.change(C, D)}[operation]
    with pytest.raises(Refused) as exc:
        f.graph.apply(request)
    assert outside.memory_id not in repr(exc.value)
    assert f.graph.generation == 1 and f.graph.rank([(A, 1)]) == (B,)


def test_replace_requires_the_previous_edge_and_a_new_confirmation():
    f = Fixture()
    f.link(A, B)
    with pytest.raises(Refused):
        f.graph.apply(f.change(A, C, Action.REPLACE, D))
    f.graph.apply(f.change(A, C, Action.REPLACE, B))
    assert f.graph.rank([(A, 3)]) == (C,)
    f.read.remove(C)
    f.read.add(replace(C, revision_id=ref(99).revision_id))
    assert f.graph.rank([(A, 3)]) == ()


def test_request_identity_is_idempotent_only_after_live_authorization():
    f = Fixture()
    request = f.change(A, B)
    assert f.graph.apply(request) == f.graph.apply(request) == 1
    assert len(f.confirmed) == 1
    with pytest.raises(Refused):
        f.graph.apply(replace(request, target=C))
    f.write.remove(A)
    with pytest.raises(Refused):
        f.graph.apply(request)


def test_no_confirmation_when_an_endpoint_is_missing_or_hidden():
    f = Fixture()
    f.read.remove(C)
    errors = []
    for source in (C, ref(999)):
        with pytest.raises(Refused) as exc:
            f.link(source, A)
        errors.append(str(exc.value))
    assert errors[0] == errors[1] and not f.confirmed


def test_permissions_or_generation_cannot_change_during_approval():
    f = Fixture()

    def change_permissions(_):
        f.epoch += 1
        return True

    graph = Projection(f.rights, change_permissions)
    with pytest.raises(Refused):
        graph.apply(f.change(A, B))
    assert graph.generation == 0
    calls = iter((f.rights(), replace(f.rights(), epoch=99)))
    assert Projection(lambda: next(calls), lambda _: True).rank([(A, 3)]) == ()


def test_depth_counts_edges_and_includes_the_longest_incoming_chain():
    f = Fixture()
    for n in range(31):
        f.link(ref(n), ref(n + 1))
    assert f.graph.rank([(A, 1)]) == (ref(31),)
    f.link(ref(31), ref(32))
    assert f.graph.rank([(A, 1)]) == (ref(32),)
    with pytest.raises(Refused):
        f.link(ref(32), ref(33))
    assert f.graph.rank([(A, 1)]) == (ref(32),)
    assert f.graph.generation == 32
