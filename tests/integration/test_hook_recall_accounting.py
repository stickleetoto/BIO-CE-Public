# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Exercise the command boundary and daily accounting using two real connections."""

from datetime import date, timedelta
from io import StringIO
import json
import sqlite3

import pytest

from bio_ce import flags, host_hooks as hooks, recalls
from bio_ce.control_store import ControlStore, control_database_for
from tests.integration.test_hook_peer_writes import PUBLIC, pair
from tests.integration.test_installed_hook_missed import MARKED, PERSONAL, PROMPT, SESSION, VISIBLE, installed


def check_miss(p, event, reason):
    line, = p.lines()
    assert (line["connection_id"], line["event"], line["items"], line["missed"]) == (p.cid, event, 0, reason)
    for value in (p.token, SESSION, PROMPT, VISIBLE, PERSONAL, MARKED, p.marked.memory_id):
        assert value not in json.dumps(line)
    assert recalls.missed_recalls(p.tmp_path, None, p.cid) == 1
    tomorrow = date.today() + timedelta(days=1)
    totals = recalls.collect(p.tmp_path, p.control, today=tomorrow)
    assert not any(totals.values()) and not p.lines()
    assert recalls.missed_recalls(p.tmp_path, p.control, p.cid, today=tomorrow) == 1
    assert recalls.missed_recalls(p.tmp_path, p.control, "someone-else", today=tomorrow) == 0


@pytest.mark.parametrize("event", [hooks.SESSION_START, hooks.USER_PROMPT])
def test_personal_scope_never_retries_and_records_a_discard_once(installed, monkeypatch, event):
    p = installed
    name = "_session_context" if event == hooks.SESSION_START else "_prompt_context"
    render, rendered = getattr(hooks, name), []

    def commit(*args, **kwargs):
        rendered.append(render(*args, **kwargs))
        p.control.record(host="codex", connection_id=p.cid, action="search", outcome="ok")
        return rendered[-1]

    with monkeypatch.context() as patch:
        patch.setattr(hooks, name, commit)
        assert p.invoke(event) == ""
    assert len(rendered) == 1 and VISIBLE in rendered[0] and not p.questions.exists()
    check_miss(p, event, "changed")
    assert flags.QUESTION in p.invoke(hooks.SESSION_START)


def test_unavailable_mark_reader_counts_an_error_without_disclosing_it(installed, monkeypatch):
    p = installed

    def fail(*args, **kwargs):
        raise sqlite3.OperationalError(PERSONAL)

    monkeypatch.setattr(ControlStore, "open_flags", fail)
    command = hooks.HookRequest(hooks.SESSION_START, "codex", p.path, p.cid, p.token)
    assert hooks.build_context(command, {"session_id": SESSION}) == ""
    assert not p.lines()
    assert p.invoke(hooks.SESSION_START) == "" and not p.questions.exists()
    check_miss(p, hooks.SESSION_START, "error")


@pytest.mark.parametrize("event", [hooks.SESSION_START, hooks.USER_PROMPT])
@pytest.mark.parametrize("interference", ["once", "twice", "moved-back"])
def test_default_recall_compares_current_heads_before_one_delivery(pair, monkeypatch, event, interference):
    p = pair
    name = "_session_context" if event == hooks.SESSION_START else "_prompt_context"
    render, rendered = getattr(hooks, name), []

    def commit(*args, **kwargs):
        rendered.append(render(*args, **kwargs))
        if interference == "moved-back" and len(rendered) == 1:
            assert p.store.move(p.scope, p.other.curated, [p.safe.memory_id]) == 1
            assert p.store.move(p.other.curated, p.scope, [p.safe.memory_id]) == 1
        elif interference == "twice" or len(rendered) == 1:
            with ControlStore(control_database_for(p.path)) as peer:
                peer.record(host="claude", connection_id=p.peer.connection_id, action="search", outcome="ok")
        return rendered[-1]

    monkeypatch.setattr(hooks, name, commit)
    command = hooks.HookRequest(event, "codex", p.path, p.first.connection_id, p.token)
    out = StringIO()
    data = StringIO(json.dumps({"session_id": SESSION, "prompt": PROMPT, "cwd": str(p.tmp_path)}))
    assert hooks.run_hook(command, data, out, replacements=p.request.param) == 0
    assert PUBLIC in rendered[0]
    lines = [json.loads(line) for file in recalls.hooks_folder(p.tmp_path).glob("*.jsonl")
             for line in file.read_text(encoding="utf-8").splitlines()]
    can_compare = event == hooks.SESSION_START or not p.request.param
    assert len(rendered) == (2 if can_compare else 1)
    if interference == "once" and can_compare:
        assert out.getvalue().count(PUBLIC) == 1 and flags.QUESTION in out.getvalue()
        assert p.note_path.exists() and len(lines) == 1 and "missed" not in lines[0]
    else:
        assert not out.getvalue() and not p.note_path.exists()
        assert len(lines) == 1 and lines[0]["missed"] == "changed"
        assert recalls.missed_recalls(p.tmp_path, None, p.first.connection_id) == 1
