# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Interleave a second real MCP connection after formatting but before the outer read fence."""

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from bio_ce import mcp_server
from bio_ce.storage.project_session import ProjectReader
from tests.integration.test_live_flag_permissions import BODY, MID, PENDING, START, TITLE, live  # noqa: F401
from tests.integration.test_managed_recall import HISTORY, LIST, READ, SEARCH, USER, call
from tests.integration.test_project_delivery_fence import MARKER, approved
from tests.integration.test_project_session import project  # noqa: F401


CREATE = "bio_memory_create"
POST = dict(title="Orange notebooks", content="I use orange notebooks for my pottery classes.",
            category="preference", confidence="high", evidence="user_stated")


def _add(p):
    return p.store.add(p.general.curated, memory_id=MID, title=TITLE, content=BODY, source=USER)


def _interleave(monkeypatch, server, interrupt):
    dispatch = server._dispatch_tool
    answers = []

    async def after_render(*args, **kwargs):
        result = await dispatch(*args, **kwargs)
        answers.append(result.structured_content)
        if len(answers) == 1:
            await interrupt()
        return result

    monkeypatch.setattr(server, "_dispatch_tool", after_render)
    return answers


async def _peer(p, event, observed):
    # Omitting space intentionally produces only a rejected-create audit row.
    args = dict(POST)
    if event == "write":
        args["space"] = p.project.display_name
    result = await p.mover.call_tool(CREATE, args)
    observed.append(result.structured_content)


@pytest.mark.parametrize("name,options,event", [
    (READ, {"memory_id": MID}, "audit"),
    (HISTORY, {"memory_id": MID}, "write"),
    (SEARCH, {"query": "qxglacierbody"}, "write"),
    (LIST, {}, "audit"),
])
def test_unrelated_peer_commit_keeps_the_exact_pure_reply(live, monkeypatch, name, options, event):
    p = live
    _add(p)
    expected = call(p.viewer, name, space="General", **options)
    assert MID in str(expected)
    prior = p.store.data_version()
    observed = []
    answers = _interleave(monkeypatch, p.viewer, lambda: _peer(p, event, observed))
    actual = call(p.viewer, name, space="General", **options)
    peer, = observed
    if event == "audit":
        assert peer["code"] == "space_required" and p.store.data_version() == prior
        assert any(row.connection_id == p.mover_id and row.action == "create" and row.outcome == "rejected"
                   for row in p.control.recent_activity())
    else:
        assert peer["status"] == "created" and p.store.data_version() != prior
        assert p.store.count_current(p.project.curated) == 1 and peer["memory_id"] not in str(actual)
    assert 1 <= len(answers) <= 2 and actual == expected == answers[0]


@pytest.mark.parametrize("event", ["revoked", "revised", "marked"])
def test_peer_audit_cannot_explain_away_a_simultaneous_real_change(live, monkeypatch, event):
    p = live
    row = _add(p)
    observed = []

    async def change():
        await _peer(p, "audit", observed)
        if event == "revoked":
            p.control.revoke(p.viewer_id)
        elif event == "revised":
            p.store.revise(row.scope, MID, expected_revision_id=row.revision_id,
                           title="Updated", content="A different private decision.", source=USER)
        else:
            p.control.flag_wrong(MID, row.revision_id, project=row.scope.project, namespace=row.scope.namespace)

    answers = _interleave(monkeypatch, p.viewer, change)
    with pytest.raises(ToolError) as rejected:
        call(p.viewer, READ, memory_id=MID, space="General")
    assert observed[0]["code"] == "space_required" and answers[0]["content"] == BODY
    assert all(value not in str(rejected.value) for value in
               (MID, row.revision_id, TITLE, BODY, "A different private decision."))


@pytest.mark.parametrize("name", [PENDING, START])
def test_audit_during_a_question_cannot_replay_or_acknowledge_it(live, monkeypatch, name):
    p = live
    row = _add(p)
    p.control.flag_wrong(MID, row.revision_id, project=row.scope.project, namespace=row.scope.namespace)
    observed = []
    answers = _interleave(monkeypatch, p.viewer, lambda: _peer(p, "audit", observed))
    with pytest.raises(ToolError) as rejected:
        call(p.viewer, name)
    assert observed[0]["code"] == "space_required" and len(answers) == 1 and MID in str(answers[0])
    assert all(value not in str(rejected.value) for value in (MID, TITLE, BODY, row.revision_id))
    assert p.control.open_flags()[0]["asked_at"] is None


def test_a_committed_create_is_never_redispatched_after_a_peer_audit(live, monkeypatch):
    p = live
    observed = []
    answers = _interleave(monkeypatch, p.viewer, lambda: _peer(p, "audit", observed))
    result = call(p.viewer, CREATE, space="General", **POST)
    assert observed[0]["code"] == "space_required" and answers == [result]
    assert result["status"] == "created" and p.store.count_current(p.general.curated) == 1


def test_pure_reply_with_newly_invalid_project_evidence_cannot_survive_revalidation(project, monkeypatch):
    p = project
    ref, revision = approved(p)
    row = p.store.add(p.space.curated, title=TITLE, content=BODY, source=USER)
    reader = ProjectReader(p.path, p.cid, p.token)
    server, close = mcp_server.create_mcp_server(
        p.path, connection_id=p.cid, token=p.token, handoff=reader, replacements=True)

    async def mark_only_the_attachment_source():
        p.control.flag_wrong(ref.memory_id, ref.revision_id, project=p.space.project,
                             namespace=p.space.curated.namespace)

    try:
        answers = _interleave(monkeypatch, server, mark_only_the_attachment_source)
        with pytest.raises(ToolError) as rejected:
            call(server, READ, memory_id=row.memory_id, space="Atlas")
        assert answers[0]["project_state"]["revision"] == revision and MARKER in str(answers[0])
        assert all(v not in str(rejected.value) for v in (MARKER, revision, ref.memory_id, row.memory_id, BODY))
    finally:
        close()
