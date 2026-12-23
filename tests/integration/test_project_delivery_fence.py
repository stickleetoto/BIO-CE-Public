# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Change authority, source or policy after both MCP response representations exist."""

import asyncio
from dataclasses import replace
import json

import pytest

from bio_ce import mcp_server, memory_policy, project_state
from bio_ce.core.models import SourceProvenance
from bio_ce.project_state import Evidence, Item
from bio_ce.storage.project_session import ProjectReader
from bio_ce.storage.state_ledger import StateLedger
from tests.integration.test_project_session import STAMP, project  # noqa: F401


MARKER = "SyntheticDeliveryPhrase"
SOURCE = SourceProvenance("user-entered", "synthetic")
POST = dict(space="Atlas", title="Manual", content="The manual uses Italian headings.",
            category="preference", confidence="high", evidence="user_stated")


def approved(p):
    row = p.store.add(p.space.curated, title="Reference", content="Synthetic basis", source=SOURCE)
    ref = Evidence(p.sid, row.memory_id, row.revision_id)
    decision = Item("why", "decision", "user_confirmed", "codex", STAMP, source=ref)
    state = replace(p.state, items=(replace(p.note, body=MARKER), decision))
    with p.store.together():
        rev = StateLedger(p.store, p.sid).append(None, state, author="codex", editor="user_app",
                                                 confirmed_by="user_app")
    return ref, rev


def change(p, cid, ref, event, monkeypatch):
    if event == "revoke":
        p.control.revoke(cid)
    elif event == "flag":
        p.control.flag_wrong(ref.memory_id, ref.revision_id, project=p.space.project,
                             namespace=p.space.curated.namespace)
    elif event == "revise":
        p.store.revise(p.space.curated, ref.memory_id, expected_revision_id=ref.revision_id,
                       title="Changed", content="Revised basis", source=SOURCE)
    elif event == "filter":
        original = memory_policy.detect_injection

        def stricter(text):
            return MARKER in (text or "") or original(text)

        monkeypatch.setattr(memory_policy, "detect_injection", stricter)
        if hasattr(project_state, "detect_injection"):
            monkeypatch.setattr(project_state, "detect_injection", stricter)


@pytest.mark.parametrize("event", ["unchanged", "revoke", "flag", "revise", "filter"])
@pytest.mark.parametrize("write", [False, True], ids=["explicit-read", "committed-create"])
def test_project_delivery_after_compact(project, monkeypatch, event, write):
    p = project
    ref, rev = approved(p)
    cid, token = (p.cid, p.token) if write else (p.other.connection_id, p.secret)
    reader = ProjectReader(p.path, cid, token)
    assert reader.read(cid, p.sid)["revision"] == rev
    server, close = mcp_server.create_mcp_server(
        p.path, connection_id=cid, token=token, handoff=reader, replacements=True)
    compact = mcp_server._compact
    captured = []

    def after_compact(result):
        ready = compact(result)
        if not captured and MARKER in ready.content[0].text:
            captured.append(json.loads(ready.content[0].text))
            change(p, cid, ref, event, monkeypatch)
        return ready

    monkeypatch.setattr(mcp_server, "_compact", after_compact)
    try:
        name = "bio_memory_create" if write else "bio_memory_project_state"
        result = asyncio.run(server.call_tool(name, dict(POST) if write else {"space": "Atlas"}))
    finally:
        close()
    before, = captured
    field = "project_state" if write else "state"
    assert before[field]["revision"] == rev
    assert before["status"] == ("created" if write else "ready")
    if write:
        assert p.store.count_current(p.space.curated) == 2
        assert p.store.read(p.space.curated, before["memory_id"]).content == POST["content"]
    expected = before
    if event != "unchanged":
        assert reader.read(cid, p.sid) is None
        expected = {k: v for k, v in before.items() if k != field} if write else {"status": "unavailable"}
        assert MARKER not in str(result) and rev not in str(result)
    assert result.structured_content == expected
    assert len(result.content) == 1 and json.loads(result.content[0].text) == expected
