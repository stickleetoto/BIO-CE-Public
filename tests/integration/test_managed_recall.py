# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""The four managed read tools over synthetic grants, real FTS and approved events."""

import asyncio
from contextlib import ExitStack
import json
from types import SimpleNamespace
from uuid import uuid4

from mcp.server.mcpserver.exceptions import ToolError
import pytest

from bio_ce import mcp_server
from bio_ce.control_store import MODE_READ_ONLY, ControlStore, control_database_for
from bio_ce.core.models import SourceProvenance
from bio_ce.project_state import Evidence
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.replacement_store import ReplacementStore
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from bio_ce.supersession import Action, Change, Rights


SEARCH = "bio_memory_search"
READ = "bio_memory_read"
LIST = "bio_memory_list"
HISTORY = "bio_memory_history"
USER = SourceProvenance("user-entered", "synthetic")
OLD_TEXT = "Previous decision sentinel"
NEW_TEXT = "Current decision " * 20


def call(server, name, **args):
    result = asyncio.run(server.call_tool(name, args))
    assert json.loads(result.content[0].text) == result.structured_content
    return result.structured_content


@pytest.fixture
def desk(tmp_path):
    path = tmp_path / "memories.sqlite3"
    with ExitStack() as stack:
        store = stack.enter_context(SQLiteMemoryStore(path))
        ensure_schema(store, initialize=True)
        control = stack.enter_context(ControlStore(control_database_for(path)))
        with control.held_write():
            control.install_flag_cutover()
        project = control.create_space("Woodland")
        empty = control.create_space("Harbour")
        grant, token = control.create_grant("codex", mode=MODE_READ_ONLY)
        scope = project.curated

        def add(title, content, day):
            row = store.add(scope, title=title, content=content, source=USER,
                            recorded_at=f"2025-05-{day:02d}T12:00:00Z")
            return Evidence(project.space_id, row.memory_id, row.revision_id)

        a = add("Quartz earlier", OLD_TEXT, 27)
        b = add("Quartz older", "Another predecessor", 26)
        c = add("Active destination", NEW_TEXT, 12)
        d = add("Independent record", "Unrelated", 10)
        refs = frozenset((a, b, c, d))
        links = ReplacementStore(store, lambda: Rights(0, refs, refs),
                                 scope_of=lambda key: control.space(key).curated)
        links.apply(Change(uuid4().hex, links.generation, Action.LINK, (a, b), c),
                    actor="user_app", confirmed_by="user_app", confirm=lambda _: True)

        def open_server(**options):
            server, close = mcp_server.create_mcp_server(
                path, connection_id=grant.connection_id, token=token, **options)
            stack.callback(close)
            return server

        yield SimpleNamespace(open=open_server, control=control, store=store, cid=grant.connection_id,
                              project=project, empty=empty, scope=scope, a=a, b=b, c=c, d=d)


def test_default_server_keeps_the_original_contract_and_stored_rows(desk):
    legacy = desk.open()
    rows = call(legacy, SEARCH, query="quartz")["results"]
    assert {row["memory_id"] for row in rows} == {desk.a.memory_id, desk.b.memory_id}
    assert call(legacy, READ, memory_id=desk.a.memory_id, space="Woodland")["content"] == OLD_TEXT
    assert call(legacy, LIST, space="Woodland")["total"] == 4
    assert "current_evidence" not in call(legacy, HISTORY, memory_id=desk.a.memory_id, space="Woodland")


@pytest.mark.parametrize("scope", [{}, {"space": "Woodland"}, {"space": "  "}])
def test_only_entry_terms_promote_the_whole_terminal_view_before_cut(desk, scope):
    server = desk.open(replacements=True)
    answer = call(server, SEARCH, query="quartz", limit=1, **scope)
    hit, = answer["results"]
    assert hit["memory_id"] == desk.c.memory_id and hit["rank"] == 1
    assert hit["title"] == "Active destination" and hit["preview"] == NEW_TEXT[:240]
    assert hit["truncated"] is True
    assert not {"score", "revision_id", "source", "recorded_at", "valid_from", "valid_until"} & hit.keys()
    direct = call(server, SEARCH, query="destination", **scope)
    assert direct["results"] == answer["results"]
    assert all(value not in str(answer) for value in (desk.a.memory_id, desk.b.memory_id, OLD_TEXT))
    assert len(call(server, SEARCH, query="quartz independent", limit=2, **scope)["results"]) == 2


