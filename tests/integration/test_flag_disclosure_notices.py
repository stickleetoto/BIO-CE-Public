# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""MCP disclosure and write boundaries after undo. Only the synthetic app clears a mark."""

import sqlite3

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from bio_ce.control_store import ControlStore
from .test_live_flag_permissions import BODY, MID, RESOLVE, TITLE, _restore, live  # noqa: F401
from .test_managed_recall import LIST, SEARCH, call


def _clear(live):
    assert live.control.close_flag(MID, "cleared", closed_by="user_app")
    assert live.control.open_flags() == ()


def _ordinary(server):
    return call(server, SEARCH, query="qxglacierbody"), call(server, LIST, space="General")


def _empty(server):
    search, page = _ordinary(server)
    assert search["results"] == [] and not search.get("matches_in_other_spaces")
    assert page["total"] == 0 and page["items"] == []
    assert all(value not in repr((search, page)) for value in (MID, TITLE, BODY))


def _create(server, exact):
    return call(server, "bio_memory_create", title=TITLE, content=BODY if exact else BODY + " Weekly.",
                category="preference", confidence="high", evidence="user_stated", space="General")


@pytest.mark.parametrize("exact", [True, False], ids=["same", "similar"])
@pytest.mark.parametrize("clear", [False, True], ids=["marked", "unmarked"])
def test_only_the_former_space_is_readable_after_undo(live, exact, clear):
    absent = _ordinary(live.viewer)
    row = _restore(live, live.project, live.general)
    if clear:
        _clear(live)
    assert _ordinary(live.viewer) == absent
    # A hidden exact hit must not even change the save to a duplicate refusal.
    result = _create(live.viewer, exact)
    assert result["status"] == "created" and "similar" not in result and "existing_space" not in result
    assert all(value not in repr(result) for value in (MID, row.revision_id, TITLE, BODY, live.project.display_name))
    assert live.store.read(live.general.curated, result["memory_id"]).revision_id == result["revision_id"]


@pytest.mark.parametrize("exact", [True, False], ids=["same", "similar"])
def test_app_clear_restores_search_list_and_the_real_matching_notice(live, exact):
    row = _restore(live, live.general, live.project, bulk=True)
    _empty(live.viewer)
    _clear(live)
    search, page = _ordinary(live.viewer)
    assert [item["memory_id"] for item in search["results"]] == [MID]
    assert page["total"] == 1 and page["items"][0]["memory_id"] == MID
    answer = _create(live.viewer, exact)
    if exact:
        assert answer["status"] == "already_exists"
        assert (answer["memory_id"], answer["revision_id"]) == (MID, row.revision_id)
    else:
        assert answer["status"] == "created"
        hit, = answer["similar"]
        assert (hit["memory_id"], hit["title"], hit["content"]) == (MID, TITLE, BODY)


@pytest.mark.parametrize("live", [True], indirect=True, ids=["managed"])
@pytest.mark.parametrize("exact", [True, False], ids=["same", "similar"])
def test_managed_notices_do_not_recommend_the_restored_marked_record(live, exact):
    row = _restore(live, live.general, live.project)
    result = _create(live.viewer, exact)
    assert result["status"] == ("already_exists" if exact else "created")
    assert "existing_space" not in result and "similar" not in result
    assert all(value not in repr(result) for value in (MID, row.revision_id, TITLE, BODY, live.project.display_name))


def _unchanged(live, flags, revisions):
    assert live.control.open_flags() == flags
    # A successful current read rules out a retraction; history also catches a rewrite followed by restoration.
    current = live.store.read(live.general.curated, MID)
    assert (current.title, current.content) == (TITLE, BODY)
    assert live.store.revisions_of([MID]) == revisions
    _empty(live.viewer)


@pytest.mark.parametrize("outcome", ["kept", "fixed", "retract"])
def test_proposals_on_a_restored_mark_do_not_change_history_or_resume_recall(live, outcome):
    row = _restore(live, live.general, live.project, bulk=True)
    flags, revisions = live.control.open_flags(), live.store.revisions_of([MID])
    args = {"memory_id": MID, "outcome": outcome}
    if outcome != "kept":
        args.update(expected_revision_id=row.revision_id)
    if outcome == "fixed":
        args.update(title="Ledger correction", content="Keep the ledger on Mondays instead.",
                    confidence="high", evidence="user_confirmed")
    answer = call(live.viewer, RESOLVE, **args)
    _unchanged(live, flags, revisions)
    assert answer["status"] == "user_action_required" and answer["memory_id"] == MID
    assert "BIO CE" in answer["next_step"] and "Memories" in answer["next_step"]


@pytest.mark.parametrize("tool", ["bio_memory_update", "bio_memory_retract"])
def test_direct_change_fails_closed_when_the_mark_query_fails(live, tool, monkeypatch):
    row = _restore(live, live.general, live.project)
    flags, revisions = live.control.open_flags(), live.store.revisions_of([MID])
    args = {"memory_id": MID, "expected_revision_id": row.revision_id}
    if tool == "bio_memory_update":
        args.update(title="Ledger correction", content="Keep the ledger on Mondays instead.",
                    change_type="correction", confidence="high", evidence="user_confirmed")
    denied = call(live.viewer, tool, **args)
    assert (denied["status"], denied["code"]) == ("refused", "marked_wrong")
    _unchanged(live, flags, revisions)
    attempts = []

    def unavailable(control):
        attempts.append(True)
        raise sqlite3.OperationalError("synthetic flag lookup failure")

    with monkeypatch.context() as patch:
        patch.setattr(ControlStore, "open_flags", unavailable)
        with pytest.raises(ToolError):
            call(live.viewer, tool, **args)
    assert attempts
    _unchanged(live, flags, revisions)
