# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A retry notice cannot assert that a selected memory was edited."""

import pytest

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.webview.bridge import Bridge
from .test_desktop_presentation import desk  # noqa: F401


@pytest.mark.parametrize("change", ["none", "audit", "mark"])
@pytest.mark.parametrize("language", ["ko", "en"])
def test_export_explains_an_unverified_snapshot_without_writing_or_repeating(desk, change, language):
    desk.control.set_ui_language(language)
    grant, _ = desk.control.create_grant("codex")
    bridge = Bridge(desk.context)

    def pick(name):
        if change == "audit":
            peer.record(host="codex", connection_id=grant.connection_id, action="search", outcome="ok")
        elif change == "mark":
            scope = peer.space("general").curated
            peer.flag_wrong(desk.a.memory_id, desk.a.revision_id, project=scope.project, namespace=scope.namespace)
        return str(desk.output)

    desk.context.dialogs.ask_save_file.side_effect = pick
    with ControlStore(control_database_for(desk.app.database)) as peer:
        start = desk.control.access_stamp()
        reply = bridge.export_memories(["general"])
        assert (desk.control.access_stamp() != start) == (change != "none")
    desk.context.dialogs.ask_save_file.assert_called_once()
    if change == "none":
        assert reply["ok"] and reply["count"] == 2
        assert desk.a.content in desk.output.read_text(encoding="utf-8")
        return
    assert not reply["ok"] and not desk.output.exists()
    assert not any(value in str(reply) for value in (desk.a.content, desk.a.memory_id, str(desk.output)))
    expected = ("확인", "권한", "다시") if language == "ko" else ("verify", "access", "try again")
    assert all(word in reply["error"].lower() for word in expected)
