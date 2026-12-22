# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Approved replacement events, current reads and lifecycle changes in synthetic stores."""

from dataclasses import replace
import sqlite3
from uuid import uuid4

import pytest

from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.project_state import Evidence
from bio_ce.storage.replacement_store import ReplacementStore
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from bio_ce.supersession import Action, Change, RankResult, RankStatus, Refused, Rights


BLUE = MemoryScope("project:blue", "default")
RED = MemoryScope("project:red", "default")
SOURCE = SourceProvenance("user-entered", "test")


def evidence(row, space="blue"):
    return Evidence(space, row.memory_id, row.revision_id)


def approve(_):
    return True


class Repository:
    def __init__(self, store):
        self.store = store
        self.refs = [self.add() for _ in range(4)]
        self.authorize(*self.refs)
        self.links = self.open(store)

    def add(self, scope=BLUE, **options):
        row = self.store.add(scope, title="Synthetic record", content="Notes", source=SOURCE, **options)
        return evidence(row, "blue" if scope == BLUE else "red")

    def open(self, store):
        return ReplacementStore(store, lambda: self.rights, scope_of={"blue": BLUE, "red": RED}.__getitem__)

    def authorize(self, *refs):
        rows = frozenset(refs)
        self.rights = Rights(self.rights.epoch + 1 if hasattr(self, "rights") else 0, rows, rows)

    def request(self, source, target=None, action=Action.LINK, previous=None):
        sources = source if isinstance(source, tuple) else (source,)
        return Change(uuid4().hex, self.links.generation, action, sources, target, previous)

    def apply(self, request, *, confirm=approve, actor="user_app", confirmed_by="user_app"):
        return self.links.apply(request, confirm=confirm, actor=actor, confirmed_by=confirmed_by)

    def results(self, *refs):
        result = self.links.rank_checked([(ref, -i) for i, ref in enumerate(refs)])
        assert result.status is RankStatus.COMPLETE
        return result.rows

    def events(self):
        return self.store._connection.execute("SELECT * FROM replacement_event ORDER BY seq").fetchall()

    def restore(self, ref):
        withdrawn = self.store.retract(BLUE, ref.memory_id, expected_revision_id=ref.revision_id, source=SOURCE)
        return evidence(self.store.restore_retracted(
            BLUE, ref.memory_id, expected_revision_id=withdrawn.revision_id,
            target_revision_id=ref.revision_id, source=SOURCE))


@pytest.fixture
def repo(tmp_path):
    with SQLiteMemoryStore(tmp_path / "memories.sqlite3") as store:
        ensure_schema(store, initialize=True)
        yield Repository(store)


def test_restart_keeps_approved_pair_and_suppression_but_discards_old_confirmation(repo):
    a, b, c, d = repo.refs
    change = repo.request(a, b)
    seen = []

    def confirm(request):
        seen.append(request)
        return True

    assert repo.apply(change, confirm=confirm) == repo.links.generation
    repo.apply(change, confirm=confirm)
    assert seen == [change]
    event, = repo.events()
    assert (event["operation"], event["action"], event["space"]) == (change.request_id, "link", "blue")
    assert (event["src"], event["src_rev"], event["dst"], event["dst_rev"]) == (
        a.memory_id, a.revision_id, b.memory_id, b.revision_id)
    assert event["actor"] == event["confirmed_by"] == "user_app"
    assert event["link"] and event["recorded_at"] and event["effective_at"]
    stale = repo.request(c, d)
    with SQLiteMemoryStore(repo.store.path) as reopened:
        graph = repo.open(reopened)
        assert graph.current(a) is None and graph.current(b) == b
        assert graph.rank_checked([(a, 3)]) == RankResult(RankStatus.COMPLETE, (b,))
        with pytest.raises(Refused):
            graph.apply(stale, confirm=approve, actor="user_app", confirmed_by="user_app")
    assert len(repo.events()) == 1


def test_merge_ranking_is_before_limit_and_hidden_middle_contributes_no_score(repo):
    a, b, c, d = repo.refs
    repo.apply(repo.request((a, b), c))
    assert len(repo.events()) == 2
    assert repo.links.rank_checked([(a, 7), (b, 7), (c, 1), (d, 7)], limit=2).rows == (d, c)
    repo.authorize(a, b, d)
    assert repo.results(a, b, c, d) == (d,)
    repo.authorize(*repo.refs)
    assert repo.results(a, b, c, d) == (c, d)
    assert repo.links.current(d) == d
    assert len(repo.events()) == 2


def test_hidden_middle_breaks_path_even_if_terminal_visible(repo):
    a, b, c, d = repo.refs
    repo.apply(repo.request(a, b))
    repo.apply(repo.request(b, c))
    repo.authorize(a, c, d)
    assert repo.results(a, d, c) == (d, c)
    assert repo.links.current(a) is None
    assert repo.links.current(c) == c


