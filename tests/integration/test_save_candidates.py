# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Verify the experimental save path without enabling it for normal clients."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from bio_ce.auto_memory import AutoMemoryWriter
from bio_ce.control_store import AccessDenied, ControlStore, MODE_AUTO_MEMORY, control_database_for
from bio_ce.core.models import SourceProvenance
from bio_ce.mcp_server import ToolError, UNAVAILABLE_MESSAGE, create_mcp_server
from bio_ce.memory_policy import similarity
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


SOURCE = SourceProvenance("fixture", "save-order")
SAVE = dict(title="Weekly", content="The user prefers weekly summaries.", category="preference",
            confidence="high", evidence="user_stated")


@pytest.fixture
def setup_save(tmp_path):
    path = tmp_path / "memories.sqlite3"
    with SQLiteMemoryStore(path) as store, ControlStore(control_database_for(path)) as control:
        grant, _ = control.create_grant("claude", mode=MODE_AUTO_MEMORY)
        yield path, control, grant.connection_id, store


def writer(setup_save, route="adaptive", target="general", **kw):
    path, control, cid, _ = setup_save
    return AutoMemoryWriter(path, control, connection_id=cid, scope=control.space(target).curated,
                            candidate_route=route, **kw)


@pytest.mark.parametrize("route", ["legacy", "per_scope", "single_match", "adaptive"])
def test_destination_wins_and_permission_set_controls_route(setup_save, monkeypatch, route):
    _, ctl, cid, store = setup_save
    general = ctl.space("general")
    other = ctl.create_space("Other")
    seen = []
    lookup = SQLiteMemoryStore.search_by_scope

    def capture(self, scopes, *args, **kwargs):
        seen.append(list(scopes))
        return lookup(self, scopes, *args, **kwargs)

    monkeypatch.setattr(SQLiteMemoryStore, "search_by_scope", capture)
    ctl.set_personal_enabled(True)
    ctl.set_personal_access(cid, can_read=True, can_write=True)
    for space in (PERSONAL_SPACE, general, other):
        store.add(space.curated, title=SAVE["title"], content=SAVE["content"], source=SOURCE)
    first = writer(setup_save, route, other.space_id).create(**SAVE)
    assert first["status"] == "already_exists" and first["existing_space"] == "Other"
    assert seen == ([[other.curated, general.curated]] if route in ("single_match", "adaptive") else [])
    seen.clear()
    ctl.set_connection_settings(cid, all_projects=False)
    assert writer(setup_save, route).create(**SAVE)["existing_space"] == "General"
    assert seen == ([[general.curated]] if route == "single_match" else [])


@pytest.mark.parametrize("route", ["per_scope", "single_match", "adaptive"])
def test_similarity_threshold_containment_and_marked_notices(setup_save, route):
    _, ctl, _, store = setup_save
    other = ctl.create_space("Planning").curated
    prefix = "The user prefers weekly summaries "
    baseline = prefix + "aaaaaaaaa"
    near = prefix + "bbbbbbbbb"
    assert similarity("Weekly " + baseline, "Weekly " + near) == 0.82
    hit = store.add(other, title="Weekly", content=near, source=SOURCE)
    longer = store.add(other, title="Weekly schedule for recurring events", content=baseline + " thereafter",
                       source=SOURCE)
    marked = store.add(other, title="Weekly", content=prefix + "ccccccccc", source=SOURCE)
    ctl.flag_wrong(marked.memory_id, marked.revision_id, project=other.project, namespace=other.namespace)
    result = writer(setup_save, route).create(**{**SAVE, "content": baseline})
    assert result["status"] == "created"
    assert {item["memory_id"] for item in result["similar"]} == {hit.memory_id, longer.memory_id}
    assert marked.memory_id not in repr(result)


@pytest.mark.parametrize("moment", ["before", "after"])
def test_changed_grant_stops_before_commit(setup_save, monkeypatch, moment):
    _, ctl, cid, store = setup_save
    other = ctl.create_space("Limited")
    store.add(other.curated, title=SAVE["title"], content=SAVE["content"], source=SOURCE)
    lookup = SQLiteMemoryStore.search_by_scope
    count = []

    def change(self, *args, **kwargs):
        count.append(1)
        hits = lookup(self, *args, **kwargs)
        ctl.set_connection_settings(cid, all_projects=False)
        return hits

    monkeypatch.setattr(SQLiteMemoryStore, "search_by_scope", change)
    instance = writer(setup_save)
    if moment == "before":
        ctl.revoke(cid)
    with pytest.raises(AccessDenied):
        instance.create(**SAVE)
    assert len(count) == (1 if moment == "after" else 0)
    assert store.count_current(ctl.space("general").curated) == 0


def test_revalidate_authenticated_client_at_commit(setup_save):
    _, ctl, _, store = setup_save
    ctl.create_space("Other")
    calls = []

    def revalidate():
        calls.append(1)
        if ctl._held:
            raise AccessDenied("Access changed.")

    with pytest.raises(AccessDenied):
        writer(setup_save, revalidate=revalidate).create(**SAVE)
    assert len(calls) >= 2
    assert store.count_current(ctl.space("general").curated) == 0


