# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Installed app presentation contract. Synthetic local files and fake output sinks only."""

from contextlib import closing
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from bio_ce import context_copy, exporter
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.desktop import DesktopMemoryService
from bio_ce.project_state import Evidence
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.replacement_store import ReplacementStore
from bio_ce.supersession import Action, Change, Rights
from bio_ce.webview.bridge import Bridge, Context
from bio_ce.webview.rules import JS_API


@pytest.fixture
def desk(tmp_path):
    path = tmp_path / "data" / "memories.sqlite3"
    output = tmp_path / "chosen.md"
    dialogs = SimpleNamespace(ask_save_file=Mock(return_value=str(output)), confirm_native=Mock(return_value=False))
    with closing(DesktopMemoryService(path)) as app, ControlStore(control_database_for(path)) as control:
        context = Context(paths=None, dialogs=dialogs, service=app, control=control, clipboard=Mock())
        old = app.add(title="Earlier", content="Earlier draft only", source_ref="synthetic")
        a = app.revise(old, title="Amber bridge", content="Cedar predecessor", source_ref="synthetic")
        b = app.add(title="New crossing", content="Maple terminal", source_ref="synthetic")
        yield SimpleNamespace(app=app, control=control, context=context, old=old, a=a, b=b, output=output)


def change(d, action):
    a, b = (Evidence("general", row.memory_id, row.revision_id) for row in (d.a, d.b))
    refs = frozenset((a, b))
    links = ReplacementStore(d.app._store, lambda: Rights(1, refs, refs),
                             scope_of={"general": d.control.space("general").curated}.__getitem__)
    request = Change(uuid4().hex, links.generation, action, (a,), b if action is Action.LINK else None,
                     b if action is Action.CANCEL else None)
    links.apply(request, actor="user_app", confirmed_by="user_app", confirm=lambda _: True)


@pytest.fixture
def linked(desk):
    ensure_schema(desk.app._store, initialize=True)
    change(desk, Action.LINK)
    return desk


@pytest.fixture
def active(linked):
    linked.bridge = Bridge(linked.context, current_only=True)
    return linked


def rows(bridge, query="", *, history=False, flagged=False, space="general"):
    result = bridge.memories(space, query, "changed", flagged, True) if history else (
        bridge.memories(space, query, "changed", flagged))
    assert result["ok"] and result["total"] == len(result["rows"])
    return result["rows"]


def status_by_id(d):
    return {row["id"]: row["status"] for row in rows(d.bridge, history=True)}


def test_default_is_still_the_original_contract_even_with_an_approved_link(linked):
    d = linked
    bridge = Bridge(d.context)
    assert {row["id"] for row in rows(bridge)} == {d.a.memory_id, d.b.memory_id}
    assert all("status" not in row for row in rows(bridge))
    detail = bridge.memory("general", d.a.memory_id)
    assert "status" not in detail["memory"]
    assert detail["versions"][0]["current"] and "latest" not in detail["versions"][0]
    assert bridge.export_memories(["general"])["count"] == 2
    assert d.a.content in d.output.read_text(encoding="utf-8")
    assert bridge.copy_context(["general"])["ok"]
    assert d.a.content in d.context.clipboard.call_args.args[0]


def test_owner_can_enable_after_migration_without_restarting_or_exposing_an_api(desk):
    d = desk
    enabled = False
    bridge = Bridge(d.context, current_only=lambda: enabled)
    assert len(rows(bridge)) == 2
    assert all("status" not in row for row in rows(bridge))
    ensure_schema(d.app._store, initialize=True)
    change(d, Action.LINK)
    enabled = True
    assert [row["id"] for row in rows(bridge)] == [d.b.memory_id]
    assert {name for name in dir(bridge) if not name.startswith("_")} == set(JS_API)


def test_missing_schema_never_falls_back_to_raw_or_creates_tables(desk):
    d = desk
    bridge = Bridge(d.context, current_only=True)
    assert not bridge.memories("general")["ok"]
    assert not bridge.export_memories(["general"])["ok"]
    assert not bridge.copy_context(["general"])["ok"]
    assert not d.output.exists()
    d.context.clipboard.assert_not_called()
    assert not d.app._store._connection.execute(
        "SELECT 1 FROM sqlite_master WHERE name='replacement_current'").fetchone()


