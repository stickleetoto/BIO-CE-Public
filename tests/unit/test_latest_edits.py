# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Only trusted, contiguous ordinary edits may carry approved links forward."""

from dataclasses import replace

import pytest

from bio_ce.latest_evidence import LatestEvidence
from bio_ce.project_state import Evidence
from bio_ce.supersession import Action, Change, Refused, Rights


A, B, C, D = (Evidence("blue", f"mem_{i:08d}", f"rev_{i:064x}") for i in range(4))
A2, B2, C2, B3 = (replace(ref, revision_id="rev_" + x * 64)
                  for ref, x in zip((A, B, C, B), "abcf"))


class Directory:
    def __init__(self):
        rows = frozenset((A, B, C, D))
        self.view = Rights(0, rows, rows)
        self.reader = LatestEvidence(lambda: self.view, lambda _: True)

    def advance(self, *pairs, invalidated=(), attest=True):
        rows = (self.view.readable - {old for old, _ in pairs}) | {new for _, new in pairs}
        self.view = Rights(self.view.epoch + 1, rows, rows)
        if attest:
            self.reader.advance(edits=pairs, invalidated=invalidated)
        else:
            self.reader.advance(invalidated=invalidated)

    def hits(self, *refs):
        return self.reader.search("blue", lambda: ((ref, 10 - i) for i, ref in enumerate(refs)))

    def link(self, *refs):
        n = self.reader.generation
        return self.reader.apply(Change(f"link{n}", n, Action.LINK, refs[:-1], refs[-1]))


def test_tokenscope_only_hit_follows_two_authorized_nodescope_edits():
    d = Directory()
    d.link(A, B)
    assert d.hits(A) == (B,)
    d.advance((B, B2))
    assert d.hits(A) == (B2,)
    assert d.hits(B) == () and d.reader.current(A) is None
    d.advance((B2, B3))
    assert d.hits(A) == (B3,)
    assert d.reader.current(B3) == B3
    assert d.reader.current(B2) is None


@pytest.mark.parametrize("pairs,source,target", [
    (((A, A2),), A2, C),
    (((B, B2),), A, C),
    (((C, C2),), A, C2),
    (((A, A2), (B, B2), (C, C2)), A2, C2),
])
def test_chain_and_merge_follow_only_current_entries(pairs, source, target):
    d = Directory()
    d.link(A, D, B)
    d.link(B, C)
    d.advance(*pairs)
    assert d.hits(source) == (target,)
    assert d.hits(D) == (target,)
    assert d.hits(source, D, target) == (target,)
    assert d.hits(*(old for old, _ in pairs)) == ()


def test_unknown_revision_gap_never_becomes_a_trusted_edit_retroactively():
    d = Directory()
    d.link(A, B)
    d.advance((B, B2), attest=False)
    assert d.hits(A, D, B2) == (D, B2)
    d.advance((B2, B3))
    assert d.hits(A, D, B3) == (D, B3)
    generation = d.reader.generation
    d.reader.apply(Change("renew", generation, Action.RECONFIRM, (A,), B3))
    assert d.hits(A) == (B3,)


def test_cancel_after_edit_does_not_restore_a_previous_link_or_reactivate_its_source():
    d = Directory()
    d.link(A, B)
    d.reader.apply(Change("replace", 1, Action.REPLACE, (A,), C, B))
    d.advance((A, A2), (C, C2))
    n = d.reader.generation
    d.reader.apply(Change("end", n, Action.CANCEL, (A2,), None, C2))
    assert d.hits(A2) == ()
    assert d.hits(B, C2) == (B, C2)


@pytest.mark.parametrize("which", ["read", "move", "restore", "invalidated"])
def test_lifecycle_breaks_cannot_reattach_the_old_chain(which):
    d = Directory()
    d.link(A, B)
    d.link(B, C)
    d.advance((B, B2))
    if which == "move":
        moved = replace(B2, space="red")
        d.advance((B2, moved), attest=False)
        assert d.hits(A, D, C) == (D, C)
        d.advance((moved, B2), attest=False)
    elif which == "restore":
        d.advance((B2, B), attest=False)
    elif which == "read":
        saved = d.view
        d.view = Rights(saved.epoch + 1, saved.readable - {B2}, saved.writable - {B2})
        d.reader.advance()
        assert d.hits(A, D, C) == (D, C)
        d.view = replace(saved, epoch=saved.epoch + 2)
        d.reader.advance()
    else:
        # Same-epoch withdrawal and recovery are supplied by the lifecycle owner.
        d.advance(invalidated=(B2,))
    assert d.hits(A, B, B2, D, C) == (D, C)
    assert d.reader.current(A) is None


@pytest.mark.parametrize("issue", ["move", "same", "wrong-id", "duplicate", "withdrawn", "stale", "rollback"])
def test_contradictory_edit_attestation_cannot_enable_reads(issue):
    d = Directory()
    d.link(A, B)
    if issue == "rollback":
        d.advance((B, B2))
    with pytest.raises(Refused):
        if issue == "move":
            d.advance((B, replace(B2, space="red")))
        elif issue == "same":
            d.advance((B, B))
        elif issue == "wrong-id":
            d.advance((B, C2))
        elif issue == "duplicate":
            d.advance((B, B2), (B, B2))
        elif issue == "withdrawn":
            d.advance((B, B2), invalidated=(B,))
        elif issue == "rollback":
            d.advance((B2, B))
        else:
            d.advance((B3, B2))
    assert d.hits(A, B, B2) == ()


def test_ordinary_edit_during_candidate_scan_invalidates_all_old_results():
    d = Directory()
    d.link(A, B)

    def entries():
        yield A, 10
        d.advance((B, B2))
        yield D, 2

    assert d.reader.search("blue", entries) == ()
    assert d.hits(A, D) == (B2, D)
