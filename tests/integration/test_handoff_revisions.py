# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Keep exact internal revision references distinct from host input and attribution."""

import json

from bio_ce.project_handoff import checked_state, valid_proposal
from bio_ce.project_state import ProjectState, Task


def test_an_issued_revision_survives_read_and_resubmission_without_relaxing_authors():
    state = ProjectState("general", (Task("check", "Inspect", "active"),), ())
    revision = "s" + "0123456789abcdef" * 2 + "-1-0"
    envelope = {"revision": revision, "author": "codex", "updated_at": "2026-12-10T08:00:00Z",
                "days_ago": 0, "payload": json.loads(state.encode())}
    assert checked_state(envelope, state.space) == envelope
    assert valid_proposal(state.encode().decode(), state.space, revision)
    assert checked_state(dict(envelope, author=revision), state.space) is None
    assert not valid_proposal(state.encode().decode(), state.space, revision + "bad")