@pytest.mark.parametrize("case", ["no", "truthy", "model_confirm", "unknown_actor", "write", "read", "aba"])
def test_only_exact_current_authority_and_explicit_user_confirmation_can_commit(repo, case):
    a, b, c, d = repo.refs
    if case == "write":
        repo.rights = replace(repo.rights, writable=frozenset((a, c, d)))
    elif case == "read":
        repo.authorize(a, c, d)
    request = repo.request((a, b), c)
    seen = []

    def confirm(change):
        seen.append(change)
        if case == "aba":
            repo.authorize(a, d)
            repo.authorize(*repo.refs)
        return {"no": False, "truthy": 1}.get(case, True)

    with pytest.raises(Refused):
        repo.apply(request, actor="untrusted-role" if case == "unknown_actor" else "user_app",
                   confirmed_by="codex" if case == "model_confirm" else "user_app", confirm=confirm)
    assert seen == ([request] if case in ("no", "truthy", "aba") else [])
    assert repo.events() == []
    assert repo.links.current(a) == a


@pytest.mark.parametrize("case", ["cross_space", "wrong_scope", "past", "future", "revision", "missing"])
def test_live_rights_cannot_bless_a_false_endpoint(repo, case):
    a, b, _, _ = repo.refs
    if case in ("cross_space", "wrong_scope"):
        b = repo.add(RED)
        if case == "wrong_scope":
            b = replace(b, space="blue")
    elif case == "past":
        b = repo.add(valid_until="2001-01-01T00:00:00Z")
    elif case == "future":
        b = repo.add(valid_from="2999-01-01T00:00:00Z")
    elif case == "revision":
        b = replace(b, revision_id=a.revision_id)
    else:
        b = replace(b, memory_id="mem_00000000")
    repo.authorize(a, b)
    with pytest.raises(Refused):
        repo.apply(repo.request(a, b), confirm=lambda _: pytest.fail("invalid pair reached approval"))
    assert repo.events() == []
    if case != "cross_space":
        assert repo.links.current(b) is None


def test_competing_writer_can_commit_during_confirmation_and_invalidates_the_old_cas(repo):
    a, b, c, d = repo.refs
    with SQLiteMemoryStore(repo.store.path) as other:
        graph = repo.open(other)
        competing = Change(uuid4().hex, graph.generation, Action.LINK, (c,), d)

        def commit_peer(_):
            graph.apply(competing, actor="user_app", confirmed_by="user_app", confirm=approve)
            return True

        with pytest.raises(Refused):
            repo.apply(repo.request(a, b), confirm=commit_peer)
    assert repo.results(a, c) == (a, d)
    assert [row["operation"] for row in repo.events()] == [competing.request_id]


def test_projection_write_error_rolls_back_the_event_and_all_sources(repo):
    a, b, c, _ = repo.refs
    db = repo.store._connection

    def deny_projection(action, table, *_):
        if table == "replacement_current" and action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE):
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    db.set_authorizer(deny_projection)
    try:
        with pytest.raises(Refused):
            repo.apply(repo.request((a, b), c))
    finally:
        db.set_authorizer(None)
    assert repo.events() == []
    assert repo.results(a, b) == (a, b)

def test_replace_cancel_reactivate_and_replay_do_not_create_unapproved_pairs(repo):
    a, b, c, d = repo.refs
    original = repo.request(a, b)
    repo.apply(original)
    with pytest.raises(Refused):
        repo.apply(replace(original, target=c))
    with pytest.raises(Refused):
        repo.apply(repo.request(a, c, Action.REPLACE, previous=d))
    replacement = repo.request(a, c, Action.REPLACE, previous=b)
    repo.apply(replacement)
    assert [row["action"] for row in repo.events()] == ["link", "cancel", "link"]
    assert [row["operation"] for row in repo.events()[1:]] == [replacement.request_id] * 2
    assert repo.results(a) == (c,)
    repo.apply(repo.request(a, action=Action.CANCEL, previous=c))
    assert repo.results(a) == ()
    for target in (c, d):
        with pytest.raises(Refused):
            repo.apply(repo.request(a, target, Action.RECONFIRM))
    repo.apply(repo.request(a, action=Action.REACTIVATE))
    assert repo.results(a) == (a,)
    assert [row["action"] for row in repo.events()[-2:]] == ["cancel", "reactivate"]


def test_cycle_fork_and_partial_merge_leave_prior_graph_unchanged(repo):
    a, b, c, d = repo.refs
    repo.apply(repo.request(a, b))
    repo.apply(repo.request(b, c))
    for sources, target in ((c, a), (a, c), ((d, a), c), ((d, d), c)):
        with pytest.raises(Refused):
            repo.apply(repo.request(sources, target))
    assert len(repo.events()) == 2
    assert repo.results(a, d) == (c, d)


def test_full_predecessor_depth_allows_32_edges_and_refuses_33(repo):
    refs = repo.refs + [repo.add() for _ in range(30)]
    repo.authorize(*refs)
    for index in range(32):
        repo.apply(repo.request(refs[index], refs[index + 1]))
    assert repo.results(refs[0]) == (refs[32],)
    with pytest.raises(Refused):
        repo.apply(repo.request(refs[32], refs[33]))
    assert len(repo.events()) == 32