def test_named_miss_counts_unique_permitted_terminals_without_names_or_traces(desk):
    server = desk.open(replacements=True)
    answer = call(server, SEARCH, space="Harbour", query="quartz")
    assert answer["results"] == [] and answer["matches_in_other_spaces"] == 1
    assert all(value not in str(answer) for value in ("Woodland", desk.a.memory_id, desk.c.memory_id))
    desk.control.flag_wrong(desk.c.memory_id, desk.c.revision_id,
                            project=desk.scope.project, namespace=desk.scope.namespace)
    assert call(server, SEARCH, query="quartz", space="Harbour")["matches_in_other_spaces"] == 0
    assert call(server, SEARCH, query="quartz")["results"] == []
    assert call(server, LIST, space="Woodland")["total"] == 1


@pytest.mark.parametrize("explicit", [True, False])
def test_direct_reads_cannot_follow_old_ids_or_bypass_suppression_by_revision(desk, explicit):
    server = desk.open(replacements=True)
    options = {"space": "Woodland"} if explicit else {}
    for extra in ({}, {"revision_id": desk.a.revision_id}):
        with pytest.raises(ToolError) as refused:
            call(server, READ, memory_id=desk.a.memory_id, **options, **extra)
        assert desk.c.memory_id not in str(refused.value) and OLD_TEXT not in str(refused.value)
    answer = call(server, READ, memory_id=desk.c.memory_id, **options)
    assert answer["memory_id"] == desk.c.memory_id and answer["content"] == NEW_TEXT


def test_explicit_history_is_historical_and_does_not_disclose_successor(desk):
    server = desk.open(replacements=True)
    answer = call(server, HISTORY, space="Woodland", memory_id=desk.a.memory_id)
    assert answer["current_evidence"] is False
    assert answer["memory_id"] == desk.a.memory_id
    assert [row["content"] for row in answer["revisions"]] == [OLD_TEXT]
    assert desk.c.memory_id not in str(answer) and "Active destination" not in str(answer)
    current = call(server, HISTORY, space="Woodland", memory_id=desk.c.memory_id)
    assert "current_evidence" not in current
    desk.store.retract(desk.scope, desk.a.memory_id, expected_revision_id=desk.a.revision_id, source=USER)
    with pytest.raises(ToolError):
        call(server, HISTORY, space="Woodland", memory_id=desk.a.memory_id)


def test_list_filters_before_dates_total_and_cursor_not_after_paging(desk):
    server = desk.open(replacements=True)
    first = call(server, LIST, space="Woodland", limit=1)
    second = call(server, LIST, limit=1, cursor=first["next_cursor"], space="Woodland")
    assert first["total"] == second["total"] == 2
    assert [page["items"][0]["memory_id"] for page in (first, second)] == [desk.c.memory_id, desk.d.memory_id]
    assert "next_cursor" not in second
    recent = call(server, LIST, space="Woodland", since="2025-05-20")
    assert recent["items"] == [] and recent["total"] == 0
    assert "next_cursor" not in recent


def test_project_access_is_not_cached_after_revoke_and_regrant(desk):
    server = desk.open(replacements=True)
    desk.control.set_connection_settings(desk.cid, all_projects=False)
    assert call(server, SEARCH, query="quartz")["results"] == []
    assert call(server, LIST)["total"] == 0
    for tool in (READ, HISTORY):
        with pytest.raises(ToolError):
            call(server, tool, space="Woodland", memory_id=desk.c.memory_id)
    desk.control.set_connection_settings(desk.cid, all_projects=True)
    assert call(server, SEARCH, query="quartz")["results"][0]["memory_id"] == desk.c.memory_id
    assert call(server, LIST)["total"] == 2


@pytest.mark.parametrize("tool,formatter", [
    (SEARCH, "_search_hit_dict"), (READ, "_revision_dict"), (HISTORY, "_revision_dict"), (LIST, "trusted_category"),
])
@pytest.mark.parametrize("mutation", ["regrant", "edit"])
def test_authority_or_revision_changes_while_formatting_are_errors_not_empty_answers(
        desk, monkeypatch, tool, formatter, mutation):
    server = desk.open(replacements=True)
    initial = getattr(mcp_server, formatter)
    calls = []

    def change_during_output(*args, **kwargs):
        result = initial(*args, **kwargs)
        if not calls:
            calls.append(True)
            if mutation == "regrant":
                desk.control.set_connection_settings(desk.cid, all_projects=False)
                desk.control.set_connection_settings(desk.cid, all_projects=True)
            else:
                desk.store.revise(desk.scope, desk.c.memory_id, expected_revision_id=desk.c.revision_id,
                                  title="Changed", content="A later revision", source=USER)
        return result

    monkeypatch.setattr(mcp_server, formatter, change_during_output)
    args = {"query": "quartz"} if tool == SEARCH else {} if tool == LIST else {"memory_id": desk.c.memory_id}
    with pytest.raises(ToolError) as refused:
        call(server, tool, space="Woodland", **args)
    assert calls
    assert desk.c.memory_id not in str(refused.value) and "Active destination" not in str(refused.value)
