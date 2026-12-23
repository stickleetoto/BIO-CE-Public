# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Only the authenticated desktop decision may include a digest of the reviewed evidence."""

from dataclasses import replace
import json

import pytest

from bio_ce.handoff_wire import Reply, WireError
from .test_handoff_wire import approved, request, round_trip


def test_evidence_receipt_is_bound_to_an_approval_and_never_echoed_in_a_poll():
    frames = []
    answer = replace(approved(), evidence_digest="a" * 64)
    assert round_trip(request("POLL"), answer, frames, []) == answer
    assert json.loads(frames[-1])["evidence_digest"] == "a" * 64
    assert all("evidence_digest" not in json.loads(frame) for frame in frames[:-1])


@pytest.mark.parametrize("status,digest", [("REFUSED", "1" * 64), ("PENDING", "2" * 64),
                                           ("APPROVED", "g" * 64), ("APPROVED", "3" * 63)])
def test_no_evidence_receipt_on_refusal_or_malformed_digest(status, digest):
    output = approved() if status == "APPROVED" else Reply(status)
    with pytest.raises(WireError):
        round_trip(request("POLL"), replace(output, evidence_digest=digest), [], [])
