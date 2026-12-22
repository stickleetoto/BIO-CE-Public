# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Exercise the real opt-in create path with synthetic, isolated stores."""

import asyncio
from concurrent.futures import ThreadPoolExecutor

import pytest

from bio_ce import narrow_exact
from bio_ce.auto_memory import AutoMemoryWriter
from bio_ce.control_store import AccessDenied, ControlStore, MODE_AUTO_MEMORY, control_database_for
from bio_ce.core.models import SnapshotChangedError, SourceProvenance
from bio_ce.mcp_server import ToolError, create_mcp_server
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


SOURCE = SourceProvenance("fixture", "synthetic:narrow-writer")
ITEM = dict(title="Build", content="The user prefers C in weekly review notes.",
            category="preference", confidence="high", evidence="user_stated")


@pytest.fixture
def lab(tmp_path):
    path = tmp_path / "memories.sqlite3"
    with SQLiteMemoryStore(path) as db, ControlStore(control_database_for(path)) as ctl:
        grant, _ = ctl.create_grant("claude", mode=MODE_AUTO_MEMORY)
        dest = ctl.space("general")
        other = ctl.create_space("Other")
        writer = AutoMemoryWriter(path, ctl, scope=dest.curated, connection_id=grant.connection_id,
                                  candidate_route="narrow_exact")
        yield writer, db, dest, other


def test_default_untouched_and_no_index_under_lock(lab, monkeypatch):
    writer, db, dest, _ = lab
    called = []
    collect = narrow_exact.collect

    def capture(store, *args):
        assert not store._connection.in_transaction and not writer.control._held
        called.append(True)
        return collect(store, *args)

    monkeypatch.setattr(narrow_exact, "collect", capture)
    default = AutoMemoryWriter(db.path, writer.control, scope=dest.curated, connection_id=writer.connection_id)
    assert default.create(**ITEM)["status"] == "created"
    assert not called
    assert writer.create(**ITEM)["status"] == "already_exists"
    assert called == [True]


def test_tie_boundaries_and_destination_priority_in_real_writer(lab):
    writer, db, dest, other = lab
    with db.together():
        for i in range(25):
            db.add(dest.curated, title=ITEM["title"], content=ITEM["content"].replace(" C ", " C++ "),
                   source=SOURCE, memory_id=f"mem_{i:010d}")
        for i, space in ((90, dest), (80, dest), (30, other)):
            db.add(space.curated, title=ITEM["title"], content=ITEM["content"],
                   source=SOURCE, memory_id=f"mem_{i:010d}")
    result = writer.create(**ITEM)
    assert (result["status"], result["existing_space"], result["memory_id"]) == (
        "already_exists", "General", "mem_0000000080")
    assert db.count_current(dest.curated) == 27


@pytest.mark.parametrize("allow_other", [True, False])
def test_policy_order_matches_exact_and_only_long_hits_need_detail(lab, monkeypatch, allow_other):
    from bio_ce.candidate_window import CandidateWindow

    writer, db, dest, other = lab
    writer.control.set_connection_settings(writer.connection_id, all_projects=allow_other)
    for index, space in enumerate((dest, other)):
        with db.together():
            for i in reversed(range(22)):
                db.add(space.curated, title="Build", content="Current review notes for build.",
                       source=SOURCE, memory_id=f"mem_{index:02d}{i:08d}")
            db.add(space.curated, title="Build " * 4, content="review notes " * 60,
                   source=SOURCE, memory_id=f"mem_long{index:08d}")
    # Compare exactly the existing policy input, including complete bodies and order.
    scopes = writer._candidate_spaces()
    baseline = AutoMemoryWriter(db.path, writer.control, connection_id=writer.connection_id,
                                scope=dest.curated, candidate_route="exact")
    query = "Build\nreview notes"
    expected = baseline._similar_everywhere(db, query, scopes)
    calls = []
    original = db.read

    def counted(scope, memory_id):
        calls.append(memory_id)
        return original(scope, memory_id)

    monkeypatch.setattr(db, "read", counted)
    window = CandidateWindow.capture(writer, db)
    actual = window.ranked(writer, db, scopes, query, "2026-12-21T00:00:00.000000Z")
    assert actual == expected
    assert calls == [mid for mid, text in expected[0] if len(text.partition("\n")[2]) > 240]
    assert len(actual[0]) == 5 * len(scopes)
    assert all(space in scopes for space in actual[1].values())


@pytest.mark.parametrize("use_peer", [False, True])
@pytest.mark.parametrize("existing", [False, True])
def test_access_loss_then_restore_is_detected_even_with_equal_final_scopes(lab, monkeypatch, use_peer, existing):
    writer, db, dest, other = lab
    if existing:
        db.add(other.curated, title=ITEM["title"], content=ITEM["content"], source=SOURCE)
    original = narrow_exact.collect
    with ControlStore(writer.control.path) as peer:
        ctl = peer if use_peer else writer.control

        def toggle(*args):
            result = original(*args)
            ctl.set_connection_settings(writer.connection_id, all_projects=False)
            ctl.set_connection_settings(writer.connection_id, all_projects=True)
            return result

        monkeypatch.setattr(narrow_exact, "collect", toggle)
        with pytest.raises(AccessDenied):
            writer.create(**ITEM)
    assert db.count_current(dest.curated) == 0


