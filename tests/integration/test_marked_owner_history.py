# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Owner history, revision changes and clearing a wrong mark are distinct actions."""

import pytest

from bio_ce.storage.project_schema import ensure_schema
from bio_ce.webview.bridge import Bridge
from tests.integration.test_desktop_presentation import desk, rows  # noqa: F401


@pytest.mark.parametrize("migrated", [False, True], ids=["ordinary", "migrated"])
def test_marked_owner_history_is_readable_without_implicitly_clearing_the_mark(desk, migrated):
    d = desk
    if migrated:
        ensure_schema(d.app._store, initialize=True)
    bridge = Bridge(d.context, current_only=migrated)
    key = d.a.memory_id
    other = d.control.create_space("Unrelated project")
    assert bridge.flag_wrong("general", key)["ok"]
    mark, = d.control.open_flags()
    original = d.app.history(key)
    assert mark["memory_id"] == key and mark["revision_id"] == d.a.revision_id

    def marked_detail():
        flagged, = rows(bridge, flagged=True)
        assert flagged["id"] == key and flagged["flagged"]
        detail = bridge.memory("general", key)
        assert detail["ok"] and detail["flag"]["on"]
        assert detail["memory"]["id"] == key
        if migrated:
            assert detail["memory"]["status"] == "flagged"
            assert detail["versions"][0]["latest"]
            assert not any(item["current"] for item in detail["versions"])
            listed, = (row for row in rows(bridge) if row["id"] == key)
            assert listed["flagged"] and listed["status"] == "flagged"
        assert d.control.open_flags() == (mark,)
        return detail["versions"]

    versions = marked_detail()
    assert [(v["id"], v["title"], v["content"]) for v in versions] == [
        (rev.revision_id, rev.title, rev.content) for rev in (d.a, d.old)]
    denied = bridge.memory(other.space_id, key)
    assert not denied["ok"] and "versions" not in denied
    assert d.old.content not in str(denied) and d.a.content not in str(denied)
    assert d.app.history(key) == original and d.control.open_flags() == (mark,)

    # An explicit owner edit leaves the mark on the same memory. A stale drawer
    # cannot roll it back, even though both historical versions remain readable.
    edited = d.app.revise(d.a, title="Owner edit", content="New owner wording", source_ref="synthetic")
    assert not bridge.revert_to("general", key, d.a.revision_id, d.old.revision_id)["ok"]
    assert d.app.history(key) == (*original, edited)
    assert marked_detail()[0]["id"] == edited.revision_id
    restored = bridge.revert_to("general", key, edited.revision_id, d.old.revision_id)
    assert restored["ok"]
    latest, edit, previous, first = marked_detail()
    assert latest["id"] == restored["revision_id"] and latest["content"] == d.old.content
    assert [v["id"] for v in (edit, previous, first)] == [
        edited.revision_id, d.a.revision_id, d.old.revision_id]
    history = d.app.history(key)
    assert history[:-1] == (*original, edited)
    assert d.app.flag_of(d.control, key)["revision"].revision_id == latest["id"]

    # Clearing is a separate owner operation. It must not rewrite any revision.
    assert bridge.clear_flag("general", key, latest["id"], str(mark["flag_id"]))["ok"]
    assert not d.control.open_flags() and d.app.history(key) == history
    assert not bridge.memory("general", key)["flag"]["on"]
    assert key in {row["id"] for row in rows(bridge)}
    closed = d.control._connection.execute(
        "SELECT status, closed_by FROM memory_flags WHERE flag_id=?", (mark["flag_id"],)).fetchone()
    assert tuple(closed) == ("cleared", "user_app")
