# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Real MCP move requests over synthetic data. Interleave peer writes before the control lock."""

from contextlib import contextmanager

import pytest

from bio_ce import space_moves
from bio_ce.control_store import ControlStore
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from .test_marked_move_boundary import before_control_lock, location, pair  # noqa: F401


def _twin(pair, row, space):
    return pair.reader.add(space.curated, title=row.title, content=row.content, source=row.source)


def test_target_search_finishes_before_either_writer_lock(pair, monkeypatch):
    original, search = ControlStore.held_write, SQLiteMemoryStore.search
    order = []

    @contextmanager
    def locked(control):
        order.append("enter")
        with original(control):
            yield

    def observe(store, scope, *args, **kwargs):
        if scope == pair.target.curated:
            order.append("search")
            assert "enter" not in order and not store._connection.in_transaction
        return search(store, scope, *args, **kwargs)

    row = pair.rows[0]
    twin = _twin(pair, row, pair.target)
    monkeypatch.setattr(ControlStore, "held_write", locked)
    monkeypatch.setattr(SQLiteMemoryStore, "search", observe)
    answer = pair.move(row)
    assert "search" in order and order[-1] == "enter"
    assert answer["already_in_target"] == [{"memory_id": row.memory_id, "existing_id": twin.memory_id}]
    assert location(pair, row) == (["source"], 0)


def test_new_source_revision_is_not_silently_moved_with_the_rest_of_the_batch(pair, monkeypatch):
    first, second = pair.rows
    edited = []

    def edit():
        edited.append(pair.reader.revise(pair.source.curated, second.memory_id,
                                         expected_revision_id=second.revision_id, title="Changed plan",
                                         content="The user changed this plan before the move.", source=second.source))

    fired = before_control_lock(monkeypatch, pair, edit)
    answer = pair.move(first, second)
    assert fired == [True]
    assert location(pair, first) == (["source"], 0)
    assert location(pair, edited[0]) == (["source"], 0)
    assert answer is None or not answer.get("moved")


def test_target_twin_committed_after_search_prevents_a_second_copy(pair, monkeypatch):
    row = pair.rows[0]
    twins = []
    fired = before_control_lock(monkeypatch, pair, lambda: twins.append(_twin(pair, row, pair.target)))
    answer = pair.move(row)
    assert fired == [True]
    assert location(pair, row) == (["source"], 0)
    assert location(pair, twins[0]) == (["target"], 0)
    if answer is not None:
        assert answer["already_in_target"] == [{"memory_id": row.memory_id, "existing_id": twins[0].memory_id}]


def test_revised_twin_is_not_reported_as_a_live_duplicate(pair, monkeypatch):
    row = pair.rows[0]
    twin = _twin(pair, row, pair.target)

    def edit():
        pair.reader.revise(pair.target.curated, twin.memory_id, expected_revision_id=twin.revision_id,
                           title="Unrelated", content="A new and unrelated text.", source=twin.source)

    fired = before_control_lock(monkeypatch, pair, edit)
    answer = pair.move(row)
    assert fired == [True]
    if answer is None:
        assert location(pair, row) == (["source"], 0)
    else:
        assert twin.memory_id not in repr(answer) and answer["already_in_target"] == []
        assert location(pair, row) == (["target"], 1)


def test_mark_added_to_target_after_search_hides_the_candidate(pair, monkeypatch):
    row = pair.rows[0]
    twin = _twin(pair, row, pair.target)
    scope = pair.target.curated

    def mark():
        pair.peer.flag_wrong(twin.memory_id, twin.revision_id, project=scope.project, namespace=scope.namespace)

    fired = before_control_lock(monkeypatch, pair, mark)
    answer = pair.move(row)
    assert fired == [True]
    assert answer["already_in_target"] == [] and twin.memory_id not in repr(answer)
    assert location(pair, row) == (["target"], 1)


def test_batch_detects_an_earlier_move_even_when_the_target_started_empty(pair):
    row = pair.rows[0]
    twin = _twin(pair, row, pair.source)
    answer = pair.move(row, twin)
    assert answer["already_in_target"] == [{"memory_id": twin.memory_id, "existing_id": row.memory_id}]
    assert location(pair, row) == (["target"], 1)
    assert location(pair, twin) == (["source"], 0)


@pytest.mark.parametrize("bound", ["valid_from", "valid_until"])
def test_batch_rechecks_time_bounds_of_twins_arriving_from_source(pair, monkeypatch, bound):
    row = pair.rows[0]
    boundary = "2031-03-04T12:00:00.000000Z"
    first = pair.reader.add(pair.source.curated, title=row.title, content=row.content, source=row.source,
                            **{bound: boundary})
    clock = ["2031-03-04T11:59:59.000000Z"]
    monkeypatch.setattr(space_moves, "utc_now", lambda: clock[-1])
    fired = before_control_lock(monkeypatch, pair, lambda: clock.append(boundary))
    # The target starts empty. After the first move its eligibility as a twin
    # would change the second move, even though no other writer committed.
    answer = pair.move(first, row)
    assert fired == [True]
    assert answer is None or not answer.get("moved")
    assert location(pair, first) == (["source"], 0)
    assert location(pair, row) == (["source"], 0)

    # A fresh request at the new time distinguishes inclusive start and exclusive end.
    result = pair.move(first, row)
    assert location(pair, first) == (["target"], 1)
    if bound == "valid_from":
        assert result["already_in_target"] == [{"memory_id": row.memory_id, "existing_id": first.memory_id}]
        assert location(pair, row) == (["source"], 0)
    else:
        assert result["already_in_target"] == []
        assert location(pair, row) == (["target"], 1)
