# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Legacy erase evidence gates both desktop re-entry and a running maintenance pass."""

import pytest

from bio_ce import project_entry
from bio_ce.control_store import CURATION_DISCARDED, ControlStoreError
from bio_ce.inbox import finish_pending_cleanups
from tests.integration.test_old_pair_erasure import blocked, intents, old_steps, pair, restored, setting


def _search_rows(p):
    return tuple(tuple(row) for row in p.store._connection.execute(
        "SELECT * FROM memory_fts WHERE memory_id=? ORDER BY rowid", (p.target.memory_id,)))


@pytest.mark.parametrize("before", [True, False], ids=["open-at-cutover", "marked-later"])
def test_live_cleanup_cannot_erase_while_the_legacy_marker_is_unresolved(tmp_path, before):
    with pair(tmp_path, before=before) as p:
        old_steps(p, "intent")
        evidence = setting(p.control), intents(p.control), _search_rows(p)
        assert evidence[1] and evidence[2]
        # A second desktop was already running when the old client stopped.
        # Its maintenance pass must refuse before committing the memory delete.
        with pytest.raises(ControlStoreError):
            finish_pending_cleanups(p.store, p.control)
        assert (setting(p.control), intents(p.control), _search_rows(p)) == evidence
        assert p.store.read(p.scope, p.target.memory_id) == p.target
        assert p.store.read(p.scope, p.survivor.memory_id) == p.survivor
        with pytest.raises(ControlStoreError):
            project_entry.resume_moves(p.control, p.store)
        blocked(p.control)


@pytest.mark.parametrize("before", [True, False], ids=["open-at-cutover", "marked-later"])
def test_remaining_search_text_blocks_legacy_erase_acknowledgement(tmp_path, before):
    with pair(tmp_path, before=before) as p:
        old_steps(p, "intent")
        # Model a damaged synthetic store. An intact erase removes all three
        # sets of rows in one transaction, including the FTS copy of the text.
        key = p.target.memory_id
        with p.store.together():
            db = p.store._connection
            assert db.execute("DELETE FROM revisions WHERE memory_id=?", (key,)).rowcount == 1
            assert db.execute("DELETE FROM memories WHERE memory_id=?", (key,)).rowcount == 1
        evidence = setting(p.control), intents(p.control), _search_rows(p)
        assert p.target.content in evidence[2][0]
        for _ in range(2):
            with pytest.raises(ControlStoreError):
                project_entry.resume_moves(p.control, p.store)
            assert (setting(p.control), intents(p.control), _search_rows(p)) == evidence
            blocked(p.control)


def test_committed_legacy_erase_can_finish_cleanup_after_desktop_verification(tmp_path):
    with pair(tmp_path, before=True) as p:
        old_steps(p, "erased")
        assert not _search_rows(p)
        restored(p, p.control, p.store)
        assert finish_pending_cleanups(p.store, p.control) == 1
        item, = p.control.curation_items(statuses=(CURATION_DISCARDED,))
        assert item["memory_ids"] == [p.target.memory_id]
        assert finish_pending_cleanups(p.store, p.control) == 0
        restored(p, p.control, p.store)
