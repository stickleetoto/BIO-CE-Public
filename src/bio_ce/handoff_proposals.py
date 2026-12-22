# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Explicitly installed proposal and read tools. Only the trusted desk owns user actions."""

from collections.abc import Callable
from typing import Any

from bio_ce.handoff_flow import ReviewFlow
from bio_ce.handoff_payload import decode_state
from bio_ce.project_state import ProjectState
from bio_ce.state_drafts import Binding, Ticket, View


class ProposalPort:
    """Bind once to verified peers. Do not derive a binding or an author from a tool argument."""

    def __init__(self, flow: ReviewFlow, binding: Binding, current: Callable[[Binding], View | None],
                 notify: Callable[[Ticket], bool], *, author: str | None = None) -> None:
        if type(binding) is not Binding or not binding.valid():
            raise ValueError("BIO CE access for this connection is unavailable.")
        self._flow, self._binding = flow, binding
        self._current, self._notify = current, notify
        self._author = binding.connection if author is None else author

    def _valid_origin(self, state: ProjectState, base: str | None) -> bool:
        # Claimed user provenance must come from an independently readable, confirmed
        # current source. Authority checks its exact revision, including at commit.
        previous = None
        for item in state.items:
            if item.author == self._author and (
                item.origin in ("observation", "result", "proposal", "assessment")
                or (item.kind in ("purpose", "decision", "constraint") and item.source is not None)
            ):
                continue
            if previous is None:
                previous = self._current(self._binding)
            if (type(previous) is not View or previous.binding != self._binding or previous.revision != base
                    or previous.current is None or item not in previous.current.items):
                return False
        return True

    def propose(self, payload: str, base_revision: str | None) -> dict[str, str]:
        """Queue an exact snapshot for review. No claim of approval, storage or successful display."""
        ticket = None
        try:
            if (type(payload) is str and len(payload) <= 32 * 1024
                    and (base_revision is None or type(base_revision) is str and 0 < len(base_revision) <= 128)):
                state = decode_state(payload.encode("utf-8"))
                if state.space == self._binding.space and self._valid_origin(state, base_revision):
                    ticket = self._flow.submit(self._binding, base_revision, state)
                    if self._notify(ticket) is True:
                        return {"status": "pending"}
        except Exception:
            pass
        if ticket is not None:
            try:
                self._flow.cancel(ticket)
            except Exception:
                # The owner handles teardown. The proposer learns no lifecycle details.
                pass
        return {"status": "unavailable"}

    def latest(self) -> dict[str, str]:
        """Return only a complete, currently readable head. Never consult the draft queue."""
        try:
            view = self._current(self._binding)
            if (type(view) is View and type(view.binding) is Binding and view.binding.valid()
                    and view.binding == self._binding and type(view.revision) is str and view.revision.strip()
                    and type(view.current) is ProjectState and view.current.space == self._binding.space
                    and type(view.sources) is frozenset and view.sources.issuperset(view.current.sources)):
                payload = view.current.encode()
                after = self._current(self._binding)
                if (type(after) is View and after == view and after.current.encode() == payload
                        and after.binding.valid() and after.binding == self._binding):
                    return {"status": "ready", "revision": view.revision, "payload": payload.decode("utf-8")}
        except Exception:
            pass
        return {"status": "unavailable"}


def register_proposals(server: Any, port: ProposalPort) -> None:
    """Explicit integration point for a separately authenticated, single-project server."""

    @server.tool()
    def bio_memory_propose_state(payload: str, base_revision: str | None) -> dict[str, str]:
        """Submit a project state for a person's review. Pending does not mean saved."""
        return port.propose(payload, base_revision)

    @server.tool()
    def bio_memory_project_state() -> dict[str, str]:
        """Read the latest approved state for this connection's bound project."""
        return port.latest()
