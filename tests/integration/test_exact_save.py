# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Synthetic stores only. Default and experimental saves share the existing policy and limits."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from bio_ce.auto_memory import AutoMemoryWriter
from bio_ce.control_store import AccessDenied, ControlStore, MODE_AUTO_MEMORY, control_database_for
from bio_ce.core.models import SourceProvenance
from bio_ce.memory_policy import similarity
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

SRC = SourceProvenance("fixture", "synthetic:crowding")
TITLE = "Weekly"
BODY = "The user prefers weekly summaries aaaaaaaaa"
SAVE = dict(title=TITLE, content=BODY, category="preference", confidence="high", evidence="user_stated")
OLD = "2020-01-01T00:00:00Z"


@pytest.fixture
def lab(tmp_path):
    path = tmp_path / "memories.sqlite3"
    with SQLiteMemoryStore(path) as store, ControlStore(control_database_for(path)) as ctl:
        grant, _ = ctl.create_grant("claude", mode=MODE_AUTO_MEMORY)
        general = ctl.space("general")
        other = ctl.create_space("Planning")
        yield path, ctl, grant.connection_id, store, general.curated, other.curated


def writer(lab, **kw):
    path, ctl, cid, _, dst, _ = lab
    return AutoMemoryWriter(path, ctl, connection_id=cid, scope=dst, candidate_route="exact", **kw)


def seed(db, s, number, t=TITLE, b=BODY, **kw):
    return db.add(s, title=t, content=b, memory_id=f"mem_{number:020x}", recorded_at=OLD, source=SRC, **kw)


def test_exact_save_looks_beyond_tied_hits_before_choosing_another_space(lab):
    _, _, _, db, dst, side = lab
    for i in range(24):
        seed(db, dst, i, TITLE.swapcase(), BODY.upper())
    seed(db, side, 30)
    target = seed(db, dst, 31)
    result = writer(lab).create(**SAVE)
    assert result["status"] == "already_exists"
    assert result["memory_id"] == target.memory_id and result["existing_space"] == "General"
    assert db.count_current(dst) == 25


@pytest.mark.parametrize("hidden", [False, True])
def test_denied_rows_have_no_vote_or_notice(lab, hidden):
    _, ctl, cid, db, dst, side = lab
    ctl.set_connection_settings(cid, all_projects=False)
    if hidden:
        seed(db, side, 1)
    near = BODY[:-9] + "bbbbbbbbb"
    assert similarity(TITLE + " " + BODY, TITLE + " " + near) == .82
    visible = seed(db, dst, 2, b=near)
    result = writer(lab).create(**SAVE)
    assert result["status"] == "created"
    assert [row["memory_id"] for row in result["similar"]] == [visible.memory_id]
    assert "Planning" not in repr(result)


def test_expired_and_future_rows_cannot_refuse_or_notify(lab):
    _, _, _, db, dst, _ = lab
    seed(db, dst, 1, valid_until="2021-01-01T00:00:00Z")
    seed(db, dst, 2, valid_from="2100-01-01T00:00:00Z")
    result = writer(lab).create(**SAVE)
    assert result["status"] == "created" and "similar" not in result


def test_original_refusal_order_and_duplicate_before_limit(lab):
    _, _, _, db, dst, side = lab
    seed(db, side, 1)
    instance = writer(lab, max_writes_per_hour=0)
    assert instance.create(**{**SAVE, "evidence": "unknown"})["status"] == "refused"
    assert instance.create(**SAVE)["status"] == "already_exists"
    assert instance.create(**{**SAVE, "title": "A different title"})["code"] == "rate_limited"
    assert db.count_current(dst) == 0


@pytest.mark.parametrize("mutation", ["move", "revise", "retract", "remove_access", "grant_revoked", "insert"])
def test_invalidate_after_read_before_write(lab, monkeypatch, mutation):
    from bio_ce import exact_candidates as exact

    path, ctl, cid, db, dst, side = lab
    original = None if mutation == "insert" else seed(db, side, 1)
    real = exact.collect
    calls = []

    def change(store, *args):
        assert not getattr(store, "_together", 0)
        result = real(store, *args)
        if not calls:
            if mutation == "move":
                db.move(side, dst, [original.memory_id])
            elif mutation == "revise":
                db.revise(side, original.memory_id, title="Revised", content="A different existing text.",
                          expected_revision_id=original.revision_id, source=SRC)
            elif mutation == "retract":
                db.retract(side, original.memory_id, expected_revision_id=original.revision_id, source=SRC)
            elif mutation == "remove_access":
                ctl.set_connection_settings(cid, all_projects=False)
            elif mutation == "grant_revoked":
                ctl.revoke(cid)
            else:
                seed(db, side, 2)
        calls.append(True)
        return result

    monkeypatch.setattr(exact, "collect", change)
    if mutation in ("grant_revoked", "remove_access"):
        with pytest.raises(AccessDenied):
            writer(lab).create(**SAVE)
        assert db.count_current(dst) == 0
        return
    result = writer(lab).create(**SAVE)
    assert len(calls) >= 2
    if mutation in ("move", "insert"):
        assert result["status"] == "already_exists"
        assert result["existing_space"] == ("General" if mutation == "move" else "Planning")
    else:
        assert result["status"] == "created"
    with ControlStore(control_database_for(path)) as reopened:
        fresh = AutoMemoryWriter(path, reopened, connection_id=cid, scope=dst, candidate_route="exact")
        assert fresh.create(**SAVE)["status"] == "already_exists"


def test_two_empty_snapshots_do_not_create_twice(lab, monkeypatch):
    from bio_ce import exact_candidates as exact

    path, _, cid, db, dst, side = lab
    barrier = Barrier(2, timeout=12)
    real = exact.collect
    seen = set()

    def align(store, *args):
        result = real(store, *args)
        if store not in seen:
            seen.add(store)
            assert result.hit is None
            barrier.wait()
        return result

    monkeypatch.setattr(exact, "collect", align)

    def save(scope):
        with ControlStore(control_database_for(path)) as ctl:
            return AutoMemoryWriter(path, ctl, connection_id=cid, scope=scope, candidate_route="exact").create(**SAVE)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(save, (dst, side)))
    assert sorted(item["status"] for item in results) == ["already_exists", "created"]
    assert db.count_current(dst) + db.count_current(side) == 1


def test_title_newline_must_not_move_words_across_the_boundary(lab):
    _, _, _, db, dst, side = lab
    seed(db, side, 1, t="Weekly\nDraft")
    proposed = {**SAVE, "content": "Draft\n" + BODY}
    result = writer(lab).create(**proposed)
    assert result["status"] == "created" and db.count_current(dst) == 1
    assert result["similar"][0]["space"] == "Planning"
    assert writer(lab).create(**proposed)["existing_space"] == "General"


def test_exact_hit_outside_fts_records_the_duplicate_reason(lab):
    import json

    _, ctl, _, db, dst, _ = lab
    for i in range(6):
        seed(db, dst, i, TITLE.swapcase(), BODY.upper())
    seed(db, dst, 99)
    result = writer(lab).create(**SAVE)
    assert result["status"] == "already_exists"
    log = ctl._connection.execute(
        "SELECT detail_json FROM audit_log WHERE outcome = 'duplicate' ORDER BY entry_id DESC LIMIT 1"
    ).fetchone()
    assert json.loads(log[0])["decision"] == result["reasons"][0]
