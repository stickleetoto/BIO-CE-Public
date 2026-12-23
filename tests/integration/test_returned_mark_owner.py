# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""The ordinary app can find and clear a mark after returning to the original space."""

from unittest.mock import Mock

import pytest

from bio_ce.control_store import MODE_AUTO_MEMORY
from bio_ce.space_moves import move_memories
from bio_ce.storage.move_commit import move_write
from bio_ce.webview.bridge import Bridge
from tests.integration.test_desktop_presentation import desk, rows  # noqa: F401


@pytest.mark.parametrize("route", ["undo", "bulk", "backup"])
def test_ordinary_owner_finds_and_clears_the_same_mark_at_the_returned_location(desk, route):
    d = desk
    bridge = Bridge(d.context)
    origin = d.control.space("general")
    later = d.control.create_space("Marked here")
    key = d.a.memory_id
    if route == "bulk":
        grant, _ = d.control.create_grant("codex", mode=MODE_AUTO_MEMORY)
        with move_write(d.control, d.app._store):
            moved = move_memories(d.app._store, d.control, connection_id=grant.connection_id,
                                  source=origin, target=later, memory_ids=[key])
        assert [item["memory_id"] for item in moved["moved"]] == [key]
    else:
        assert bridge.move(origin.space_id, key, later.space_id)["result"]["moved"] == 1
    assert bridge.flag_wrong(later.space_id, key)["ok"]
    prior = bridge.memory(later.space_id, key)
    mark = prior["flag"]
    assert mark["on"] and mark["revision_id"] == d.a.revision_id

    if route == "undo":
        event, = prior["moves"]
        assert bridge.undo_move(event["id"])["result"]["status"] == "undone"
    elif route == "bulk":
        plan = bridge.bulk_preview(grant.connection_id, "week")
        assert [item["memory_id"] for item in plan["moves"]] == [key]
        assert bridge.bulk_apply(plan["token"])["moves_undone"] == 1
    else:
        # Select the actual automatic pre-move backup, without a native file dialog.
        folder = d.app.database.parent / "backups"
        backup, = (path for path in folder.glob("auto-before-move-*.sqlite3")
                   if not path.name.endswith(".control.sqlite3"))
        d.context.dialogs.ask_open_file = Mock(return_value=str(backup))
        assert bridge.restore_backup()["ok"]

    # The old drawer cannot clear the mark after the memory has left its space.
    assert not bridge.clear_flag(later.space_id, key, d.a.revision_id, mark["id"])["ok"]
    tagged, = rows(bridge, flagged=True, space=origin.space_id)
    assert tagged["id"] == key and tagged["space_id"] == origin.space_id and tagged["flagged"]
    card = bridge.memory(tagged["space_id"], tagged["id"])
    assert card["flag"]["on"] and card["flag"]["id"] == mark["id"]
    assert card["memory"]["content"] == d.a.content
    assert bridge.clear_flag(tagged["space_id"], key, card["memory"]["revision_id"], card["flag"]["id"])["ok"]
    assert not rows(bridge, flagged=True, space=origin.space_id)
    assert not bridge.memory(origin.space_id, key)["flag"]["on"]
    assert d.app.read(key).revision_id == d.a.revision_id
