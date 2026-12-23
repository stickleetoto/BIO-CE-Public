# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Explicit historical access shows the requested text, never as unmarked current evidence."""

import sqlite3

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from bio_ce.control_store import ControlStore, ControlStoreError
from .test_live_flag_permissions import BODY, MID, TITLE, _restore, live  # noqa: F401
from .test_managed_recall import HISTORY, READ, USER, call


def _revise(live, space, first):
    return live.store.revise(space.curated, MID, expected_revision_id=first.revision_id,
                             title="Revised qxharbourname", content="Keep the qxharbourbody ledger on Mondays.",
                             source=USER)


@pytest.fixture
def editions(live):
    scope = live.general.curated
    first = live.store.add(scope, memory_id=MID, title=TITLE, content=BODY, source=USER)
    live.control.flag_wrong(MID, first.revision_id, project=scope.project, namespace=scope.namespace)
    return first, _revise(live, live.general, first)


def _marked(answer):
    assert answer["memory_id"] == MID
    assert answer["flags"] == ["wrong"]
    assert answer["current_evidence"] is False


def _edition(answer, revision):
    _marked(answer)
    assert answer["revision_id"] == revision.revision_id
    assert answer["revision_number"] == revision.revision_number
    assert (answer["title"], answer["content"]) == (revision.title, revision.content)


def _history(answer, first, latest):
    _marked(answer)
    old, head = answer["revisions"]
    _edition(old, first)
    _edition(head, latest)


def test_explicit_past_revision_keeps_its_own_text_and_the_open_mark(live, editions):
    first, latest = editions
    answer = call(live.viewer, READ, memory_id=MID, revision_id=first.revision_id)
    _edition(answer, first)
    assert latest.content not in repr(answer)


def test_history_marks_the_envelope_and_both_editions_after_a_user_edit(live, editions):
    _history(call(live.viewer, HISTORY, memory_id=MID), *editions)


@pytest.mark.parametrize("request_kind", ["past", "head", "history"])
@pytest.mark.parametrize("exception", [sqlite3.OperationalError, ControlStoreError])
def test_flag_lookup_failure_discloses_no_revision_or_storage_details(
        live, editions, monkeypatch, request_kind, exception):
    first, latest = editions
    marker = "qxprivateflaglookup"
    attempts = []

    def unavailable(control):
        attempts.append(True)
        raise exception(f"{marker}: {MID} {first.content} {latest.content}")

    monkeypatch.setattr(ControlStore, "open_flags", unavailable)
    with pytest.raises(ToolError) as refused:
        if request_kind == "history":
            call(live.viewer, HISTORY, memory_id=MID)
        else:
            revision = first if request_kind == "past" else latest
            call(live.viewer, READ, memory_id=MID, revision_id=revision.revision_id)
    assert attempts
    message = str(refused.value)
    assert message.strip()
    assert all(value not in message for value in (MID, marker, "OperationalError", "Traceback"))
    for revision in editions:
        assert all(value not in message for value in (revision.revision_id, revision.title, revision.content))


def _unavailable_history(live):
    errors = []
    for options in ({}, {"space": live.general.display_name}, {"space": live.project.display_name}):
        with pytest.raises(ToolError) as refused:
            call(live.viewer, HISTORY, memory_id=MID, **options)
        errors.append(str(refused.value))
    return errors


@pytest.mark.parametrize("undone", [False, True], ids=["moved", "undone"])
def test_history_follows_the_current_space_and_live_grant(live, undone):
    # Use the same ID, server and arguments before insertion and after the change of space.
    absent = _unavailable_history(live)
    if undone:
        first = _restore(live, live.project, live.general)
    else:
        first = live.store.add(live.general.curated, memory_id=MID, title=TITLE, content=BODY, source=USER)
        moved = call(live.mover, "bio_memory_move", space=live.general.display_name,
                     to_space=live.project.display_name, memory_ids=[MID])
        assert [row["memory_id"] for row in moved["moved"]] == [MID]
        scope = live.project.curated
        live.control.flag_wrong(MID, first.revision_id, project=scope.project, namespace=scope.namespace)
    latest = _revise(live, live.project, first)
    assert _unavailable_history(live) == absent
    live.control.set_connection_settings(live.viewer_id, all_projects=True)
    answer = call(live.viewer, HISTORY, memory_id=MID, space=live.project.display_name)
    _history(answer, first, latest)
    live.control.set_connection_settings(live.viewer_id, all_projects=False)
    assert _unavailable_history(live) == absent


def test_history_after_undo_hides_moves_through_an_unreadable_space(live):
    first = _restore(live, live.general, live.project, bulk=True)
    latest = _revise(live, live.general, first)
    answer = call(live.viewer, HISTORY, memory_id=MID, space=live.general.display_name)
    _history(answer, first, latest)
    assert "moves" not in answer
    assert live.project.display_name not in repr(answer)
    events = live.control.space_moves_of(MID)
    assert len(events) == 2
    assert all(event["move_id"] not in repr(answer) for event in events)
