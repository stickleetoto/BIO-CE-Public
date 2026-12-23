# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A pair of in-memory byte queues. No OS handles, storage, credentials or approval UI."""

from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
import json
from queue import Queue

import pytest

from bio_ce.project_state import Item, ProjectState, Task
from bio_ce.state_drafts import Binding

BIND = Binding("1"*32, "2"*32, "space_ba0987654321", "conn_" + "a"*16, "3"*32, "4"*32, "5"*32, 7)
BASE = "s" + "d"*32 + "-1-0"
ORIGINAL = ProjectState(BIND.space, (Task("t", "검토용 원문", "active"),), ()).encode()
EDITED = ProjectState(BIND.space, (Task("t", "확인된 변경", "active"),), ()).encode()


def request(kind="SUBMIT", **fields):
    from bio_ce.handoff_wire import Request

    message = Request(kind=kind, request_id="6"*32, sequence=1 if kind == "SUBMIT" else 2,
                      binding=BIND, deadline_ms=901000, base_revision=BASE,
                      original_digest=sha256(ORIGINAL).hexdigest(), payload=ORIGINAL if kind == "SUBMIT" else None)
    return replace(message, **fields)


def approved():
    from bio_ce.handoff_wire import Reply

    return Reply("APPROVED", payload=EDITED, generation=0, approver=BIND.principal, decision_id="7"*32)


