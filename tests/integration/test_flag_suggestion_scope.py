# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Mark suggestions are conversation guidance only. No durable commands, approvals or text."""

import pytest

from .test_live_flag_permissions import BODY, MID, RESOLVE, TITLE, USER, live  # noqa: F401
from .test_managed_recall import call


@pytest.mark.parametrize("outcome", ["kept", "fixed", "retract"])
@pytest.mark.parametrize("stale", [False, True])
def test_suggestion_is_typed_bound_to_the_present_edition_and_non_executable(live, outcome, stale):
    scope = live.general.curated
    first = live.store.add(scope, memory_id=MID, title=TITLE, content=BODY, source=USER)
    live.control.flag_wrong(MID, first.revision_id, project=scope.project, namespace=scope.namespace)
    now = live.store.revise(scope, MID, title="Current", content="Synthetic wording.",
                            expected_revision_id=first.revision_id, source=USER)
    args = dict(memory_id=MID, outcome=outcome, reason="qxsuggestionreason",
                expected_revision_id=first.revision_id if stale else now.revision_id)
    if outcome == "fixed":
        args.update(title="Proposal", content="Tell me on Tuesdays qxproposedwording.",
                    confidence="high", evidence="user_confirmed")
    before = live.control.open_flags()
    activity = live.control.recent_activity()
    prior = live.store.revisions_of([MID])
    answer = call(live.viewer, RESOLVE, **args)
    assert call(live.viewer, RESOLVE, **args) == answer
    assert all(word not in str(answer) for word in ("qxsuggestionreason", "qxproposedwording", BODY))
    if stale:
        assert answer["status"] == "review_changed" and "proposal" not in answer
        assert now.revision_id not in str(answer)
    else:
        assert answer["status"] == "user_action_required"
        assert answer["proposal"] == {"action": outcome, "revision_id": now.revision_id,
                                      "flagged_revision_id": first.revision_id, "stored": False, "applied": False}
        assert "BIO CE" in answer["next_step"] and "Memories" in answer["next_step"]
    assert live.control.open_flags() == before and live.control.recent_activity() == activity
    assert live.store.revisions_of([MID]) == prior
