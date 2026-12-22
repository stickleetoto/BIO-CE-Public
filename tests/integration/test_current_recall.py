# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Current-only search against synthetic FTS, revision and replacement rows."""

from uuid import uuid4

import pytest

from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.project_state import Evidence
from bio_ce.storage.current_recall import CurrentRecall
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.replacement_store import ReplacementStore
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from bio_ce.supersession import Action, Change, RankStatus, Rights


BLUE = MemoryScope("project:blue", "default")
RED = MemoryScope("project:red", "default")
SCOPES = {"blue": BLUE, "red": RED}
MOMENT = "2024-01-01T00:00:00Z"


class Directory:
    def __init__(self, store):
        self.store = store
        self.authority = Rights(0, frozenset(), frozenset())
        self.links = self.open_links(store)
        self.recall = CurrentRecall(store, self.links)

    def open_links(self, store):
        return ReplacementStore(store, lambda: self.authority, scope_of=SCOPES.__getitem__)

    def grant(self, refs):
        rows = frozenset(refs)
        self.authority = Rights(self.authority.epoch + 1, rows, rows)

    def add(self, title, body="Notes", space="blue", **options):
        options.setdefault("recorded_at", MOMENT)
        options.setdefault("source", SourceProvenance("user-entered", "synthetic"))
        row = self.store.add(SCOPES[space], title=title, content=body, **options)
        ref = Evidence(space, row.memory_id, row.revision_id)
        self.grant(self.authority.readable | {ref})
        return ref

    def link(self, sources, target):
        if isinstance(sources, Evidence):
            sources = (sources,)
        change = Change(uuid4().hex, self.links.generation, Action.LINK, sources, target)
        self.links.apply(change, actor="user_app", confirmed_by="user_app", confirm=lambda _: True)

    def search(self, query="quartz", scopes=(BLUE,), **options):
        return self.recall.search_checked(scopes, query, **options)


@pytest.fixture
def directory(tmp_path):
    with SQLiteMemoryStore(tmp_path / "memories.sqlite3") as store:
        ensure_schema(store, initialize=True)
        yield Directory(store)


def ids(result):
    assert result.status is RankStatus.COMPLETE
    return [hit.memory_id for _, hit in result.rows]


def test_entry_only_match_rebuilds_every_display_field_from_terminal(directory):
    d = directory
    a = d.add("Quartz predecessor", "Old private text", source=SourceProvenance("user-entered", "old-sentinel"))
    b = d.add("Intermediate")
    source = SourceProvenance("user-entered", "current", {"origin": "approved"})
    text = "Current notes " * 30
    c = d.add("New title", text, source=source, recorded_at="2025-01-02T00:00:00Z",
              valid_from="2025-01-01T00:00:00Z", valid_until="2999-01-01T00:00:00Z")
    d.link(a, b)
    d.link(b, c)
    result = d.search()
    assert ids(result) == [c.memory_id] and result.total == 1
    (scope, hit), = result.rows
    latest = d.store.read(BLUE, c.memory_id)
    assert scope == BLUE and hit.revision_id == c.revision_id and hit.rank == 1
    assert hit.title == "New title" and hit.preview == text[:240] and hit.truncated
    assert hit.source == source and hit.recorded_at == latest.recorded_at
    assert (hit.valid_from, hit.valid_until) == (latest.valid_from, latest.valid_until)
    for private in (a.memory_id, b.memory_id, "old-sentinel", "Old private text"):
        assert private not in repr(result.rows)


def test_refill_beyond_the_legacy_bm25_pool_and_count_all_unique_terminals(directory):
    d = directory
    with d.store.together():
        entries = tuple(d.add("Quartz", memory_id=f"mem_{n:08d}") for n in range(201))
        target = d.add("Destination")
        tail = d.add("Quartz", memory_id="mem_99999999")
    d.link(entries, target)
    assert tail.memory_id not in {hit.memory_id for hit in d.store.search(BLUE, "quartz", limit=50)}
    result = d.search(limit=2)
    assert set(ids(result)) == {target.memory_id, tail.memory_id}
    assert [hit.rank for _, hit in result.rows] == [1, 2]
    assert result.total == 2
    assert d.search(limit=1).total == 2
    assert ids(d.search(limit=1, exclude={target.memory_id})) == [tail.memory_id]