def canonical(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


class MemoryEnd:
    def __init__(self, inbox, outbox, frames, change):
        self.inbox, self.outbox, self.frames, self.change = inbox, outbox, frames, change

    def send(self, raw):
        self.frames.append(raw)
        self.outbox.put(self.change(len(self.frames), raw))

    def receive(self):
        raw = self.inbox.get(timeout=3)
        if raw is None:
            raise OSError("synthetic private disconnect")
        return raw


def round_trip(message, answer, frames, dispatched, change=lambda n, raw: raw, clock=lambda: 1000):
    from bio_ce.handoff_wire import exchange, serve_once

    incoming, outgoing = Queue(), Queue()
    client = MemoryEnd(outgoing, incoming, frames, change)
    server = MemoryEnd(incoming, outgoing, frames, change)

    def respond():
        try:
            serve_once(server, lambda received: dispatched.append(received) or answer, clock_ms=clock)
        finally:
            outgoing.put(None)

    with ThreadPoolExecutor(max_workers=1) as worker:
        done = worker.submit(respond)
        try:
            result = exchange(client, message, clock_ms=clock)
        finally:
            incoming.put(None)
            done.result(timeout=5)
    return result


@pytest.mark.parametrize("kind,status,result", [
    ("SUBMIT", "PENDING", None), ("SUBMIT", "UNAVAILABLE", None),
    ("POLL", "PENDING", None), ("POLL", "APPROVED", None), ("POLL", "REFUSED", None),
    ("POLL", "UNAVAILABLE", None), ("CANCEL", "ACK", None),
    *(("RESULT", "ACK", outcome) for outcome in ("SAVED", "UNCHANGED", "UNKNOWN", "UNAVAILABLE")),
])
def test_one_handshake_and_exactly_one_bound_exchange(kind, status, result):
    from bio_ce.handoff_wire import Reply

    message = request(kind, result=result)
    answer = approved() if status == "APPROVED" else Reply(status)
    frames, dispatched = [], []
    assert round_trip(message, answer, frames, dispatched) == answer
    assert dispatched == [message] and len(frames) == 4
    assert all(type(frame) is bytes and 0 < len(frame) <= 65536
               and frame == canonical(json.loads(frame)) for frame in frames)
    hello, ready, operation, response = map(json.loads, frames)
    assert [hello["kind"], ready["kind"], operation["kind"]] == ["HELLO", "READY", kind]
    assert hello["client_nonce"] == ready["client_nonce"] != ready["server_nonce"]
    for frame in frames[:2]:
        assert all(value not in frame for value in (BIND.connection.encode(), BIND.repository.encode(),
                                                     BIND.space.encode(), BASE.encode(), b64encode(ORIGINAL)))
    assert operation.get("payload") == (b64encode(ORIGINAL).decode() if kind == "SUBMIT" else None)
    assert response.get("payload") == (b64encode(EDITED).decode() if status == "APPROVED" else None)
    assert "검토용" not in repr(message) and "확인된" not in repr(answer)


def test_each_reconnection_has_two_fresh_challenges_and_old_reply_is_not_accepted():
    from bio_ce.handoff_wire import Reply, WireError

    first, second = [], []
    round_trip(request(), Reply("PENDING"), first, [])
    with pytest.raises(WireError):
        round_trip(request(), Reply("PENDING"), second, [], lambda n, raw: first[3] if n == 4 else raw)
    for key in ("client_nonce", "server_nonce"):
        assert json.loads(first[1])[key] != json.loads(second[1])[key]


@pytest.mark.parametrize("frame,field,value", [
    (1, "major", 2), (1, "minor", True), (1, "role", "gui"), (2, "role", "mcp"),
    (2, "client_nonce", "f"*32), (2, "server_nonce", "not-a-challenge"),
    (3, "sequence", 2), (3, "deadline_ms", 900000), (3, "request_id", "8"*32),
    (3, "original_digest", "9"*64), (3, "kind", "APPROVE"), (3, "approved", True),
    (3, "token", "synthetic private value"), (3, "path", "C:/synthetic/private"),
    (3, "payload", b64encode(ORIGINAL).decode() + "="),
    (4, "sequence", 3), (4, "request_id", "e"*32), (4, "deadline_ms", 900000),
    (4, "base_revision", None), (4, "original_digest", "1"*64),
])
def test_handshake_and_operation_substitution_fail_closed(frame, field, value):
    from bio_ce.handoff_wire import Reply, WireError

    def change(n, raw):
        return canonical({**json.loads(raw), field: value}) if n == frame else raw

    frames, dispatched = [], []
    with pytest.raises(WireError) as caught:
        round_trip(request(), Reply("PENDING"), frames, dispatched, change)
    assert "private" not in str(caught.value)
    if frame < 3:
        assert len(frames) <= 2
    if frame <= 3:
        assert not dispatched


@pytest.mark.parametrize("field,value", [
    ("principal", "a"*32), ("session", "b"*32), ("app", "c"*32), ("server", "d"*32),
    ("repository", "e"*32), ("connection", "conn_" + "b"*16), ("space", "general"), ("permission_epoch", 8),
])
def test_reply_must_match_the_original_binding(field, value):
    from bio_ce.handoff_wire import WireError

    def change(n, raw):
        if n != 4:
            return raw
        data = json.loads(raw)
        data["binding"][field] = value
        return canonical(data)

    with pytest.raises(WireError):
        round_trip(request("POLL"), approved(), [], [], change)


@pytest.mark.parametrize("corrupt", [
    lambda raw: b"", lambda raw: b"x"*65537, lambda raw: b"\xff", lambda raw: raw + b" ",
    lambda raw: b"\xef\xbb\xbf" + raw, lambda raw: b'{"major":1,' + raw[1:],
    lambda raw: b"[]", lambda raw: b'{"sequence":NaN}', lambda raw: b"["*2000 + b"]"*2000,
])
def test_invalid_json_never_reaches_dispatch(corrupt):
    from bio_ce.handoff_wire import Reply, WireError

    seen = []
    with pytest.raises(WireError):
        round_trip(request(), Reply("PENDING"), [], seen, lambda n, raw: corrupt(raw) if n == 3 else raw)
    assert not seen


@pytest.mark.parametrize("fields", [
    {"sequence": True}, {"sequence": 0}, {"request_id": "A"*32}, {"request_id": "f"*31},
    {"deadline_ms": 1000}, {"deadline_ms": 901001}, {"deadline_ms": 2000.0},
    {"base_revision": "../other"}, {"base_revision": "s" + "1"*32 + "-9-0"},
    {"binding": replace(BIND, repository="C:/private")}, {"binding": replace(BIND, principal="user")},
    {"binding": replace(BIND, connection="access-token")}, {"binding": replace(BIND, permission_epoch=True)},
    {"binding": replace(BIND, connection="conn_" + "a"*32)},
    {"payload": ORIGINAL + b" "}, {"payload": b"x"*32769}, {"payload": None},
    {"result": "SAVED"}, {"kind": "POLL"}, {"kind": "RESULT", "payload": None, "result": "APPROVED"},
])
def test_invalid_local_request_cannot_release_an_operation(fields):
    from bio_ce.handoff_wire import Reply, WireError

    frames = []
    with pytest.raises(WireError):
        round_trip(replace(request(), **fields), Reply("PENDING"), frames, [])
    assert len(frames) <= 2


@pytest.mark.parametrize("kind,status", [("SUBMIT", "APPROVED"), ("SUBMIT", "ACK"),
                                         ("CANCEL", "PENDING"), ("POLL", "ACK"), ("RESULT", "PENDING")])
def test_wrong_response_kind_is_not_a_decision(kind, status):
    from bio_ce.handoff_wire import Reply, WireError

    message = request(kind, result="UNKNOWN" if kind == "RESULT" else None)
    with pytest.raises(WireError):
        round_trip(message, approved() if status == "APPROVED" else Reply(status), [], [])


@pytest.mark.parametrize("fields", [
    {"generation": True}, {"generation": -1}, {"approver": "f"*32}, {"decision_id": None},
    {"decision_id": "not-a-nonce"}, {"payload": ORIGINAL.replace(BIND.space.encode(), b"general")},
    {"payload": EDITED + b" "}, {"status": "REFUSED"},
])
def test_only_a_complete_bound_decision_can_leave_the_server(fields):
    from bio_ce.handoff_wire import WireError

    frames = []
    with pytest.raises(WireError):
        round_trip(request("POLL"), replace(approved(), **fields), frames, [])
    assert len(frames) == 3


def test_approved_payload_must_match_its_final_digest():
    from bio_ce.handoff_wire import WireError

    def change(n, raw):
        return canonical({**json.loads(raw), "payload": b64encode(ORIGINAL).decode()}) if n == 4 else raw

    with pytest.raises(WireError):
        round_trip(request("POLL"), approved(), [], [], change)


def test_expiry_between_ready_and_submit_is_not_extended_by_reconnection():
    from bio_ce.handoff_wire import Reply, WireError

    frames, dispatched = [], []
    with pytest.raises(WireError):
        round_trip(request(), Reply("PENDING"), frames, dispatched,
                   clock=lambda: 901000 if len(frames) >= 2 else 1000)
    assert len(frames) == 2 and not dispatched


def test_next_request_requires_the_same_origin_snapshot_and_strict_sequence():
    from bio_ce.handoff_wire import WireError, validate_next

    first, second = request(), request("POLL")
    assert validate_next(None, first) is None
    assert validate_next(first, second) is None
    assert validate_next(second, replace(second, sequence=3)) is None
    for invalid in (first, replace(second, sequence=4), replace(second, binding=replace(BIND, app="8"*32)),
                    replace(second, deadline_ms=900999), replace(second, base_revision=None),
                    replace(second, original_digest="f"*64), replace(second, request_id="7"*32)):
        with pytest.raises(WireError):
            validate_next(first, invalid)
    with pytest.raises(WireError):
        validate_next(None, second)
    with pytest.raises(WireError):
        validate_next(request("CANCEL"), replace(second, sequence=3))


def test_a_large_canonical_state_fits_once_without_double_encoding():
    from bio_ce.handoff_wire import Reply

    items = tuple(Item(f"i{i}", "next", "proposal", "host", "2026-12-01T00:00:00Z", "a "*250)
                  for i in range(48))
    data = ProjectState(BIND.space, (), items).encode()
    assert 30000 < len(data) <= 32768
    frames = []
    message = request(payload=data, original_digest=sha256(data).hexdigest(), base_revision=None)
    assert round_trip(message, Reply("PENDING"), frames, []) == Reply("PENDING")
    assert frames[2].count(b64encode(data)) == 1