def test_revision_change_blocks_old_route_but_allows_direct_hit_and_same_pair_reapproval(repo):
    a, b, c, d = repo.refs
    repo.apply(repo.request(a, b))
    revised = evidence(repo.store.revise(BLUE, b.memory_id, expected_revision_id=b.revision_id,
                                         title="New title", content="Current notes", source=SOURCE))
    repo.authorize(a, revised, c, d)
    assert repo.results(a, d, revised) == (d, revised)
    assert repo.links.current(b) is None and repo.links.current(revised) == revised
    with pytest.raises(Refused):
        repo.apply(repo.request(a, c, Action.RECONFIRM))
    repo.apply(repo.request(a, revised, Action.RECONFIRM))
    assert repo.results(a) == (revised,)
    assert repo.events()[-1]["dst_rev"] == revised.revision_id


def test_round_trip_move_does_not_reconnect_unchanged_revisions(repo):
    a, b, c, d = repo.refs
    repo.apply(repo.request(a, b))
    repo.store.move(BLUE, RED, [b.memory_id, d.memory_id])
    moved_b, moved_d = replace(b, space="red"), replace(d, space="red")
    repo.authorize(a, moved_b, c, moved_d)
    assert repo.results(a, moved_d, moved_b) == (moved_d, moved_b)
    repo.store.move(RED, BLUE, [b.memory_id, d.memory_id])
    repo.authorize(*repo.refs)
    assert repo.results(a, d, b) == (d, b)


def test_retracted_destination_needs_reactivation_before_reconfirming_original_pair(repo):
    a, b, c, d = repo.refs
    repo.apply(repo.request(a, b))
    restored = repo.restore(b)
    independent = repo.restore(d)
    repo.authorize(a, restored, c, independent)
    assert repo.results(a, restored, independent) == (independent,)
    with pytest.raises(Refused):
        repo.apply(repo.request(a, restored, Action.RECONFIRM))
    repo.apply(repo.request(restored, action=Action.REACTIVATE))
    assert repo.results(a) == () and repo.links.current(restored) == restored
    repo.apply(repo.request(a, restored, Action.RECONFIRM))
    assert repo.results(a) == (restored,)


def test_erased_destination_leaves_only_predecessor_suppression(repo):
    a, b, c, d = repo.refs
    repo.apply(repo.request(a, b))
    repo.store.erase(BLUE, [b.memory_id])
    repo.authorize(a, c, d)
    assert repo.events() == []
    row, = repo.store._connection.execute("SELECT src, event_seq, dst, usable FROM replacement_current")
    assert tuple(row) == (a.memory_id, None, None, 0)
    assert repo.results(a, c) == (c,)
    with pytest.raises(Refused):
        repo.apply(repo.request(a, c, Action.RECONFIRM))
    repo.apply(repo.request(a, action=Action.REACTIVATE))
    assert repo.links.current(a) == a


def test_eligible_routes_spend_budget_before_dedup_and_changes_are_not_empty_success(repo):
    a, b, c, d = repo.refs
    repo.apply(repo.request((a, b), c))
    repo.authorize(a, b, c)
    assert repo.links.rank_checked([(d, 5)]) == RankResult(RankStatus.COMPLETE)
    assert repo.links.rank_checked([(d, 5), (a, 4)], budget=1) == RankResult(RankStatus.COMPLETE, (c,))
    assert repo.links.rank_checked([(a, 4), (b, 2)], budget=1) == RankResult(RankStatus.UNAVAILABLE)
    assert repo.links.rank_checked([(a, float("nan"))]) == RankResult(RankStatus.UNAVAILABLE)

    def changing():
        yield a, 3
        repo.authorize(d)
        repo.authorize(a, b, c)

    assert repo.links.rank_checked(changing()) == RankResult(RankStatus.INVALIDATED)


def test_unverifiable_current_event_does_not_certify_a_miss_or_revive_source(repo):
    a, b, _, _ = repo.refs
    repo.apply(repo.request(a, b))
    with repo.store.together():
        repo.store._connection.execute("UPDATE replacement_current SET event_seq=999999 WHERE src=?", (a.memory_id,))
    assert repo.links.rank_checked([(a, 3)]) == RankResult(RankStatus.UNAVAILABLE)
    assert repo.links.current(a) is None


def test_retracted_source_loses_its_old_link_even_after_restoration(repo):
    a, b, c, d = repo.refs
    repo.apply(repo.request(a, b))
    repo.apply(repo.request(b, c))
    restored = repo.restore(b)
    repo.authorize(a, restored, c, d)
    assert repo.results(a, restored, c) == (c,)
    with pytest.raises(Refused):
        repo.apply(repo.request(restored, c, Action.RECONFIRM))
    repo.apply(repo.request(restored, action=Action.REACTIVATE))
    assert repo.results(a, restored, c) == (restored, c)
    repo.apply(repo.request(a, restored, Action.RECONFIRM))
    assert repo.results(a) == (restored,)
