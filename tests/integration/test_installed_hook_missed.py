# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Installed CLI recall accounting. Only synthetic files and redirected byte streams."""

from contextlib import closing
from io import BytesIO
import json
import sqlite3
import sys
from types import SimpleNamespace

import pytest

from bio_ce import cli, flags, host_hooks as hooks, recalls
from bio_ce.control_store import MODE_AUTO_MEMORY, MODE_READ_ONLY, ControlStore, control_database_for
from bio_ce.core.models import SourceProvenance
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


SESSION = "private-session-synthetic-710"
PROMPT = "Juniper private-prompt-synthetic-847"
VISIBLE = "Juniper ordinary detail"
MARKED = "Juniper marked detail"
PERSONAL = "Juniper personal detail"


@pytest.fixture(params=[False, True], ids=["unconverted", "converted"])
def installed(request, tmp_path, monkeypatch):
    for name, _ in hooks.FOREIGN_HOOK_MARKERS:
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "memories.sqlite3"
    authority = control_database_for(path)
    with SQLiteMemoryStore(path) as store, ControlStore(authority) as control:
        if request.param:
            ensure_schema(store, initialize=True)
            with control.held_write():
                control.install_flag_cutover()
        grant, token = control.create_grant("codex", mode=MODE_AUTO_MEMORY)
        cid = grant.connection_id
        control.set_personal_enabled(True)
        control.set_personal_access(cid, can_read=True, can_write=False)
        scope = control.space("general").curated

        def add(target, title):
            return store.add(target, title=title, content="Synthetic recall body.",
                             source=SourceProvenance("user-entered", "test"))

        add(scope, VISIBLE)
        add(control.personal_space().curated, PERSONAL)
        marked = add(scope, MARKED)
        control.flag_wrong(marked.memory_id, marked.revision_id, project=scope.project, namespace=scope.namespace)
        folder = recalls.hooks_folder(tmp_path)
        questions = folder / flags.QUESTIONS_FILE
        actual = hooks.run_hook

        def invoke(event, *, frozen=True, prompt=PROMPT):
            branches = []

            def observe(*args, **kwargs):
                branches.append((kwargs.get("replacements", False), kwargs.get("handoff") is not None))
                return actual(*args, **kwargs)

            payload = {"session_id": SESSION, "prompt": prompt, "cwd": str(tmp_path)}
            output = BytesIO()
            with monkeypatch.context() as patch:
                patch.setattr(hooks, "run_hook", observe)
                patch.setattr(sys, "frozen", frozen, raising=False)
                patch.setattr(sys, "stdin", SimpleNamespace(buffer=BytesIO(json.dumps(payload).encode())))
                patch.setattr(sys, "stdout", SimpleNamespace(buffer=output))
                assert cli.main(["hook", event, "--host", "codex", "--db", str(path),
                                 "--connection", cid, "--token", token]) == 0
            assert branches == [(frozen, frozen and request.param and event == hooks.SESSION_START)]
            return output.getvalue().decode()

        def lines():
            return [json.loads(line) for file in folder.glob("*.jsonl")
                    for line in file.read_text(encoding="utf-8").splitlines()]

        yield SimpleNamespace(**locals())


@pytest.mark.parametrize("event", [hooks.SESSION_START, hooks.USER_PROMPT])
def test_installed_busy_recall_is_counted_once_without_consuming_question(installed, monkeypatch, event):
    p = installed
    render = "_session_context" if event == hooks.SESSION_START else "_prompt_context"
    original = getattr(hooks, render)
    rendered = []

    def interrupted(*args, **kwargs):
        rendered.append(original(*args, **kwargs))
        # Inject an actual SQLite busy error below build_context, after materializing
        # the private result. The product reader never needs a writer reservation.
        with closing(sqlite3.connect(p.authority, timeout=0, isolation_level=None)) as contender:
            contender.execute("BEGIN IMMEDIATE")
            pytest.fail("expected the other connection to own the writer reservation")

    with monkeypatch.context() as patch, p.control.held_write():
        patch.setattr(hooks, render, interrupted)
        assert p.invoke(event) == ""
    assert rendered and VISIBLE in rendered[0]
    assert not p.questions.exists()
    line, = p.lines()
    assert (line["connection_id"], line["event"], line["missed"], line["items"]) == (p.cid, event, "locked", 0)
    assert recalls.missed_recalls(p.tmp_path, None, p.cid) == 1
    for private in (p.token, SESSION, PROMPT, VISIBLE, PERSONAL, MARKED, p.marked.memory_id):
        assert private not in json.dumps(line)
    delivered = p.invoke(hooks.SESSION_START)
    assert delivered.count(flags.QUESTION) == 1 and p.marked.memory_id in delivered
    assert flags.QUESTION not in p.invoke(hooks.SESSION_START)
    assert recalls.missed_recalls(p.tmp_path, None, p.cid) == 1


def test_installed_empty_prompt_does_not_count_or_consume_question(installed):
    p = installed
    p.control.set_mode(p.cid, MODE_READ_ONLY)
    assert p.invoke(hooks.USER_PROMPT, prompt="zzzznonmatchingword") == ""
    assert not p.lines() and not p.questions.exists()
    assert flags.QUESTION in p.invoke(hooks.SESSION_START)


def test_installed_revocation_discards_render_without_question_or_missed_count(installed, monkeypatch):
    p = installed
    original = hooks._session_context
    rendered = []

    def revoke(*args, **kwargs):
        rendered.append(original(*args, **kwargs))
        p.control.revoke(p.cid)
        return rendered[-1]

    monkeypatch.setattr(hooks, "_session_context", revoke)
    assert p.invoke(hooks.SESSION_START) == ""
    assert rendered and VISIBLE in rendered[0]
    assert not p.lines() and not p.questions.exists()


def test_unconverted_installed_auto_memory_matches_legacy_cli_with_personal_and_mark(installed, monkeypatch):
    p = installed
    if p.request.param:
        # An opted-in database has no legacy parity contract. Check its delivery independently.
        output = p.invoke(hooks.SESSION_START)
    else:
        with monkeypatch.context() as patch:
            patch.setattr(recalls, "hooks_folder", lambda _: p.tmp_path / "legacy-runtime")
            legacy = p.invoke(hooks.SESSION_START, frozen=False)
        output = p.invoke(hooks.SESSION_START)
        assert output == legacy
    context = json.loads(output)["hookSpecificOutput"]["additionalContext"]
    assert "Auto memory is ON" in context and VISIBLE in context and PERSONAL not in context
    assert context.count(flags.QUESTION) == 1 and context.count(p.marked.memory_id) == 1
    assert p.questions.exists() and len(p.lines()) == 1
