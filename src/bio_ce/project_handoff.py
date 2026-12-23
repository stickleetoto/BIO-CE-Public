# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Validate project handoffs at the service boundary shared by hooks and MCP."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
import json
import re
from typing import Protocol

from bio_ce.control_store import ControlStore, Grant
from bio_ce.spaces import Space
from bio_ce.handoff_payload import decode_state
from bio_ce.memory_policy import detect_secrets


class ProjectHandoff(Protocol):
    """Bound by the trusted host. A model can request review, never decide it.

    The provider must recheck the connection, reference visibility and revision
    inside its own operation. Submission only enqueues a volatile proposal.
    """

    def read(self, connection_id: str, space_id: str) -> object: ...

    def propose(self, connection_id: str, space_id: str, payload: str,
                base_revision: str | None) -> bool: ...


def _identifier(value: object) -> bool:
    return (type(value) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value) is not None
            and not detect_secrets(value))


def _revision(value: object) -> bool:
    # Only in the revision field. A genuine random ledger key may trigger the secret heuristic.
    if type(value) is str and re.fullmatch(r"s[0-9a-f]{32}-[0-8]-(?:[0-9]|[1-3][0-9]|4[0-8])", value):
        return True
    return _identifier(value)


def valid_proposal(payload: object, space_id: str, base_revision: object) -> bool:
    if base_revision is not None and not _revision(base_revision):
        return False
    if type(payload) is not str or len(payload) > 32 * 1024:
        return False
    try:
        return decode_state(payload.encode("utf-8")).space == space_id
    except (ValueError, TypeError, RecursionError, OverflowError):
        return False


def checked_state(value: object, space_id: str) -> dict | None:
    """Return a detached snapshot with an exact envelope. Never forward provider diagnostics."""
    if type(value) is not dict or value.keys() != {"revision", "author", "updated_at", "days_ago", "payload"}:
        return None
    try:
        fields = value.copy()
        stamp, age = fields["updated_at"], fields["days_ago"]
        if (not _revision(fields["revision"]) or not _identifier(fields["author"])
                or type(age) is not int or not 0 <= age <= datetime.max.toordinal()
                or type(stamp) is not str
                or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", stamp)):
            return None
        datetime.fromisoformat(stamp)
        payload = json.dumps(fields["payload"], ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                             allow_nan=False).encode("utf-8")
        state = decode_state(payload)
        if state.space == space_id:
            return {"revision": fields["revision"], "author": fields["author"], "updated_at": stamp,
                    "days_ago": age, "payload": json.loads(state.encode())}
    except (ValueError, TypeError, KeyError, RecursionError, OverflowError):
        pass
    return None

@dataclass(frozen=True, slots=True)
class Target:
    grant: Grant
    space: Space


class AccessChanged(Exception):
    """The caller must discard the response, even if there are no matches."""


class HandoffTools:
    """One per managed server. Never accept an identity or an approval from a tool."""

    def __init__(self, service: ProjectHandoff, control: Callable[[], ControlStore],
                 authorize: Callable[[str, bool], Target]) -> None:
        self._service = service
        self._control = control
        self._authorize = authorize

    def target(self, name: str, *, write: bool = False) -> Target | None:
        if type(name) is not str or not name.strip():
            return None
        try:
            return self._authorize(name, write)
        except Exception:
            return None

    def read(self, name: str, expected: Target) -> dict | None:
        """Optional on success. Loss of authority also invalidates associated recall."""
        try:
            stamp = self._control().access_stamp()
            if self.target(name) != expected:
                raise AccessChanged()
            cid, sid = expected.grant.connection_id, expected.space.space_id
            try:
                snapshot = checked_state(self._service.read(cid, sid), sid)
            except Exception:
                snapshot = None
            if self.target(name) == expected and self._control().access_stamp() == stamp:
                return snapshot
        except Exception:
            pass
        raise AccessChanged()

    def lookup(self, name: str) -> dict:
        target = self.target(name)
        if target is not None:
            try:
                state = self.read(name, target)
                if state is not None:
                    return {"status": "ready", "state": state}
                # Only an explicit project read by a writer may receive a hidden base.
                # Never attach a filtered snapshot to search, a hook or a start message.
                if self.target(name, write=True) == target:
                    stamp = self._control().access_stamp()
                    for status in ("filtered", "withdrawn"):
                        hidden = getattr(self._service, status + "_revision", None)
                        if not callable(hidden):
                            continue
                        rev = hidden(target.grant.connection_id, target.space.space_id)
                        if rev is None:
                            continue
                        shape = (r"s[0-9a-f]{32}-0-0" if status == "withdrawn" else
                                 r"s[0-9a-f]{32}-[0-8]-(?:[0-9]|[1-3][0-9]|4[0-8])")
                        if (type(rev) is str and re.fullmatch(shape, rev)
                                and self.target(name, write=True) == target and self._control().access_stamp() == stamp):
                            return {"status": status, "revision": rev}
                        break
            except Exception:
                pass
        return {"status": "unavailable"}

    def propose(self, name: str, payload: str, base_revision: str | None) -> dict:
        try:
            stamp = self._control().access_stamp()
            target = self.target(name, write=True)
            if target is not None and valid_proposal(payload, target.space.space_id, base_revision):
                cid, sid = target.grant.connection_id, target.space.space_id
                if (self._control().access_stamp() == stamp
                        and self._service.propose(cid, sid, payload, base_revision) is True
                        and self.target(name, write=True) == target and self._control().access_stamp() == stamp):
                    return {"status": "pending"}
        except Exception:
            pass
        return {"status": "unavailable"}
