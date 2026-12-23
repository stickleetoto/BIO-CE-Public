# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""An unrelated concurrent decision may suppress match details, not reverse a completed write."""

import pytest

from bio_ce.storage.managed_recall import ReadFence
from tests.integration.test_live_flag_permissions import BODY, TITLE, live  # noqa: F401
from tests.integration.test_managed_recall import USER, call


@pytest.mark.parametrize("exact", [False, True], ids=["similar", "duplicate"])
def test_peer_commits_between_primary_outcome_and_optional_notice(live, monkeypatch, exact):
    live.control.set_connection_settings(live.viewer_id, all_projects=True)
    row = live.store.add(live.project.curated, title=TITLE, content=BODY, source=USER)
    original = ReadFence.matching_notices
    fired = []

    def race(self, result, *args):
        if not fired:
            fired.append(True)
            live.control.record(host="codex", connection_id=live.viewer_id, action="create", outcome="refused")
        return original(self, result, *args)

    monkeypatch.setattr(ReadFence, "matching_notices", race)
    content = BODY if exact else BODY + " Weekly."
    answer = call(live.viewer, "bio_memory_create", space="General", title=TITLE, content=content,
                  category="preference", confidence="high", evidence="user_stated")
    assert fired == [True]
    assert answer["status"] == ("already_exists" if exact else "created")
    assert live.store.count_current(live.general.curated) == (0 if exact else 1)
    assert "similar" not in answer and "existing_space" not in answer
    assert all(value not in repr(answer) for value in (row.memory_id, row.revision_id, TITLE, BODY))
    if not exact:
        assert live.store.read(live.general.curated, answer["memory_id"]).revision_id == answer["revision_id"]
