# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Showing a mark in the owner list must not publish the record as current."""

import pytest

from bio_ce.storage.project_schema import ensure_schema
from bio_ce.supersession import Action
from bio_ce.webview.bridge import Bridge
from tests.integration.test_desktop_presentation import change, desk, rows  # noqa: F401


@pytest.fixture
def owner(desk):
    ensure_schema(desk.app._store, initialize=True)
    with desk.control.held_write():
        desk.control.install_flag_cutover()
    desk.bridge = Bridge(desk.context, current_only=True)
    return desk


def test_ordinary_mark_is_listed_and_counted_without_becoming_current(owner):
    d = owner
    key = d.a.memory_id
    assert d.bridge.flag_wrong("general", key)["ok"]
    tagged, = rows(d.bridge, "cedar")
    assert tagged["id"] == key and tagged["flagged"] and tagged["status"] == "flagged"
    assert {row["id"] for row in rows(d.bridge)} == {key, d.b.memory_id}
    spaces = d.bridge.spaces()
    assert spaces["total"] == 2 and next(s["count"] for s in spaces["spaces"] if s["id"] == "general") == 2
    view = d.app.project_view(d.control, d.control.spaces)
    assert [r.memory_id for r in view.current(d.app.scope)] == [d.b.memory_id]
    assert [r.memory_id for r in view.list_current(d.app.scope, limit=500, offset=0)] == [d.b.memory_id]
    card = d.bridge.memory("general", key)
    assert card["flag"]["on"] and card["memory"]["status"] == "flagged"
    latest = card["versions"][0]
    assert latest["status"] == "flagged" and latest["latest"] and not latest["current"]
    assert d.bridge.clear_flag("general", key, latest["id"], card["flag"]["id"])["ok"]
    clean, = rows(d.bridge, "cedar")
    assert clean["status"] == "current" and not clean["flagged"]


@pytest.mark.parametrize("cancelled", [False, True], ids=["superseded", "stopped"])
def test_mark_never_reactivates_an_independently_retired_source(owner, cancelled):
    d = owner
    change(d, Action.LINK)
    if cancelled:
        change(d, Action.CANCEL)
    key = d.a.memory_id
    assert d.bridge.flag_wrong("general", key)["ok"]
    assert [row["id"] for row in rows(d.bridge)] == [d.b.memory_id]
    assert d.bridge.spaces()["total"] == 1
    hidden, = rows(d.bridge, flagged=True)
    assert hidden["id"] == key and hidden["flagged"] and hidden["status"] != "current"
    card = d.bridge.memory("general", key)
    assert d.bridge.clear_flag("general", key, d.a.revision_id, card["flag"]["id"])["ok"]
    assert [row["id"] for row in rows(d.bridge)] == [d.b.memory_id]
    assert d.bridge.memory("general", key)["memory"]["status"] == ("suspended" if cancelled else "superseded")
