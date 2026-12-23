# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A retired record cannot return in initial context, space counts or pending questions."""

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from bio_ce import mcp_server
from bio_ce.control_store import MODE_AUTO_MEMORY
from .test_managed_recall import call, desk, NEW_TEXT, OLD_TEXT


def _flag(desk, ref):
    desk.control.flag_wrong(ref.memory_id, ref.revision_id, project=desk.scope.project,
                            namespace=desk.scope.namespace)


def _count(spaces):
    return next(row["count"] for row in spaces if row["name"] == "Woodland")


def test_starter_and_space_descriptions_share_the_filtered_snapshot(desk):
    desk.control.set_space_recall(desk.project.space_id, "always")
    server = desk.open(replacements=True)
    intro = call(server, "bio_memory_start")
    assert _count(call(server, "bio_space_list")["spaces"]) == 2
    assert _count(intro["spaces"]) == intro["always_total"] == 2
    assert {row["memory_id"] for row in intro["always"]} == {desk.c.memory_id, desk.d.memory_id}
    assert OLD_TEXT not in str(intro) and desk.a.memory_id not in str(intro)


@pytest.mark.parametrize("name,field", [("bio_memory_pending", "items"), ("bio_memory_start", "question")])
@pytest.mark.parametrize("retired", [True, False])
def test_questions_address_only_current_records_and_keep_the_asked_marker(desk, name, field, retired):
    ref = desk.a if retired else desk.c
    _flag(desk, ref)
    server = desk.open(replacements=True)
    answer = call(server, name)
    assert bool(answer.get(field)) is not retired
    assert (ref.memory_id in str(answer.get(field))) is not retired
    assert bool(desk.control.open_flags()[0]["asked_at"]) is not retired


def test_resolving_a_retired_record_does_not_acknowledge_or_mutate_it(desk):
    desk.control.set_mode(desk.cid, MODE_AUTO_MEMORY)
    _flag(desk, desk.a)
    server = desk.open(replacements=True)
    answer = call(server, "bio_memory_resolve_flag", memory_id=desk.a.memory_id, outcome="kept")
    assert answer == {"status": "no_flag", "memory_id": desk.a.memory_id}
    assert desk.control.open_flags()[0]["memory_id"] == desk.a.memory_id


@pytest.mark.parametrize("name", ["bio_memory_start", "bio_space_list", "bio_memory_pending"])
def test_revoke_after_render_cannot_escape_as_a_successful_empty_response(desk, name, monkeypatch):
    server = desk.open(replacements=True)
    compact = mcp_server._compact

    def changed(result):
        value = compact(result)
        desk.control.set_connection_settings(desk.cid, all_projects=False)
        desk.control.set_connection_settings(desk.cid, all_projects=True)
        return value

    monkeypatch.setattr(mcp_server, "_compact", changed)
    with pytest.raises(ToolError, match="changed"):
        call(server, name)


@pytest.mark.parametrize("match", ["exact", "similar", "current"])
def test_write_notices_never_recommend_a_retired_source_as_current(desk, match):
    desk.control.set_mode(desk.cid, MODE_AUTO_MEMORY)
    server = desk.open(replacements=True)
    title = "Quartz earlier" if match != "current" else "Active destination"
    content = OLD_TEXT if match != "current" else NEW_TEXT
    if match == "similar":
        content += " July"
    result = call(server, "bio_memory_create", space="Woodland", title=title, content=content,
                  category="preference", confidence="high", evidence="user_stated")
    if match == "current":
        assert result["status"] == "already_exists" and result["memory_id"] == desk.c.memory_id
    else:
        assert result["status"] == ("already_exists" if match == "exact" else "created")
        assert desk.a.memory_id not in str(result) and desk.b.memory_id not in str(result)
        assert OLD_TEXT not in str(result) and "existing_space" not in result
        if match == "exact":
            assert "earlier" in result["next_step"].lower()
    assert desk.store.count_current(desk.scope) == 4 + (match == "similar")


def test_short_text_stays_refused_before_duplicate_detection(desk):
    desk.control.set_mode(desk.cid, MODE_AUTO_MEMORY)
    answer = call(desk.open(replacements=True), "bio_memory_create", space="Woodland",
                  title="Independent record", content="Unrelated", category="preference",
                  confidence="high", evidence="user_stated")
    assert answer["status"] == "refused" and "memory_id" not in answer
    assert desk.store.count_current(desk.scope) == 4
