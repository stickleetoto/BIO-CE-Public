# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""No production identity, file or transport. The writer must consume only the trusted review."""

from contextlib import contextmanager
from dataclasses import replace

import pytest

from bio_ce.handoff_items import record_failure
from bio_ce.handoff_review import Gesture, Rendered
from bio_ce.project_state import ProjectState
from bio_ce.state_drafts import Binding, Decision, Unavailable, View

SESSION = Binding("user", "repo", "blue", "host", "session", "owner", "desk", 1)
PLAN = record_failure(ProjectState("blue", (), ()), "try1", "Surface was wet.",
                      author="host", observed="2026-12-01T00:00:00Z")


class Port:
    def __init__(self):
        self.now = 10.0
        self.view = View(SESSION, None, None, frozenset())
        self.locked = False
        self.allowed = True
        self.decision = Decision.APPROVE
        self.entries = []
        self.on_lock = self.on_write = self.after_commit = lambda: None

    def current(self, binding):
        return self.view if self.view and self.view.binding == binding else None

    def permits(self, binding, state):
        return self.allowed

    @contextmanager
    def writing(self, binding):
        assert not self.locked
        self.on_lock()
        earlier = self.view
        start = len(self.entries)
        self.locked = True
        try:
            yield
        except BaseException:
            del self.entries[start:]
            self.view = earlier
            raise
        finally:
            self.locked = False
        self.after_commit()

    def append(self, binding, expected, state):
        assert self.locked and self.view.binding == binding and expected == self.view.revision
        assert self.allowed and self.now < 910
        self.entries.append(state.encode())
        self.view = replace(self.view, current=state, revision="r1")
        self.on_write()
        return "r1"

    def at(self, deadline, callback):
        return self

    def cancel(self):
        pass

    def render(self, page):
        return Rendered(page, page.payload, True)

    def clear(self, page):
        pass

    def take(self, rendered):
        assert not self.locked
        return Gesture(rendered, self.decision)

    def discard(self, page):
        pass


def ready():
    from bio_ce.handoff_commit import ReviewedFlow

    port = Port()
    flow = ReviewedFlow(port, port, port, port, clock=lambda: port.now)
    ticket = flow.submit(SESSION, None, PLAN)
    return flow, port, ticket, flow.show(ticket)


def test_one_explicit_action_commits_only_the_edited_generation_once():
    flow, port, ticket, page = ready()
    edit = flow.edit_failure(page, "try1", "The sample was wet.")
    assert not port.entries
    with pytest.raises(Unavailable):
        flow.finish(page, SESSION)
    assert flow.finish(edit, SESSION).name == "SAVED"
    assert port.entries == [edit.payload] and edit.payload != page.payload
    with pytest.raises(Unavailable):
        flow.finish(edit, SESSION)
    with pytest.raises(Unavailable):
        flow.claim(ticket, SESSION)
    assert len(port.entries) == 1


@pytest.mark.parametrize("change", ["access", "new_app", "epoch", "expiry", "rollback", "policy",
                                    "base", "head_without_revision", "closed"])
def test_final_lock_rechecks_the_exact_view_and_discards_stale_consent(change):
    flow, port, ticket, page = ready()

    def race():
        if change == "access":
            port.view = None
        if change == "new_app":
            port.view = replace(port.view, binding=replace(SESSION, app="restarted"))
        if change == "epoch":
            port.view = replace(port.view, binding=replace(SESSION, permission_epoch=2))
        if change == "expiry":
            port.now = 910
        if change == "rollback":
            port.now = 9
        if change == "policy":
            port.allowed = False
        if change == "base":
            port.view = replace(port.view, revision="other", current=PLAN)
        if change == "head_without_revision":
            port.view = replace(port.view, current=PLAN)
        if change == "closed":
            flow.close()

    port.on_lock = race
    with pytest.raises(Unavailable):
        flow.finish(page, SESSION)
    assert not port.entries
    with pytest.raises(Unavailable):
        flow.claim(ticket, SESSION)


@pytest.mark.parametrize("change", ["corrupt", "expire", "revoke", "exception"])
def test_storage_readback_and_liveness_are_checked_before_commit(change):
    flow, port, _, page = ready()

    def mutate():
        if change == "corrupt":
            port.view = replace(port.view, current=ProjectState("blue", (), ()))
        if change == "expire":
            port.now = 910
        if change == "revoke":
            port.view = None
        if change == "exception":
            raise ValueError("synthetic failure details")

    port.on_write = mutate
    with pytest.raises(Unavailable) as exc:
        flow.finish(page, SESSION)
    assert "synthetic" not in str(exc.value)
    assert not port.entries


@pytest.mark.parametrize("after", ["revoke", "changed", "uncertain"])
def test_unknown_commit_or_revocation_does_not_retry_or_disclose_receipt(after):
    flow, port, _, page = ready()

    def change():
        if after == "revoke":
            port.view = None
        if after == "changed":
            port.view = replace(port.view, revision="newer")
        if after == "uncertain":
            raise OSError("unavailable")

    port.after_commit = change
    with pytest.raises(Unavailable):
        flow.finish(page, SESSION)
    with pytest.raises(Unavailable):
        flow.finish(page, SESSION)
    assert port.entries == [page.payload]


def test_no_confirmation_on_another_connection_and_no_write_when_refused():
    flow, port, _, page = ready()
    with pytest.raises(Unavailable):
        flow.finish(page, replace(SESSION, connection="other"))
    assert not port.entries
    flow, port, _, page = ready()
    port.decision = Decision.REJECT
    assert flow.finish(page, SESSION).name == "REFUSED"
    assert not port.entries


def test_no_change_does_not_duplicate_the_revision():
    flow, port, _, page = ready()
    flow.finish(page, SESSION)
    next_page = flow.show(flow.submit(SESSION, "r1", PLAN))
    assert flow.finish(next_page, SESSION).name == "UNCHANGED"
    assert len(port.entries) == 1

@pytest.mark.parametrize("when", ["acquire", "staged"])
@pytest.mark.parametrize("event", ["cancel", "disconnect", "app_exit", "server_exit"])
def test_lost_origin_after_claim_invalidates_the_write(when, event):
    flow, port, ticket, page = ready()

    def lose():
        if event == "cancel":
            flow.cancel(ticket)
        elif event == "disconnect":
            flow.disconnect(replace(SESSION, session="changed"))
        elif event == "app_exit":
            flow.peer_lost(SESSION.app)
        else:
            flow.peer_lost(SESSION.server)

    if when == "acquire":
        port.on_lock = lose
    else:
        port.on_write = lose
    with pytest.raises(Unavailable):
        flow.finish(page, SESSION)
    assert not port.entries
