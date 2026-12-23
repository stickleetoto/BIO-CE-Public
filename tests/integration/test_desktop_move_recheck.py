# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A desktop move must still have two active endpoints after backup and candidate search."""

from contextlib import closing

import pytest

from bio_ce import space_moves
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.desktop import AppDataPaths, DesktopMemoryService
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from bio_ce.webview.bridge import Bridge, Context
from tests.integration.test_webview_bridge import FakeDialogs


@pytest.mark.parametrize("personal,change", [
    (None, "source"), (None, "target"),
    ("source", "disable"), ("target", "disable"),
    (None, "none"), ("source", "none"), ("target", "none"), (None, "unrelated"),
])
def test_desktop_rechecks_both_spaces_before_moving(tmp_path, monkeypatch, personal, change):
    paths = AppDataPaths.under(tmp_path / "synthetic")
    path = paths.user_database
    control_path = control_database_for(path)
    with closing(DesktopMemoryService(path)) as app, ControlStore(control_path) as control:
        if personal:
            control.set_personal_enabled(True)
        source = control.personal_space() if personal == "source" else control.create_space("Source")
        target = control.personal_space() if personal == "target" else control.create_space("Target")
        other = control.create_space("Independent")
        app.use_space(source.curated)
        row = app.add(title="Synthetic item", content="An isolated example.", source_ref="fixture")
        bridge = Bridge(Context(paths=paths, dialogs=FakeDialogs(), service=app, control=control))
        prepared = space_moves.prepare_move
        observed = []

        def interleave(*args, **kwargs):
            lookup = prepared(*args, **kwargs)
            if not observed:
                with ControlStore(control_path) as peer:
                    if change == "disable":
                        peer.set_personal_enabled(False)
                    elif change != "none":
                        endpoint = {"source": source, "target": target, "unrelated": other}[change]
                        peer.archive_space(endpoint.space_id)
                observed.append(change)
            return lookup

        monkeypatch.setattr(space_moves, "prepare_move", interleave)
        answer = bridge.move(source.space_id, row.memory_id, target.space_id)
        assert observed == [change]
        assert not control._connection.in_transaction and not app._store._connection.in_transaction

    # The bridge can fail looking up the target name *after* the underlying move.
    # Check both files independently even when the UI has already reported an error.
    allowed = change in ("none", "unrelated")
    with SQLiteMemoryStore(path, read_only=True) as store, ControlStore(control_path, read_only=True) as control:
        scope = (target if allowed else source).curated
        assert store.location(row.memory_id) == (scope.project, scope.namespace)
        assert store.read(scope, row.memory_id).revision_id == row.revision_id
        assert len(control.space_moves_of(row.memory_id)) == int(allowed)
        count = control._connection.execute(
            "SELECT COUNT(*) FROM audit_log WHERE action='space-move' AND outcome='moved'").fetchone()[0]
        assert count == int(allowed)
    assert answer["ok"] is allowed
    if allowed:
        assert answer["result"]["moved"] == 1