def test_equal_scores_prefer_independent_direct_match_before_id_as_proposed(directory):
    # Proposed ordering for this opt-in path only. Existing product tie rules remain unchanged.
    d = directory
    a = d.add("Quartz", memory_id="mem_10000000")
    b = d.add("Destination", memory_id="mem_00000000")
    direct = d.add("Quartz", memory_id="mem_90000000")
    d.link(a, b)
    assert ids(d.search()) == [direct.memory_id, b.memory_id]


@pytest.mark.parametrize("position", [0, 1, 2])
@pytest.mark.parametrize("reason", ["denied", "flagged"])
def test_blocked_endpoints_never_promote_or_disclose_a_path(directory, position, reason):
    d = directory
    a, b, c = d.add("Quartz"), d.add("Middle"), d.add("Destination")
    d.link(a, b)
    d.link(b, c)
    blocked = (a, b, c)[position]
    if reason == "denied":
        d.grant(d.authority.readable - {blocked})
    result = d.search(exclude={blocked.memory_id} if reason == "flagged" else ())
    assert ids(result) == [] and result.total == 0
    if position != 2:
        assert ids(d.search("destination")) == [c.memory_id]


def test_other_space_count_uses_the_same_scope_intersection_and_dedup_before_limit(directory):
    d = directory
    a = d.add("Quartz", space="red")
    b = d.add("Quartz", space="red")
    c = d.add("Quartz", space="red")
    direct = d.add("Quartz", space="red")
    hidden = d.add("Quartz hidden", space="red")
    d.link((a, b), c)
    d.grant(d.authority.readable - {hidden})
    assert d.search(scopes=(BLUE,)).total == 0
    other = d.search(scopes=(RED, RED), limit=1)
    assert len(ids(other)) == 1 and other.total == 2
    assert set(ids(d.search(scopes=(BLUE, RED)))) == {c.memory_id, direct.memory_id}
    d.grant([])
    assert d.search(scopes=(RED,)).total == 0


def test_search_during_revoke_and_regrant_is_not_a_verified_empty_result(directory):
    d = directory
    a = d.add("Quartz")
    assert d.search("nohits").total == 0
    seen = []

    def revoke_during_fts(sql):
        if not seen and "memory_fts" in sql.lower() and "match" in sql.lower():
            seen.append(True)
            d.grant([])
            d.grant([a])

    d.store._connection.set_trace_callback(revoke_during_fts)
    try:
        result = d.search()
    finally:
        d.store._connection.set_trace_callback(None)
    assert seen and result.status is RankStatus.INVALIDATED
    assert result.rows == () and result.total is None
    assert ids(d.search()) == [a.memory_id]


def test_budget_exhaustion_is_not_a_partial_page_or_a_miss(directory):
    d = directory
    d.add("Quartz")
    d.add("Quartz")
    result = d.search(budget=1, limit=1)
    assert result.status is RankStatus.UNAVAILABLE
    assert result.rows == () and result.total is None


def test_old_fts_revision_cannot_rescue_a_stale_link_and_restart_keeps_suppression(directory):
    d = directory
    a, b = d.add("Quartz"), d.add("Destination")
    d.link(a, b)
    revised = d.store.revise(BLUE, a.memory_id, expected_revision_id=a.revision_id,
                             title="Garnet", content="New notes", source=SourceProvenance("user-entered", "edit"))
    d.grant([Evidence("blue", a.memory_id, revised.revision_id), b])
    with SQLiteMemoryStore(d.store.path, read_only=True) as reopened:
        recall = CurrentRecall(reopened, d.open_links(reopened))
        assert ids(recall.search_checked([BLUE], "quartz")) == []
        assert ids(recall.search_checked([BLUE], "garnet")) == []
        assert ids(recall.search_checked([BLUE], "destination")) == [b.memory_id]


def test_deleted_terminal_never_falls_back_to_old_text_or_a_phantom_count(directory):
    d = directory
    a, b = d.add("Quartz"), d.add("Destination")
    d.link(a, b)
    d.store.erase(BLUE, [b.memory_id])
    d.grant([a])
    result = d.search()
    assert ids(result) == [] and result.total == 0