def test_current_totals_and_casefold_search_use_only_the_terminal(active):
    d = active
    spaces = d.bridge.spaces()
    assert spaces["total"] == 1
    assert next(s["count"] for s in spaces["spaces"] if s["id"] == "general") == 1
    for query in ("", "AMber CeDar", "Maple"):
        row, = rows(d.bridge, query)
        assert (row["id"], row["title"], row["summary"], row["status"]) == (
            d.b.memory_id, d.b.title, d.b.content, "current")
        assert d.a.memory_id not in str(row)
    assert rows(d.bridge, "Earlier draft") == []
    assert rows(d.bridge, "amber maple") == []  # never mix terms across two memories


def test_management_and_drawer_keep_original_ids_and_distinguish_latest_from_current(active):
    d = active
    assert status_by_id(d) == {d.a.memory_id: "superseded", d.b.memory_id: "current"}
    detail = d.bridge.memory("general", d.a.memory_id)
    assert detail["memory"]["status"] == "superseded"
    assert detail["memory"]["content"] == d.a.content
    assert d.b.content not in str(detail) and d.b.memory_id not in str(detail)
    latest, older = detail["versions"]
    assert (latest["id"], latest["latest"], latest["current"], latest["status"]) == (
        d.a.revision_id, True, False, "superseded")
    assert (older["id"], older["latest"], older["current"], older["status"]) == (
        d.old.revision_id, False, False, "historical")
    current, = d.bridge.memory("general", d.b.memory_id)["versions"]
    assert current["current"] and current["latest"] and current["status"] == "current"


def test_cancel_requires_a_separate_reactivation_before_source_returns(active):
    d = active
    change(d, Action.CANCEL)
    assert status_by_id(d)[d.a.memory_id] == "suspended"
    assert rows(d.bridge, "amber") == []
    version = d.bridge.memory("general", d.a.memory_id)["versions"][0]
    assert version["latest"] and not version["current"] and version["status"] == "suspended"
    change(d, Action.REACTIVATE)
    assert status_by_id(d)[d.a.memory_id] == "current"
    assert [r["id"] for r in rows(d.bridge, "amber")] == [d.a.memory_id]


def test_reverting_a_predecessor_revises_that_id_without_reactivating_it(active):
    d = active
    result = d.bridge.revert_to("general", d.a.memory_id, d.a.revision_id, d.old.revision_id)
    assert result["ok"]
    assert d.app.read(d.a.memory_id).content == d.old.content
    assert d.app.read(d.b.memory_id).revision_id == d.b.revision_id
    assert status_by_id(d)[d.a.memory_id] == "suspended"
    assert rows(d.bridge, "Earlier draft") == []


def test_deleted_destination_can_be_restored_but_neither_end_is_auto_approved(active):
    d = active
    d.app.retract(d.b, control=d.control)
    assert rows(d.bridge) == []
    assert status_by_id(d) == {d.a.memory_id: "suspended"}
    assert not d.bridge.memory("general", d.b.memory_id)["ok"]
    assert [r["id"] for r in d.bridge.deleted("general")["rows"]] == [d.b.memory_id]
    assert d.bridge.restore("general", d.b.memory_id)["ok"]
    assert status_by_id(d) == {d.a.memory_id: "suspended", d.b.memory_id: "suspended"}
    assert rows(d.bridge) == []


def test_forget_uses_native_confirmation_and_the_original_id(active):
    d = active
    with d.control.held_write():
        d.control.install_flag_cutover()
    assert d.bridge.forget("general", d.a.memory_id)["refused"]
    assert d.a.title in d.context.dialogs.confirm_native.call_args.args[1]
    assert d.app.history(d.a.memory_id)[0].content == d.old.content
    d.context.dialogs.confirm_native.return_value = True
    assert d.bridge.forget("general", d.a.memory_id)["ok"]
    assert status_by_id(d) == {d.b.memory_id: "current"}
    assert d.app.read(d.b.memory_id).content == d.b.content


def test_flagged_target_blocks_route_but_stays_manageable(active):
    d = active
    assert d.bridge.flag_wrong("general", d.b.memory_id)["ok"]
    tagged, = rows(d.bridge)
    assert tagged["id"] == d.b.memory_id and tagged["flagged"] and tagged["status"] == "flagged"
    assert rows(d.bridge, "cedar") == []  # No indirect match through a marked destination.
    assert status_by_id(d)[d.a.memory_id] == "suspended"
    flagged, = rows(d.bridge, flagged=True)
    assert flagged["id"] == d.b.memory_id and flagged["flagged"]
    card = d.bridge.memory("general", d.b.memory_id)
    assert d.bridge.clear_flag("general", d.b.memory_id, d.b.revision_id, card["flag"]["id"])["ok"]
    assert [r["id"] for r in rows(d.bridge)] == [d.b.memory_id]


