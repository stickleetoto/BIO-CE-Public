# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

import json

import pytest

from bio_ce.handoff_items import record_decision, record_failure
from bio_ce.project_state import Evidence, InvalidState, ProjectState, Task

REF = Evidence("blue", "mem_12345678", "rev_" + "a" * 64)
WHEN = "2026-12-01T00:00:00Z"
BASE = ProjectState("blue", (Task("t1", "자료 정리", "active"),), ())
STATE = record_failure(record_decision(BASE, "storage", REF, author="host", observed=WHEN),
                       "attempt", "First plan failed.", author="host", observed=WHEN)


def test_state_bytes_round_trip_preserves_sources_and_order():
    from bio_ce.handoff_payload import decode_state

    copy = decode_state(STATE.encode())
    assert copy == STATE and copy is not STATE and copy.encode() == STATE.encode()
    assert copy.sources == (REF,)


@pytest.mark.parametrize("bad", [
    b"", b" " * 32769, b"bad utf8: \xff", b"null", b"[]", b'{"version":NaN}',
    STATE.encode().replace(b'"version":1', b'"version":true'),
    STATE.encode().replace(b'"version":1', b'"version":1,"version":1'),
    STATE.encode().replace(b'"version":1', b'"version":2'),
    STATE.encode().replace(b'"version":1', b'"version":1,"approved":true'),
    STATE.encode().replace(b'"author":"host"', b'"author":false'),
    STATE.encode().replace(b'"space":"blue"', b'"space":null'),
    STATE.encode().replace(b'"revision_id"', b'"payload"'),
    STATE.encode().replace(b"First plan failed.", b"\\ud800"),
    STATE.encode().replace(b'"tasks":[', b'"tasks":[null,'),
    json.dumps(json.loads(STATE.encode()), indent=1).encode(),
    bytearray(STATE.encode()), "not bytes", b"[" * 3000 + b"]" * 3000,
], ids=[f"invalid-{i}" for i in range(19)])
def test_parse_does_not_accept_mutable_ambiguous_or_rewritten_state_bytes(bad):
    from bio_ce.handoff_payload import decode_state

    with pytest.raises(InvalidState) as exc:
        decode_state(bad)
    assert "First plan" not in str(exc.value)
