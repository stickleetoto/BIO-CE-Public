# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Peer WAL maintenance and real changes at the unlocked exact-save boundary."""

import pytest

from bio_ce import auto_memory, exact_candidates, narrow_exact
from bio_ce.auto_memory import AutoMemoryWriter
from bio_ce.control_store import AccessDenied, ControlStore, MODE_AUTO_MEMORY, control_database_for
from bio_ce.core.models import SourceProvenance
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


SOURCE = SourceProvenance("fixture", "synthetic:checkpoint")
ITEM = dict(title="Release", content="The user prefers weekly release notes.",
            category="preference", confidence="high", evidence="user_stated")


@pytest.fixture(params=["exact", "narrow_exact"])
def lab(tmp_path, request):
    path = tmp_path / "memories.sqlite3"
    with SQLiteMemoryStore(path) as peer, ControlStore(control_database_for(path)) as control:
        grant, _ = control.create_grant("claude", mode=MODE_AUTO_MEMORY)
        dst = control.space("general").curated
        other = control.create_space("Other").curated
        writer = AutoMemoryWriter(path, control, scope=dst, connection_id=grant.connection_id,
                                  candidate_route=request.param)
        module = exact_candidates if request.param == "exact" else narrow_exact
        yield writer, peer, dst, other, module


def _add(peer, scope, **kwargs):
    return peer.add(scope, title=ITEM["title"], content=ITEM["content"], source=SOURCE, **kwargs)


@pytest.mark.parametrize("existing", [False, True])
def test_peer_truncate_alone_does_not_repeat_lookup(lab, monkeypatch, existing):
    writer, peer, dst, other, module = lab
    if existing:
        initial = _add(peer, other)
    else:
        peer.add(other, title="Calendar", content="Tuesday meeting.", source=SOURCE)
    collect = module.collect
    calls = []

    def checkpoint(store, *args):
        result = collect(store, *args)
        assert not store._connection.in_transaction and not writer.control._held
        calls.append(result.hit)
        assert peer.checkpoint(wait=False)
        return result

    monkeypatch.setattr(module, "collect", checkpoint)
    result = writer.create(**ITEM)
    assert result["status"] == ("already_exists" if existing else "created")
    if existing:
        assert result["memory_id"] == initial.memory_id
    assert peer.count_current(dst) == int(not existing)
    assert len(calls) == 1


@pytest.mark.parametrize("change", ["insert", "move", "expire", "revoke"])
def test_peer_truncate_does_not_mask_changed_candidates_or_access(lab, monkeypatch, change):
    writer, peer, dst, other, module = lab
    clock = ["2026-01-01T00:00:00.000000Z"]
    end = "2026-01-02T00:00:00.000000Z"
    monkeypatch.setattr(auto_memory, "utc_now", lambda: clock[0])
    if change == "expire":
        initial = _add(peer, other, valid_until=end, recorded_at=clock[0])
    elif change == "insert":
        initial = None
    else:
        initial = _add(peer, other)
    collect = module.collect
    changed = False

    def intervene(store, *args):
        nonlocal changed, initial
        result = collect(store, *args)
        if not changed:
            changed = True
            if change == "insert":
                initial = _add(peer, dst)
            elif change == "move":
                assert peer.move(other, dst, [initial.memory_id]) == 1
            elif change == "expire":
                clock[0] = end
            else:
                writer.control.revoke(writer.connection_id)
            assert peer.checkpoint(wait=False)
        return result

    monkeypatch.setattr(module, "collect", intervene)
    if change == "revoke":
        with pytest.raises(AccessDenied):
            writer.create(**ITEM)
        assert peer.count_current(dst) == 0
        return
    result = writer.create(**ITEM)
    assert peer.count_current(dst) == 1
    if change == "expire":
        assert result["status"] == "created" and result["memory_id"] != initial.memory_id
    else:
        assert result["status"] == "already_exists" and result["memory_id"] == initial.memory_id
        assert result["existing_space"] == "General"
