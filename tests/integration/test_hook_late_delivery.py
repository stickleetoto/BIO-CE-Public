# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A canceled hook must leave the question available for an authorized invocation."""

from io import StringIO
import json

import pytest

from bio_ce import flags, host_hooks as hooks, recalls
from bio_ce.control_store import MODE_PAUSED, MODE_READ_ONLY
from tests.integration.test_hook_peer_writes import PUBLIC, SESSION, pair  # noqa: F401


@pytest.mark.parametrize("event", [hooks.SESSION_START, hooks.USER_PROMPT])
@pytest.mark.parametrize("change", ["audit", "disconnect", "token", "pause-resume"])
def test_late_change_discards_question_without_spending_its_receipt(pair, monkeypatch, event, change):
    p = pair
    cid = p.first.connection_id
    credentials = [(cid, p.token)]
    prompt = "Juniper synthetic lookup"
    data = json.dumps({"session_id": SESSION, "prompt": prompt, "cwd": str(p.tmp_path)})

    def invoke():
        out = StringIO()
        command = hooks.HookRequest(event, "codex", p.path, *credentials[-1])
        assert hooks.run_hook(command, StringIO(data), out, replacements=p.request.param) == 0
        return out.getvalue()

    prepare = hooks._with_question
    rendered = []

    def interleave(*args, **kwargs):
        result = prepare(*args, **kwargs)
        if change == "audit":
            p.control.record(host="claude", connection_id=p.peer.connection_id, action="search", outcome="ok")
        elif change == "disconnect":
            p.control.revoke(cid)
            grant, token = p.control.create_grant("codex", mode=MODE_READ_ONLY)
            credentials.append((grant.connection_id, token))
        elif change == "token":
            credentials.append((cid, p.control.reissue_token(cid)))
        else:
            p.control.set_mode(cid, MODE_PAUSED)
            p.control.set_mode(cid, MODE_READ_ONLY)
        rendered.append(result)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(hooks, "_with_question", interleave)
        assert invoke() == ""
    attempted, = rendered
    assert flags.QUESTION in attempted and PUBLIC in attempted and p.marked.memory_id in attempted
    lines = [json.loads(line) for file in recalls.hooks_folder(p.tmp_path).glob("*.jsonl")
             for line in file.read_text(encoding="utf-8").splitlines()]
    if change == "audit":
        line, = lines
        assert (line["event"], line["connection_id"], line["missed"], line["items"]) == (event, cid, "changed", 0)
        for secret in (p.token, SESSION, prompt, PUBLIC, p.marked.memory_id, p.marked.title):
            assert secret not in json.dumps(line)
    else:
        assert lines == []
    assert not flags.question_notes(p.note_path)
    delivered = invoke()
    assert delivered.count(flags.QUESTION) == 1 and p.marked.memory_id in delivered
    assert flags.QUESTION not in invoke()
