# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""One volatile handoff exchange over an already authenticated, pinned channel.

The owner retains the prior request, checks validate_next before acting, enforces
authorization and consumes the decision once. This module grants no authority.
"""

from __future__ import annotations

from base64 import b64decode, b64encode
from collections.abc import Callable
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import re
from secrets import token_hex
from time import monotonic_ns
from typing import TYPE_CHECKING

from bio_ce.handoff_payload import decode_state
from bio_ce.state_drafts import Binding

if TYPE_CHECKING:
    from bio_ce.handoff_pipe import Channel


class WireError(Exception):
    def __init__(self):
        super().__init__("Handoff exchange unavailable.")


@dataclass(frozen=True, slots=True, repr=False)
class Request:
    kind: str
    request_id: str
    sequence: int
    binding: Binding
    deadline_ms: int
    base_revision: str | None
    original_digest: str
    payload: bytes | None = None
    result: str | None = None


@dataclass(frozen=True, slots=True, repr=False)
class Reply:
    status: str
    payload: bytes | None = None
    generation: int | None = None
    approver: str | None = None
    decision_id: str | None = None
    evidence_digest: str | None = None


_RESPONSES = {"SUBMIT": ("PENDING", "UNAVAILABLE"), "POLL": ("PENDING", "APPROVED", "REFUSED", "UNAVAILABLE"),
              "RESULT": ("ACK",), "CANCEL": ("ACK",)}
_RESULTS = ("SAVED", "UNCHANGED", "UNKNOWN", "UNAVAILABLE")


def _ms() -> int:
    return monotonic_ns() // 1_000_000


def _require(condition: bool) -> None:
    if not condition:
        raise WireError()


def _integer(value: object, minimum: int = 0) -> bool:
    return type(value) is int and minimum <= value <= 2**63 - 1


def _hex(value: object, size: int = 32) -> bool:
    return type(value) is str and len(value) == size and re.fullmatch("[0-9a-f]+", value) is not None


def _check_request(req: Request) -> None:
    _require(type(req) is Request and type(req.kind) is str and req.kind in _RESPONSES)
    _require(_hex(req.request_id) and _integer(req.sequence, 1) and _integer(req.deadline_ms, 1))
    _require(req.kind == "SUBMIT" or req.sequence > 1)
    b = req.binding
    _require(type(b) is Binding and _integer(b.permission_epoch))
    _require(all(_hex(x) for x in (b.principal, b.repository, b.session, b.server, b.app)))
    _require(type(b.connection) is str and re.fullmatch(r"conn_[0-9a-f]{16}", b.connection) is not None)
    _require(type(b.space) is str and re.fullmatch(r"general|space_[0-9a-f]{12}", b.space) is not None)
    if req.base_revision is not None:
        _require(type(req.base_revision) is str and re.fullmatch(
            r"s[0-9a-f]{32}-[0-8]-(?:[0-9]|[1-3][0-9]|4[0-8])", req.base_revision) is not None)
    _require(_hex(req.original_digest, 64))
    if req.kind == "SUBMIT":
        _require(decode_state(req.payload).space == b.space and sha256(req.payload).hexdigest() == req.original_digest)
    else:
        _require(req.payload is None)
    if req.kind == "RESULT":
        _require(type(req.result) is str and req.result in _RESULTS)
    else:
        _require(req.result is None)


def validate_next(previous: Request | None, request: Request) -> None:
    """Pure continuity check. An identical repeat submission can only be acknowledged as pending."""
    try:
        _check_request(request)
        if previous is None:
            _require(request.kind == "SUBMIT" and request.sequence == 1)
        else:
            _check_request(previous)
            _require(previous.kind in ("SUBMIT", "POLL") and request.sequence == previous.sequence + 1)
            _require(request.request_id == previous.request_id and request.binding == previous.binding
                     and request.deadline_ms == previous.deadline_ms and request.base_revision == previous.base_revision
                     and request.original_digest == previous.original_digest)
        return
    except Exception:
        pass
    raise WireError()


def _encode(data: dict) -> bytes:
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
    _require(0 < len(raw) <= 65536)
    return raw


def _receive(channel: Channel) -> dict:
    raw = channel.receive()
    _require(type(raw) is bytes and 0 < len(raw) <= 65536)
    obj = json.loads(raw.decode("utf-8"))
    # Re-encoding rejects duplicate keys at every depth and alternative spellings.
    _require(type(obj) is dict and _encode(obj) == raw)
    return obj


def _same(data: dict, expected: dict) -> None:
    # Native dictionary equality would accept True == 1.
    _require(_encode(data) == _encode(expected))


def _payload(frame: dict) -> bytes | None:
    if "payload" not in frame:
        return None
    text = frame["payload"]
    _require(type(text) is str and 0 < len(text) <= 43692)
    data = b64decode(text, validate=True)
    _require(0 < len(data) <= 32768 and b64encode(data).decode("ascii") == text)
    return data


def _hello(request_id: str, sequence: int, deadline: int, nonce: str) -> dict:
    _require(_hex(request_id) and _integer(sequence, 1) and _integer(deadline, 1) and _hex(nonce))
    return dict(major=1, minor=0, kind="HELLO", role="mcp", request_id=request_id,
                sequence=sequence, deadline_ms=deadline, client_nonce=nonce)


def _ready(hello: dict, nonce: str) -> dict:
    _require(_hex(nonce) and nonce != hello["client_nonce"])
    return {**hello, "kind": "READY", "role": "gui", "server_nonce": nonce}


def _bound(ready: dict, request: Request) -> dict:
    return {**ready, "binding": asdict(request.binding), "base_revision": request.base_revision,
            "original_digest": request.original_digest}


def _operation(ready: dict, request: Request) -> dict:
    frame = {**_bound(ready, request), "kind": request.kind, "role": "mcp"}
    if request.payload is not None:
        frame["payload"] = b64encode(request.payload).decode("ascii")
    if request.result is not None:
        frame["result"] = request.result
    return frame


def _response(ready: dict, request: Request, reply: Reply) -> dict:
    _require(type(reply) is Reply and type(reply.status) is str and reply.status in _RESPONSES[request.kind])
    frame = {**_bound(ready, request), "kind": reply.status, "operation": request.kind}
    if reply.status in ("APPROVED", "REFUSED"):
        frame.update(kind="DECISION", status=reply.status)
    if reply.status == "APPROVED":
        _require(_integer(reply.generation) and _hex(reply.decision_id)
                 and reply.approver == request.binding.principal and _hex(reply.approver))
        _require(decode_state(reply.payload).space == request.binding.space)
        frame.update(payload=b64encode(reply.payload).decode("ascii"), generation=reply.generation,
                     final_digest=sha256(reply.payload).hexdigest(), approver=reply.approver,
                     decision_id=reply.decision_id)
        if reply.evidence_digest is not None:
            _require(_hex(reply.evidence_digest, 64))
            frame["evidence_digest"] = reply.evidence_digest
    else:
        _require(reply.payload is None and reply.generation is None and reply.approver is None
                 and reply.decision_id is None and reply.evidence_digest is None)
    return frame


def _lifetime(deadline: int, clock: Callable[[], int]) -> Callable[[], None]:
    last = 0

    def check() -> None:
        nonlocal last
        now = clock()
        _require(_integer(now) and now >= last and 0 < deadline - now <= 900_000)
        last = now

    return check


def exchange(channel: Channel, request: Request, *, clock_ms: Callable[[], int] = _ms) -> Reply:
    """Original MCP only. Never send a body before a matching READY or retry an uncertain response."""
    try:
        _check_request(request)
        check = _lifetime(request.deadline_ms, clock_ms)
        hello = _hello(request.request_id, request.sequence, request.deadline_ms, token_hex(16))
        check()
        channel.send(_encode(hello))
        ready = _receive(channel)
        _same(ready, _ready(hello, ready["server_nonce"]))
        operation = _encode(_operation(ready, request))
        check()
        channel.send(operation)
        frame = _receive(channel)
        check()
        status = frame["status"] if frame["kind"] == "DECISION" else frame["kind"]
        reply = Reply(status, _payload(frame), frame.get("generation"), frame.get("approver"),
                      frame.get("decision_id"), frame.get("evidence_digest"))
        _same(frame, _response(ready, request, reply))
        check()
        return reply
    except Exception:
        pass
    raise WireError()


def serve_once(channel: Channel, dispatch: Callable[[Request], Reply], *, clock_ms: Callable[[], int] = _ms) -> None:
    """GUI only. Dispatch validates continuity and authority before changing any owner state."""
    try:
        hello = _receive(channel)
        _same(hello, _hello(hello["request_id"], hello["sequence"], hello["deadline_ms"], hello["client_nonce"]))
        check = _lifetime(hello["deadline_ms"], clock_ms)
        ready = _ready(hello, token_hex(16))
        check()
        channel.send(_encode(ready))
        frame = _receive(channel)
        check()
        request = Request(frame["kind"], hello["request_id"], hello["sequence"], Binding(**frame["binding"]),
                          hello["deadline_ms"], frame["base_revision"], frame["original_digest"],
                          _payload(frame), frame.get("result"))
        _check_request(request)
        _same(frame, _operation(ready, request))
        check()
        reply = dispatch(request)
        response = _encode(_response(ready, request, reply))
        check()
        channel.send(response)
        return
    except Exception:
        pass
    raise WireError()
