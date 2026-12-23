# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Exercise desktop service calls with isolated stores. No GUI or personal profile."""

from contextlib import closing
import sqlite3

import pytest

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.desktop import DesktopMemoryService
from bio_ce.storage.project_schema import ensure_schema


@pytest.mark.parametrize("failure", ["second_move", "second_history", "flag_read", "none"])
def test_desktop_move_keeps_scope_and_history_together(tmp_path, monkeypatch, failure):
    path = tmp_path / "synthetic" / "memories.sqlite3"
    with closing(DesktopMemoryService(path)) as app, ControlStore(control_database_for(path)) as control:
        ensure_schema(app._store, initialize=True)
        with control.held_write():
            control.install_flag_cutover()
        source = control.space("general")
        target = control.create_space("Atlas")
        entries = [app.add(title=f"Member {n}", content=f"Separate text for item {n}.", source_ref="fixture")
                   for n in range(2)]
        ids = [row.memory_id for row in entries]
        calls = 0

        if failure != "none":
            obj, attribute = {"second_move": (app._store, "move"),
                              "second_history": (control, "record_space_move"),
                              "flag_read": (control, "open_flags")}[failure]
            original = getattr(obj, attribute)

            def interrupted(*args, **kwargs):
                nonlocal calls
                calls += 1
                if calls == (1 if failure == "flag_read" else 2):
                    raise sqlite3.OperationalError("synthetic interruption")
                return original(*args, **kwargs)

            monkeypatch.setattr(obj, attribute, interrupted)
            with pytest.raises(sqlite3.Error, match="synthetic interruption"):
                app.move_to_space(control, ids, source, target)
            assert calls == (1 if failure == "flag_read" else 2)
        else:
            result = app.move_to_space(control, ids, source, target)
            assert len(result["moved"]) == 2
        expected = target.curated if failure == "none" else source.curated
        for row in entries:
            assert app._store.read(expected, row.memory_id).revision_id == row.revision_id
            assert len(control.space_moves_of(row.memory_id)) == int(failure == "none")
        assert app._store._connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
