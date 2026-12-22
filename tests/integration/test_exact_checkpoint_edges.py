# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Checkpoint timing at the release of the read snapshot and acquisition of the writer locks."""

from contextlib import contextmanager

import pytest

from bio_ce import exact_candidates, narrow_exact
from bio_ce.auto_memory import AutoMemoryWriter
from bio_ce.control_store import ControlStore, MODE_AUTO_MEMORY, control_database_for
from bio_ce.core.models import SourceProvenance
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


@pytest.mark.parametrize("route", ["exact", "narrow_exact"])
@pytest.mark.parametrize("edge", ["reader_exit", "writer_entry"])
def test_checkpoint_at_transaction_boundary_preserves_lookup(tmp_path, monkeypatch, route, edge):
    path = tmp_path / "memories.sqlite3"
    with SQLiteMemoryStore(path) as peer, ControlStore(control_database_for(path)) as control:
        grant, _ = control.create_grant("claude", mode=MODE_AUTO_MEMORY)
        dst = control.space("general").curated
        writer = AutoMemoryWriter(path, control, scope=dst, connection_id=grant.connection_id,
                                  candidate_route=route)
        module = exact_candidates if route == "exact" else narrow_exact
        collect = module.collect
        held = control.held_write
        original = peer.add(dst, title="Release", content="The user prefers weekly release notes.",
                            source=SourceProvenance("fixture", "synthetic:checkpoint-edge"))
        checked = False
        attempts = 0

        def checkpoint():
            nonlocal checked
            if not checked:
                assert not control._held
                assert peer.checkpoint(wait=False)
                checked = True

        @contextmanager
        def before_lock():
            if edge == "writer_entry":
                checkpoint()
            with held():
                yield

        def observe(store, *args):
            nonlocal attempts
            attempts += 1
            read = store._read_transaction

            @contextmanager
            def after_read():
                with read():
                    yield
                if edge == "reader_exit":
                    checkpoint()

            with monkeypatch.context() as patch:
                patch.setattr(store, "_read_transaction", after_read)
                return collect(store, *args)

        monkeypatch.setattr(control, "held_write", before_lock)
        monkeypatch.setattr(module, "collect", observe)
        result = writer.create(title=original.title, content=original.content, category="preference",
                               confidence="high", evidence="user_stated")
        assert checked
        assert result["status"] == "already_exists" and result["memory_id"] == original.memory_id
        assert peer.count_current(dst) == 1
        assert attempts == 1
