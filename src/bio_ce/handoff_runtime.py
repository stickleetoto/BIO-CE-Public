# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Trusted process adapters. Never pass these objects or decisions to a web bridge or MCP tool."""

from __future__ import annotations

from concurrent.futures import Future
from contextlib import ExitStack
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
import secrets
from threading import Event, RLock, Thread, current_thread
from time import monotonic, monotonic_ns

from bio_ce.handoff_flow import Outcome, ReviewFlow
from bio_ce.handoff_payload import decode_state
from bio_ce.handoff_peer import PeerPin, local_identity
from bio_ce.handoff_pipe import connect
from bio_ce.handoff_wire import Request, Reply, WireError, exchange, serve_once, validate_next
from bio_ce.native_review import NativeReview
from bio_ce.state_drafts import Binding, Reason, Ticket, Unavailable
from bio_ce.storage.project_session import ProjectReader, ProjectSession, repository_id


def _ms():
    return monotonic_ns() // 1_000_000


def _opaque(*parts):
    return sha256(repr(parts).encode("utf-8")).hexdigest()[:32]


def _instance(peer):
    return _opaque(peer.role, peer.pid, peer.created, peer.image)


def _binding(database, cid, sid, mcp, gui, epoch):
    if (mcp.role != "mcp" or gui.role != "gui" or mcp.user_sid != gui.user_sid
            or mcp.logon_sid != gui.logon_sid or mcp.session != gui.session):
        raise Unavailable()
    return Binding(_opaque(mcp.user_sid), repository_id(database), sid, cid,
                   _opaque(mcp.logon_sid, mcp.session), _instance(mcp), _instance(gui), epoch)


def _alive(pin):
    pin.check()
    return True


@dataclass(slots=True, repr=False)
class _Slot:
    previous: Request
    pin: PeerPin
    session: ProjectSession
    last_seen: int
    ticket: Ticket | None = None
    answer: Reply | None = None
    delivered: bool = False