def test_permission_change_after_ranking_blocks_exact_scan(lab, monkeypatch):
    writer, db, dest, _ = lab
    search = SQLiteMemoryStore.search_by_scope

    def revoke(*args, **kwargs):
        result = search(*args, **kwargs)
        writer.control.set_connection_settings(writer.connection_id, all_projects=False)
        return result

    monkeypatch.setattr(SQLiteMemoryStore, "search_by_scope", revoke)
    monkeypatch.setattr(narrow_exact, "collect", lambda *_: pytest.fail("read after access change"))
    with pytest.raises(AccessDenied):
        writer.create(**ITEM)
    assert db.count_current(dest.curated) == 0


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("operation", ["audit", "other_grant", "hidden_flag", "hidden_space"])
def test_parallel_unrelated_control_writes_do_not_deny_or_change_selection(
    lab, monkeypatch, operation, existing,
):
    writer, db, dest, other = lab
    writer.control.set_connection_settings(writer.connection_id, all_projects=False)
    outside = db.add(other.curated, title=ITEM["title"], content=ITEM["content"], source=SOURCE)
    if existing:
        local = db.add(dest.curated, title=ITEM["title"], content=ITEM["content"], source=SOURCE)
    original = narrow_exact.collect
    calls = []

    def unrelated():
        with ControlStore(writer.control.path) as peer:
            if operation == "audit":
                peer.record(host="codex", connection_id=None, action="read", outcome="ok")
            elif operation == "other_grant":
                peer.create_grant("codex", mode=MODE_AUTO_MEMORY)
            elif operation == "hidden_space":
                peer.rename_space(other.space_id, "Hidden schedule")
            else:
                peer.flag_wrong(outside.memory_id, outside.revision_id, project=other.curated.project,
                                namespace=other.curated.namespace)

    def change(*args):
        result = original(*args)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(unrelated).result(timeout=15)
        calls.append(True)
        return result

    monkeypatch.setattr(narrow_exact, "collect", change)
    result = writer.create(**ITEM)
    assert calls == [True]
    assert result["status"] == ("already_exists" if existing else "created")
    assert db.count_current(dest.curated) == 1
    assert outside.memory_id not in repr(result) and "Hidden schedule" not in repr(result)
    if existing:
        assert result["memory_id"] == local.memory_id


def test_new_flag_in_relevant_scope_stops_commit(lab, monkeypatch):
    writer, db, dest, _ = lab
    row = db.add(dest.curated, title=ITEM["title"], content=ITEM["content"], source=SOURCE)
    original = narrow_exact.collect

    def flag(*args):
        result = original(*args)
        writer.control.flag_wrong(row.memory_id, row.revision_id, project=dest.curated.project,
                                  namespace=dest.curated.namespace)
        return result

    monkeypatch.setattr(narrow_exact, "collect", flag)
    with pytest.raises(AccessDenied):
        writer.create(**ITEM)
    assert db.count_current(dest.curated) == 1


def test_same_handle_mutation_after_negative_cannot_authorize_insert(lab, monkeypatch):
    writer, db, dest, _ = lab
    original = narrow_exact.collect

    def insert_on_same_handle(store, *args):
        result = original(store, *args)
        store.add(dest.curated, title=ITEM["title"], content=ITEM["content"], source=SOURCE)
        return result

    monkeypatch.setattr(narrow_exact, "collect", insert_on_same_handle)
    with pytest.raises(SnapshotChangedError):
        writer.create(**ITEM)
    assert db.count_current(dest.curated) == 1


def test_actual_mcp_rechecks_rotated_token_before_returning_duplicate(lab, monkeypatch):
    writer, db, dest, other = lab
    db.add(other.curated, title=ITEM["title"], content=ITEM["content"], source=SOURCE)
    token = writer.control.reissue_token(writer.connection_id)
    server, close = create_mcp_server(db.path, connection_id=writer.connection_id, token=token,
                                      candidate_route="narrow_exact")
    original = narrow_exact.collect
    rotated = []

    def rotate(*args):
        result = original(*args)
        writer.control.reissue_token(writer.connection_id)
        rotated.append(True)
        return result

    monkeypatch.setattr(narrow_exact, "collect", rotate)
    try:
        with pytest.raises(ToolError) as error:
            asyncio.run(server.call_tool("bio_memory_create", {**ITEM, "space": "General"}))
        assert rotated == [True]
        assert "Other" not in str(error.value) and db.count_current(dest.curated) == 0
    finally:
        close()
