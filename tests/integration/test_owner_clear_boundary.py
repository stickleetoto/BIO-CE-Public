# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""The desktop acts on the exact wrong mark and head the person saw."""

from contextlib import closing
from pathlib import Path

import pytest

from bio_ce.desktop import DesktopMemoryService
from bio_ce.webview.bridge import Context
from tests.integration.test_live_flag_permissions import _restore, live  # noqa: F401

from bio_ce.webview.bridge import Bridge
from tests.integration.test_desktop_presentation import desk  # noqa: F401


@pytest.mark.parametrize("event", ["same", "another_mark", "edit", "moved", "wrong_space", "missing_id"])
def test_only_the_displayed_revision_and_mark_can_be_cleared(desk, event):
    d = desk
    key = d.b.memory_id
    other = d.control.create_space("Separate")
    bridge = Bridge(d.context)
    mark = d.app.flag_wrong(d.control, key)
    card = bridge.memory("general", key)
    assert card["flag"]["on"]
    rev = card["memory"]["revision_id"]
    if event == "another_mark":
        assert d.control.close_flag(key, "cleared", closed_by="user_app")
        assert d.app.flag_wrong(d.control, key) != mark
    elif event == "edit":
        d.app.revise(d.b, title="Later", content="Changed source", source_ref="synthetic")
    elif event == "moved":
        assert d.app._store.move(d.app.scope, other.curated, [key]) == 1
    before = d.control.open_flags()
    space = other.space_id if event == "wrong_space" else "general"
    if event == "missing_id":
        answer = bridge.clear_flag(space, key)
    else:
        assert card["flag"]["id"] == str(mark)
        assert card["flag"]["revision_id"] == rev
        answer = bridge.clear_flag(space, key, rev, card["flag"]["id"])
    assert answer["ok"] == (event == "same")
    assert d.control.open_flags() == (() if event == "same" else before)


@pytest.mark.parametrize("bulk", [False, True])
def test_mark_is_visible_and_owner_can_clear_it_after_move_undo(live, bulk):
    row = _restore(live, live.general, live.project, bulk=bulk)
    with closing(DesktopMemoryService(Path(live.store.path))) as service:
        bridge = Bridge(Context(paths=None, dialogs=None, service=service, control=live.control),
                        current_only=True)
        card = bridge.memory("general", row.memory_id)
        assert card["flag"]["on"] and card["flag"]["revision_id"] == row.revision_id
        assert bridge.flag_wrong("general", row.memory_id)["ok"]
        same = bridge.memory("general", row.memory_id)
        assert same["flag"] == card["flag"]
        assert bridge.clear_flag("general", row.memory_id, row.revision_id, card["flag"]["id"])["ok"]
        assert not bridge.memory("general", row.memory_id)["flag"]["on"]
        assert not live.control.open_flags()