class DesktopReviews:
    """A login owns one volatile table. All mutation and rendering run on its UI thread."""

    def __init__(self, database, verify, controls_factory, timers, *, report):
        self._owner = current_thread()
        self._database = Path(database)
        self._gui = local_identity("gui", verify)
        self._report = report
        self.stopped = controls_factory.stopped
        self._closed = False
        self._seen = {}
        # One owner thread, at most five first displays. Never keep draft bytes or decisions here.
        self._displays: list[tuple[int, str, str]] = []
        self._pending: dict[str, _Slot] = {}
        self._sessions = {}
        self._ui = NativeReview(controls_factory, self._decide)
        self._flow = ReviewFlow(self, self._ui.surface, self._ui.user, timers)

    def current(self, binding):
        session = self._sessions.get(binding)
        return session.current(binding) if session else None

    def permits(self, binding, proposed):
        session = self._sessions.get(binding)
        return bool(session and session.permits(binding, proposed))

    def _require_owner(self):
        if self._closed or current_thread() is not self._owner:
            raise Unavailable()

    def _release(self, request_id):
        slot = self._pending.pop(request_id, None)
        if slot is None:
            return
        slot.answer = None
        self._sessions.pop(slot.previous.binding, None)
        try:
            if slot.ticket is not None:
                self._flow.cancel(slot.ticket)
        finally:
            try:
                slot.session.close()
            finally:
                slot.pin.close()

    def _decide(self, ticket, outcome):
        self._require_owner()
        slot = next((r for r in self._pending.values() if r.ticket is ticket), None)
        if slot is None:
            return
        req = slot.previous
        if self.stopped.is_set() or outcome is not Outcome.APPROVED or slot.answer is not None or slot.delivered:
            self._release(req.request_id)
            return
        try:
            page = self._ui.final_page(ticket)
            decision = self._flow.claim(ticket, req.binding)
            if (decision.ticket is not ticket or decision.binding != req.binding
                    or decision.original_digest.hex() != req.original_digest
                    or decision.base_revision != req.base_revision or decision.generation != page.generation
                    or decision.payload != page.payload or decision.deadline <= monotonic()
                    or req.deadline_ms <= _ms() or self._ui.final_page(ticket) is not page
                    or self.stopped.is_set() or self._pending.get(req.request_id) is not slot):
                raise Unavailable()
            slot.answer = Reply("APPROVED", page.payload, page.generation, req.binding.principal,
                                secrets.token_hex(16), slot.session.review_digest())
        except Exception:
            self._release(req.request_id)

    def tick(self):
        self._require_owner()
        now = _ms()
        self._seen = {key: end for key, end in self._seen.items() if end > now}
        for key, slot in tuple(self._pending.items()):
            req = slot.previous
            try:
                if (self.stopped.is_set() or now >= req.deadline_ms or now - slot.last_seen > 12000
                        or (slot.ticket is not None and slot.answer is None and not slot.delivered
                            and not self._flow.contains(slot.ticket))
                        or not _alive(slot.pin)
                        or (not slot.delivered and slot.session.current(req.binding) is None)):
                    raise Unavailable()
            except Exception:
                self._release(key)
                if slot.delivered:
                    self._report("UNKNOWN")

    def _reserve_display(self, slot):
        """Recheck authority and charge once immediately before the first controls.show()."""
        req = slot.previous
        b = req.binding
        # current() rechecks the pinned process, live grant, base and evidence. Do not
        # charge a failed authorization or let a callback revive an abandoned slot.
        if slot.session.current(b) is None:
            raise Unavailable()
        self._require_owner()
        now = _ms()
        if (self.stopped.is_set() or now >= req.deadline_ms or self._pending.get(req.request_id) is not slot
                or slot.ticket is None or not self._flow.contains(slot.ticket)):
            raise Unavailable()
        self._displays = [row for row in self._displays if now - row[0] < 60_000]
        if len(self._displays) >= 5 or any(
            cid == b.connection and sid == b.space and now - shown < 30_000
            for shown, cid, sid in self._displays
        ):
            raise Unavailable()
        self._displays.append((now, b.connection, b.space))

    def _submit(self, req, pin):
        key, b = req.request_id, req.binding
        if key in self._seen or len(self._seen) >= 2048:
            raise Unavailable()
        validate_next(None, req)
        self._seen[key] = req.deadline_ms
        existing = tuple(self._sessions)
        if (len(existing) >= 8 or sum(item.server == b.server for item in existing) >= 2
                or sum(item.connection == b.connection for item in existing) >= 2
                or any((item.connection, item.space) == (b.connection, b.space) for item in existing)):
            raise Unavailable()
        with ExitStack() as opened:
            original = opened.enter_context(pin.clone())
            state = decode_state(req.payload)
            display = opened.enter_context(ProjectSession.for_display(
                self._database, b, state, req.base_revision, peer_live=lambda: not self.stopped.is_set() and _alive(original),
                seconds=(req.deadline_ms - _ms()) / 1000))
            slot = _Slot(req, original, display, _ms())
            self._pending[key] = slot
            self._sessions[b] = display
            opened.pop_all()
        try:
            slot.ticket = self._flow.submit(b, req.base_revision, state)
            self._ui.show(self._flow, slot.ticket, b, evidence=slot.session.evidence_for_review,
                          before_first_show=lambda: self._reserve_display(slot))
            if self.stopped.is_set() or self._pending.get(key) is not slot:
                raise Unavailable()
            return Reply("PENDING")
        except Exception:
            self._release(key)
            raise

    def dispatch(self, request, pin):
        self._require_owner()
        b, key = request.binding, request.request_id
        try:
            # A revoked client can still discard its own pending request. Validate
            # its original process and sequence before the sweep retires the slot.
            if request.kind != "CANCEL":
                self.tick()
            pin.check()
            if (self.stopped.is_set() or _binding(self._database, b.connection, b.space, pin.identity, self._gui,
                         b.permission_epoch) != b or _ms() >= request.deadline_ms):
                raise Unavailable()
            if request.kind == "SUBMIT":
                return self._submit(request, pin)
            slot = self._pending.get(key)
            if slot is None or pin.identity != slot.pin.identity:
                raise Unavailable()
            validate_next(slot.previous, request)
            slot.last_seen = _ms()
            if request.kind == "RESULT":
                if not slot.delivered:
                    raise Unavailable()
                self._release(key)
                self._report(request.result)
                return Reply("ACK")
            if request.kind == "CANCEL":
                slot.pin.check()
                self._release(key)
                if slot.delivered:
                    self._report("UNKNOWN")
                return Reply("ACK")
            if slot.delivered or request.kind != "POLL":
                raise Unavailable()
            slot.previous = request
            if slot.answer is None:
                return Reply("PENDING")
            answer, slot.answer = slot.answer, None
            slot.delivered = True
            slot.session.close()
            if self.stopped.is_set() or _ms() >= request.deadline_ms:
                self._release(key)
                raise Unavailable()
            return answer
        except Exception:
            if request.kind in ("SUBMIT", "POLL"):
                return Reply("UNAVAILABLE")
            raise WireError() from None

    def failed_reply(self, request):
        """A failed write may belong to an invalid replay, never cancel by ID alone."""
        self._require_owner()
        slot = self._pending.get(request.request_id)
        if slot is not None and slot.previous is request:
            self._release(request.request_id)
            if slot.delivered:
                self._report("UNKNOWN")

    def close(self):
        if self._closed:
            return
        self._require_owner()
        self._closed = True
        self.stopped.set()
        for key, slot in tuple(self._pending.items()):
            try:
                self._release(key)
                if slot.delivered:
                    self._report("UNKNOWN")
            except Exception:
                continue
        self._seen.clear()
        self._displays.clear()
        try:
            self._flow.close()
        finally:
            self._ui.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def receive_review(channel, desk, *, on_owner=lambda call: call()):
    """An installed listener passes a bounded, synchronous UI dispatcher, never a JS callback."""
    with channel.pin() as pin:
        accepted = None

        def dispatch(request):
            def process():
                nonlocal accepted
                response = desk.dispatch(request, pin)
                if response.status in ("PENDING", "APPROVED"):
                    accepted = request
                return response

            reply = on_owner(process)
            if reply.status == "APPROVED":
                # The final peer check can block after the owner has returned.
                # Recheck cancellation and expiry at the actual write boundary.
                channel.guard_reply(lambda: not desk.stopped.is_set() and _ms() < request.deadline_ms)
            return reply

        try:
            serve_once(channel, dispatch)
        except Exception:
            if accepted is not None:
                try:
                    on_owner(lambda: desk.failed_reply(accepted))
                except Exception:
                    # An unavailable dispatcher must retire the listener and its views.
                    desk.stopped.set()
            raise