def test_rotated_token_does_not_return_a_duplicate(setup_save, monkeypatch):
    path, ctl, cid, store = setup_save
    token = ctl.reissue_token(cid)
    scope = ctl.create_space("Planning").curated
    store.add(scope, title=SAVE["title"], content=SAVE["content"], source=SOURCE)
    server, close = create_mcp_server(path, connection_id=cid, token=token, candidate_route="adaptive")
    lookup = SQLiteMemoryStore.search_by_scope
    rotated = []

    def rotate(self, *args, **kwargs):
        hits = lookup(self, *args, **kwargs)
        ctl.reissue_token(cid)
        rotated.append(True)
        return hits

    monkeypatch.setattr(SQLiteMemoryStore, "search_by_scope", rotate)
    try:
        with pytest.raises(ToolError) as exc:
            asyncio.run(server.call_tool("bio_memory_create", {**SAVE, "space": "General"}))
        assert rotated == [True]
        assert str(exc.value).endswith(UNAVAILABLE_MESSAGE)
        assert "Planning" not in str(exc.value)
        assert store.count_current(ctl.space("general").curated) == 0
    finally:
        close()


def test_one_bound_scope_does_not_consult_other_spaces(setup_save):
    path, ctl, _, store = setup_save
    scope = ctl.create_space("Restricted").curated
    general = ctl.space("general").curated
    grant, _ = ctl.create_grant("codex", mode=MODE_AUTO_MEMORY, project=scope.project, namespace=scope.namespace)
    store.add(general, title=SAVE["title"], content=SAVE["content"], source=SOURCE)
    instance = AutoMemoryWriter(path, ctl, scope=scope, connection_id=grant.connection_id, candidate_route="adaptive")
    result = instance.create(**SAVE)
    assert result["status"] == "created" and "similar" not in result
    assert store.count_current(scope) == 1
    with pytest.raises(AccessDenied):
        AutoMemoryWriter(path, ctl, scope=general, connection_id=grant.connection_id,
                         candidate_route="adaptive").create(**SAVE)


def test_another_connection_opening_can_invalidate_an_empty_read(setup_save, monkeypatch):
    path, ctl, _, store = setup_save
    ctl.create_space("Planning")
    lookup = SQLiteMemoryStore.search_by_scope
    versions = []

    def reopen(self, *args, **kwargs):
        hits = lookup(self, *args, **kwargs)
        versions.append(self.data_version())
        if len(versions) == 1:
            with SQLiteMemoryStore(path) as other:
                other.add(ctl.space("general").curated, title="Unrelated", content="Other", source=SOURCE)
        return hits

    monkeypatch.setattr(SQLiteMemoryStore, "search_by_scope", reopen)
    assert writer(setup_save).create(**SAVE)["status"] == "created"
    assert len(versions) == 2 and versions[0] != versions[1]
    assert store.count_current(ctl.space("general").curated) == 2


def test_changed_titles_are_filtered_by_scope_before_matching(setup_save):
    _, ctl, _, store = setup_save
    general = ctl.space("general").curated
    other = ctl.create_space("Another").curated
    mark = store.change_mark()
    store.add(general, title="Local", content="Notes", source=SOURCE)
    store.add(other, title="Outside", content="Notes", source=SOURCE)
    visited = []
    store.current_changed_since(mark, [general], title_matches=lambda title: visited.append(title) or True)
    assert set(visited) == {"Local"}
    visited.clear()
    assert store.current_changed_since(mark, [], title_matches=lambda title: visited.append(title) or True) == []
    assert not visited


def test_committed_duplicate_is_decided_before_retrying_under_churn(setup_save, monkeypatch):
    path, ctl, _, store = setup_save
    other = ctl.create_space("Project").curated
    lookup = SQLiteMemoryStore.search_by_scope
    changed = []

    def concurrent_save(self, *args, **kwargs):
        hits = lookup(self, *args, **kwargs)
        with SQLiteMemoryStore(path) as peer:
            if not changed:
                peer.add(other, title=SAVE["title"], content=SAVE["content"], source=SOURCE)
            peer.add(other, title="Unrelated", content="Background change", source=SOURCE)
        changed.append(True)
        return hits

    monkeypatch.setattr(SQLiteMemoryStore, "search_by_scope", concurrent_save)
    result = writer(setup_save).create(**SAVE)
    assert result["status"] == "already_exists" and result["existing_space"] == "Project"
    assert len(changed) == 1
    assert store.count_current(ctl.space("general").curated) == 0


def test_simultaneous_equal_writes_across_spaces(setup_save, monkeypatch):
    path, ctl, cid, store = setup_save
    scopes = (ctl.space("general").curated, ctl.create_space("Project").curated)
    barrier = Barrier(2, timeout=10)
    lookup = SQLiteMemoryStore.search_by_scope

    initial = set()

    def aligned(self, *args, **kwargs):
        hits = lookup(self, *args, **kwargs)
        # Both first reads must be empty. A generation retry by just one writer must not
        # wait for a peer that has already left the read phase.
        if self not in initial:
            assert not hits
            initial.add(self)
            barrier.wait()
        return hits

    monkeypatch.setattr(SQLiteMemoryStore, "search_by_scope", aligned)

    def save(scope):
        with ControlStore(control_database_for(path)) as control:
            return AutoMemoryWriter(path, control, scope=scope, connection_id=cid,
                                    candidate_route="adaptive").create(**SAVE)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(save, scopes))
    assert len(initial) == 2
    assert sorted(r["status"] for r in results) == ["already_exists", "created"]
    assert results[0]["memory_id"] == results[1]["memory_id"]
    assert sum(store.count_current(s) for s in scopes) == 1
