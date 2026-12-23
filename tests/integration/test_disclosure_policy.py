# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A user's flag belongs to the memory and identifies the revision they reviewed."""

import asyncio
from contextlib import ExitStack

import pytest

from bio_ce import host_hooks as hooks
from bio_ce.control_store import ControlStore, MODE_AUTO_MEMORY, control_database_for
from bio_ce.mcp_server import create_mcp_server
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from .test_live_flag_permissions import BODY, MID, PENDING, START, TITLE, live  # noqa: F401
from .test_managed_recall import HISTORY, READ, USER, call


@pytest.mark.parametrize("mark_first", [True, False], ids=["before-edit", "after-edit"])
def test_which_revision_the_person_marked_is_preserved_on_every_read(live, mark_first):
    scope = live.general.curated
    old = live.store.add(scope, memory_id=MID, title=TITLE, content=BODY, source=USER)

    def mark(row):
        live.control.flag_wrong(MID, row.revision_id, project=scope.project, namespace=scope.namespace)

    if mark_first:
        mark(old)
    now = live.store.revise(scope, MID, expected_revision_id=old.revision_id,
                            title="Later", content="Keep the ledger on Mondays.", source=USER)
    if not mark_first:
        mark(now)
    expected = old.revision_id if mark_first else now.revision_id
    responses = [call(live.viewer, READ, memory_id=MID, **args)
                 for args in ({}, {"revision_id": now.revision_id}, {"revision_id": old.revision_id})]
    history = call(live.viewer, HISTORY, memory_id=MID)
    assert [r["revision_id"] for r in responses] == [now.revision_id, now.revision_id, old.revision_id]
    for response in [*responses, history, *history["revisions"]]:
        assert response.get("flags") == ["wrong"] and response.get("current_evidence") is False
        assert response.get("flagged_revision_id") == expected
    assert live.control.close_flag(MID, "cleared", closed_by="user_app")
    clean = call(live.viewer, READ, memory_id=MID)
    assert clean["flags"] == [] and "flagged_revision_id" not in clean


@pytest.fixture(params=[False, True], ids=["ordinary", "managed"])
def hosts(tmp_path, request):
    db = tmp_path / "memories.sqlite3"
    with ExitStack() as stack:
        store = stack.enter_context(SQLiteMemoryStore(db))
        if request.param:
            ensure_schema(store, initialize=True)
        control = stack.enter_context(ControlStore(control_database_for(db)))
        if request.param:
            with control.held_write():
                control.install_flag_cutover()
        first, a = control.create_grant("codex", mode=MODE_AUTO_MEMORY)
        other, b = control.create_grant("claude", mode=MODE_AUTO_MEMORY)

        def start(grant=first, token=a):
            server, close = create_mcp_server(db, connection_id=grant.connection_id,
                                              replacements=request.param, token=token)
            stack.callback(close)
            return server

        def hook(session):
            req = hooks.HookRequest(hooks.SESSION_START, "claude", db, other.connection_id, b)
            return hooks.build_context(req, {"session_id": session}, replacements=request.param)

        yield store, control, start, lambda: start(other, b), hook


@pytest.mark.parametrize("surface", ["instructions", "hook", "start"])
def test_automatic_instructions_do_not_quote_another_hosts_space_description(hosts, surface):
    _, _, first, second, hook = hosts
    name, text = "Juniper", "Synthetic orchard note qxbloom"
    result = asyncio.run(first().call_tool("bio_space_create", {"name": name, "description": text}))
    assert result.structured_content["status"] == "created"
    viewer = second()
    listing = call(viewer, "bio_space_list")
    assert name in str(listing) and text in str(listing)  # Explicit, authorized data query.
    context = {"instructions": lambda: viewer.instructions, "hook": lambda: hook("one"),
               "start": lambda: str(call(viewer, START))}[surface]()
    assert name in context and text not in context


@pytest.mark.parametrize("surface", ["start", "pending", "hook"])
def test_an_unanswered_mark_is_not_asked_again_in_the_next_conversation(hosts, surface):
    store, control, first, _, hook = hosts
    scope = control.space("general").curated
    row = store.add(scope, memory_id=MID, title=TITLE, content=BODY, source=USER)
    control.flag_wrong(MID, row.revision_id, project=scope.project, namespace=scope.namespace)

    def ask(session):
        if surface == "hook":
            return hook(session)
        return str(call(first(), START if surface == "start" else PENDING))

    assert MID in ask("first")
    assert MID not in ask("second")
    assert control.open_flags()[0]["memory_id"] == MID
    assert call(first(), READ, memory_id=MID)["flags"] == ["wrong"]
    assert control.close_flag(MID, "cleared", closed_by="user_app")
    control.flag_wrong(MID, row.revision_id, project=scope.project, namespace=scope.namespace)
    assert MID in ask("third")  # A new mark on the same memory is a separate decision.


@pytest.mark.parametrize("hook_first", [True, False])
def test_mark_question_is_not_repeated_between_hook_and_mcp(hosts, hook_first):
    store, control, first, _, hook = hosts
    scope = control.space("general").curated
    row = store.add(scope, memory_id=MID, title=TITLE, content=BODY, source=USER)
    control.flag_wrong(MID, row.revision_id, project=scope.project, namespace=scope.namespace)
    ask = (lambda: hook("first"), lambda: str(call(first(), PENDING)))
    a, b = ask if hook_first else reversed(ask)
    assert MID in a()
    assert MID not in b()
    assert call(first(), READ, memory_id=MID)["flags"] == ["wrong"]
