# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A complete replacement may intentionally contain no items."""

from dataclasses import replace

from bio_ce.handoff_flow import Outcome
from bio_ce.project_state import ProjectState
from bio_ce.state_drafts import Decision

from .test_handoff_flow import BIND, Desk


def test_explicitly_approving_an_empty_state_replaces_a_filtered_revision():
    ui = Desk()
    ui.access.view = replace(ui.access.view, revision="hidden", filtered=True)
    proposed = ProjectState(BIND.space, (), ())
    ticket = ui.flow.submit(BIND, "hidden", proposed)
    page = ui.flow.show(ticket)
    assert "전체 상태를 교체" in page.plain_text()
    ui.user.answer = Decision.APPROVE
    assert ui.flow.decide(page) is Outcome.APPROVED
    approval = ui.flow.claim(ticket, BIND)
    assert approval.base_revision == "hidden" and approval.payload == proposed.encode()
    ui.empty()
