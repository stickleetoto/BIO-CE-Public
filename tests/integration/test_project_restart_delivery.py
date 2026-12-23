# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Restart is a fresh review after owner withdrawal. Never inject a retired base into normal recall."""
from dataclasses import replace

import pytest

from bio_ce.handoff_review import project_page
from bio_ce.state_drafts import DraftQueue, Unavailable, View
from bio_ce.storage.state_ledger import StateLedger
from tests.integration.test_project_session import project  # noqa: F401
from tests.integration.test_stored_policy_split import append, lookup


def test_only_explicit_writer_can_obtain_the_exact_withdrawal_for_a_new_review(project):
    p = project
    original = append(p, p.state)
    with p.store.together():
        base = StateLedger(p.store, p.sid).withdraw(original)
    assert p.read() is None
    assert lookup(p, p.other.connection_id, p.secret) == {"status": "unavailable"}
    assert lookup(p, p.cid, p.token) == {"status": "withdrawn", "revision": base}


def test_restart_review_shows_the_distinct_reason_and_rejects_a_switched_base(project):
    p = project
    revision = "s" + "1" * 32 + "-0-0"
    active = [View(p.binding, revision, None, frozenset(), filtered=True, withdrawn=True)]
    queue = DraftQueue(lambda _: active[0], lambda *_: pytest.fail("no approval"))
    try:
        handle = queue.propose(p.binding, p.state)
        review = queue.review(handle)
        page = project_page(review, None, review.deadline)
        assert "withdrawn" in page.plain_text().lower() and "철회" in page.plain_text()
        assert page.before is None and page.base_revision == revision
        active[0] = replace(active[0], withdrawn=False)
        with pytest.raises(Unavailable):
            queue.review(handle)
    finally:
        queue.close()