@pytest.mark.parametrize("cancel", [False, True])
def test_current_outputs_filter_sources_but_owner_data_and_history_remain(active, cancel):
    d = active
    if cancel:
        change(d, Action.CANCEL)
    assert d.bridge.export_memories(["general"])["count"] == 1
    assert d.bridge.copy_context(["general"])["ok"]
    for text in (d.output.read_text(encoding="utf-8"), d.context.clipboard.call_args.args[0]):
        assert text.count(d.b.content) == 1
        assert all(value not in text for value in (d.a.title, d.a.content, d.old.content, d.a.memory_id))
    original = d.app.export_text([d.control.space("general")], exporter.ExportOptions(("general",)),
                                 personal_allowed=False)
    assert original.count == 2 and d.a.content in original.text
    assert d.a.content in d.app.export_selected([d.a.memory_id])
    assert [rev.content for rev in d.app.history(d.a.memory_id)] == [d.old.content, d.a.content]


@pytest.mark.parametrize("personal", [False, True])
def test_space_lost_while_choosing_a_file_is_not_exported_or_read_as_history(active, personal):
    d = active
    if personal:
        d.control.set_personal_enabled(True)
        space = PERSONAL_SPACE
    else:
        space = d.control.create_space("Synthetic garden")
    before = d.app.scope
    d.app.use_space(space.curated)
    note = d.app.add(title="Private row", content="Hidden garden", source_ref="synthetic")
    d.app.use_space(before)
    assert d.bridge.memory(space.space_id, note.memory_id)["ok"]
    assert not d.bridge.memory("general", note.memory_id)["ok"]

    def choose(_name):
        if personal:
            d.control.set_personal_enabled(False)
        else:
            d.control.archive_space(space.space_id)
        return str(d.output)

    d.context.dialogs.ask_save_file.side_effect = choose
    result = d.bridge.export_memories([space.space_id])
    assert not result["ok"] and not d.output.exists()
    for response in (d.bridge.memory(space.space_id, note.memory_id),
                     d.bridge.memories(space.space_id, "", "changed", False, True),
                     d.bridge.copy_context([space.space_id])):
        assert not response["ok"] and note.content not in str(response)
    d.context.clipboard.assert_not_called()
    assert d.app.scope == before


@pytest.mark.parametrize("clipboard", [False, True])
def test_authorization_change_after_formatting_discards_the_entire_output(active, monkeypatch, clipboard):
    d = active
    module, name = (context_copy, "build_copy_text") if clipboard else (exporter, "build_export")
    original = getattr(module, name)
    formatted = []

    def invalidate(*args, **kwargs):
        result = original(*args, **kwargs)
        formatted.append(result.text)
        if len(formatted) == 1:
            d.control.flag_wrong(d.b.memory_id, d.b.revision_id, project=d.app.scope.project,
                                 namespace=d.app.scope.namespace)
        return result

    monkeypatch.setattr(module, name, invalidate)
    response = (d.bridge.copy_context if clipboard else d.bridge.export_memories)(["general"])
    assert formatted and d.b.content in formatted[0]
    assert not response["ok"] and d.b.content not in str(response)
    d.context.clipboard.assert_not_called()
    assert not d.output.exists()


def test_failed_flag_read_cannot_turn_unverified_recall_into_a_clean_result(active, monkeypatch):
    d = active
    monkeypatch.setattr(d.control, "open_flags", Mock(side_effect=RuntimeError("Unavailable")))
    for result in (d.bridge.spaces(), d.bridge.memories("general"), d.bridge.copy_context(["general"]),
                   d.bridge.export_memories(["general"])):
        assert not result["ok"] and d.b.content not in str(result)
    assert not d.output.exists()
    d.context.clipboard.assert_not_called()


def test_stale_destination_revision_does_not_reconnect_a_source_on_the_next_read(active):
    d = active
    assert [r["id"] for r in rows(d.bridge, "cedar")] == [d.b.memory_id]
    revised = d.app.revise(d.b, title="Updated crossing", content="Pine replacement", source_ref="synthetic")
    assert rows(d.bridge, "cedar") == []
    assert status_by_id(d)[d.a.memory_id] == "suspended"
    direct, = rows(d.bridge, "pine")
    assert direct["id"] == revised.memory_id and direct["summary"] == revised.content
    previous = d.bridge.memory("general", d.b.memory_id)["versions"][1]
    assert previous["status"] == "historical" and not previous["current"] and not previous["latest"]