def _next(previous, kind, result=None):
    request = replace(previous, kind=kind, sequence=previous.sequence + 1, payload=None, result=result)
    validate_next(previous, request)
    return request


class HandoffClient(ProjectReader):
    """Each in-flight request has a single owner. A transport failure never retries a decision."""

    def __init__(self, database, connection_id, token, verify):
        super().__init__(database, connection_id, token)
        self._verify = verify
        self._lock = RLock()
        self._stop = Event()
        self._workers = {}
        self._decisions = {}

    @property
    def closed(self):
        return self._stop.is_set()

    def read(self, connection_id, space_id):
        if self.closed:
            return None
        result = super().read(connection_id, space_id)
        return None if self.closed else result

    def filtered_revision(self, connection_id, space_id):
        if self.closed:
            return None
        result = super().filtered_revision(connection_id, space_id)
        return None if self.closed else result

    def withdrawn_revision(self, connection_id, space_id):
        if self.closed:
            return None
        result = super().withdrawn_revision(connection_id, space_id)
        return None if self.closed else result

    def _consume(self, request, decision, pin):
        if (decision.approver != request.binding.principal or decision.status != "APPROVED"
                or decision.decision_id is None or not _alive(pin)):
            return False
        with self._lock:
            now = _ms()
            self._decisions = {k: t for k, t in self._decisions.items() if t > now}
            if (self.closed or now >= request.deadline_ms or decision.decision_id in self._decisions
                    or len(self._decisions) >= 2048):
                return False
            self._decisions[decision.decision_id] = request.deadline_ms
            return True

    def _exchange(self, request, pin):
        with connect(self._verify, timeout=5, expected=pin) as channel:
            return exchange(channel, request)

    def _review(self, request, session, pin, stop):
        while not stop.wait(.35):
            if self.closed or session.current(request.binding) is None:
                break
            request = _next(request, "POLL")
            answer = self._exchange(request, pin)
            if answer.status == "PENDING":
                continue
            if answer.status != "APPROVED":
                return
            try:
                session.commit_review(answer.payload, generation=answer.generation,
                                      evidence_digest=answer.evidence_digest, confirm=lambda: self._consume(request, answer, pin))
                result = "SAVED"
            except Unavailable as error:
                result = "UNKNOWN" if error.reason is Reason.UNKNOWN else "UNAVAILABLE"
            # No approved bytes, IDs, tokens or free-form errors in the acknowledgement.
            self._exchange(_next(request, "RESULT", result), pin)
            return
        self._exchange(_next(request, "CANCEL"), pin)

    def _worker(self, sid, state, base, ready, stop):
        try:
            with ExitStack() as held:
                identity = local_identity("mcp", self._verify)
                with connect(self._verify, timeout=5) as channel:
                    pin = held.enter_context(channel.pin())
                    binding = _binding(self.database, self._cid, sid, identity, pin.identity, secrets.randbits(52))
                    payload = state.encode()
                    request = Request("SUBMIT", secrets.token_hex(16), 1, binding, _ms() + 899000, base,
                                      sha256(payload).hexdigest(), payload)
                    session = held.enter_context(ProjectSession(
                        self.database, binding, state, base, token=self._token, seconds=899,
                        peer_live=lambda: not self.closed and not stop.is_set()
                        and _ms() < request.deadline_ms and _alive(pin)))
                    if exchange(channel, request).status != "PENDING":
                        return
                ready.set_result(True)
                self._review(request, session, pin, stop)
        except Exception:
            # Unknown transport outcomes never become another submission or an implicit write.
            pass
        finally:
            if not ready.done():
                ready.set_result(False)
            with self._lock:
                self._workers.pop(sid, None)

    def propose(self, connection_id, space_id, payload, base_revision):
        if connection_id != self._cid or type(payload) is not str:
            return False
        stop, ready = Event(), Future()
        try:
            state = decode_state(payload.encode("utf-8"))
            with self._lock:
                if (self.closed or space_id != state.space or len(self._workers) >= 2
                        or space_id in self._workers):
                    return False
                worker = Thread(target=self._worker, args=(space_id, state, base_revision, ready, stop),
                                name="BIO project request", daemon=False)
                self._workers[space_id] = (worker, stop)
                try:
                    worker.start()
                except Exception:
                    self._workers.pop(space_id, None)
                    raise
            return ready.result(timeout=8) is True
        except Exception:
            stop.set()
            return False

    def wait_idle(self, seconds):
        deadline = monotonic() + seconds
        while True:
            with self._lock:
                if not self._workers:
                    return True
                workers = tuple(self._workers.values())
            left = deadline - monotonic()
            if left <= 0:
                return False
            workers[0][0].join(left)

    def close(self):
        with self._lock:
            self._stop.set()
            for _, stop in self._workers.values():
                stop.set()
        self.wait_idle(12)
        self._token = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
