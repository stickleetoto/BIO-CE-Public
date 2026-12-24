# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Startup refusal must explain how to preserve the pair without revealing the failed record."""

from types import SimpleNamespace

import pytest

from bio_ce import connections, desktop, project_entry
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.webview.app import open_data
from bio_ce.webview.bridge import Bridge, Context
from tests.integration.test_old_pair_erasure import blocked, intents, old_steps, pair, setting


@pytest.mark.parametrize("phase", ["control", "intent", "unrelated"])
def test_project_refusal_preserves_pair_and_shows_only_static_guidance(tmp_path, monkeypatch, phase):
    def manager(database, root):
        control = ControlStore(control_database_for(database))
        return SimpleNamespace(control=control, close=control.close)

    monkeypatch.setattr(desktop, "privacy_acknowledged", lambda _: True)
    monkeypatch.setattr(connections, "MCPConnectionManager", manager)
    with pair(tmp_path, before=True) as p:
        private = (p.target.title, p.target.content, p.target.memory_id, p.target.revision_id, p.token, str(p.path))
        if phase == "unrelated":
            def fail(control, store):
                raise RuntimeError(" ".join(private))
            monkeypatch.setattr(project_entry, "resume_moves", fail)
        else:
            old_steps(p, phase)
        before = setting(p.control), intents(p.control)
        paths = SimpleNamespace(user_database=p.path, root=tmp_path, settings_file=None)
        ctx = Context(paths=paths, dialogs=None, state="privacy")
        open_data(ctx)
        try:
            view = Bridge(ctx).overview()
            assert view["ok"] and view["state"] == "failed"
            assert ctx.service is ctx.connections is ctx.control is None
            assert (setting(p.control), intents(p.control)) == before
            assert p.store.read(p.scope, p.target.memory_id) == p.target
            if phase != "unrelated":
                blocked(p.control)
            assert set(view["problem"]) == {"detail"}
            assert all(part not in str(view) for part in private)
            detail = view["problem"]["detail"]
            assert "Close BIO CE" in detail and "connected AI tools" in detail
            assert "entire original data folder" in detail and "both databases" in detail
            assert "older version" in detail and "delete or replace" in detail
            assert "연결된 AI 도구" in detail and "종료" in detail
            assert "원래 데이터 폴더 전체" in detail and "두 데이터베이스" in detail
            assert "구판" in detail and "삭제하거나 교체하지 마세요" in detail
            assert detail.count("-wal") == detail.count("-shm") == 2
        finally:
            if ctx.connections is not None:
                ctx.connections.close()
            if ctx.service is not None:
                ctx.service.close()
