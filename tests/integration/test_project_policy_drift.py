# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Synthetic filter changes over approved state. No weakening of the real filters."""

from contextlib import closing
from dataclasses import asdict
import json
from types import SimpleNamespace

import pytest

from bio_ce import project_state
from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.desktop import DesktopMemoryService
from bio_ce.handoff_payload import decode_state
from bio_ce.project_state import InvalidState, Item, ProjectState, Task
from bio_ce.storage.backup import BackupError, PAIR_MATCHED, check_pair
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from bio_ce.storage.state_ledger import StateLedger, StateUnavailable


MARKER = "SyntheticRetiredPhrase"
APPROVAL = dict(author="codex", editor="user_app", confirmed_by="user_app")


def state(field=None):
    task = Task(MARKER if field == "key" else "task",
                MARKER if field == "title" else "Plan the next review", "active")
    item = Item("failure", "failed", "observation", "codex", "2026-12-01T12:00:00Z",
                MARKER if field == "body" else "Review paused.", task=task.key)
    return ProjectState("general", (task,), (item,))


def tighten(monkeypatch, detector="detect_secrets"):
    original = getattr(project_state, detector)

    def stricter(*values):
        if any(MARKER in (value or "") for value in values):
            return ("synthetic",) if detector == "detect_secrets" else True
        return original(*values)

    monkeypatch.setattr(project_state, detector, stricter)


@pytest.fixture
def approved(tmp_path):
    path = tmp_path / "local" / "memories.sqlite3"
    with closing(DesktopMemoryService(path)) as app, ControlStore(control_database_for(path)) as control:
        store = app._store
        with control.held_write():
            control.install_flag_cutover()
        ensure_schema(store, initialize=True)
        ledger = StateLedger(store, "general")

        def append(expected, proposal):
            with store.together():
                return ledger.append(expected, proposal, **APPROVAL)

        yield SimpleNamespace(store=store, ledger=ledger, path=path, append=append, app=app, control=control)


@pytest.mark.parametrize(("field", "detector"), [
    ("key", "detect_secrets"), ("title", "detect_secrets"), ("body", "detect_injection"),
])
def test_reopen_exposes_only_metadata_and_replacement_requires_the_actual_head(approved, monkeypatch, field, detector):
    p = approved
    previous = p.append(None, state(field))
    tighten(monkeypatch, detector)
    with SQLiteMemoryStore(p.path, read_only=True) as reader:
        history = StateLedger(reader, "general")
        head = history.head()
        assert head.revision == previous and head.action == "approve" and head.filtered is True
        assert history.revision(previous) == head and head.state is None
        assert MARKER not in repr(asdict(head))
    with pytest.raises(StateUnavailable):
        p.append(None, state())
    with pytest.raises(StateUnavailable):
        p.append("stale", state())
    fresh = p.append(previous, state())
    assert p.ledger.head().revision == fresh and p.ledger.head().parent == previous
    assert p.ledger.head().state == state() and not p.ledger.head().filtered
    assert p.ledger.revision(previous).state is None


def test_filtered_state_can_be_withdrawn_but_never_restored_as_an_approval(approved, monkeypatch):
    p = approved
    safe = p.append(None, state())
    blocked = p.append(safe, state("body"))
    tighten(monkeypatch, "detect_injection")
    with pytest.raises(StateUnavailable), p.store.together():
        p.ledger.restore(blocked, safe)
    with p.store.together():
        withdrawn = p.ledger.withdraw(blocked)
    assert p.ledger.head().action == "withdraw" and not p.ledger.head().filtered
    with pytest.raises(StateUnavailable), p.store.together():
        p.ledger.restore(withdrawn, blocked)
    assert p.ledger.head().revision == withdrawn
    with p.store.together():
        restored = p.ledger.restore(withdrawn, safe)
    assert p.ledger.head().revision == restored and p.ledger.head().state == state()


def test_approval_rechecks_a_previously_valid_proposal_against_current_policy(approved, monkeypatch):
    p = approved
    old_proposal = state("body")
    wire = old_proposal.encode()
    tighten(monkeypatch)
    with pytest.raises(InvalidState):
        state("body")
    with pytest.raises(InvalidState):
        decode_state(wire)
    with pytest.raises((InvalidState, StateUnavailable)):
        p.append(None, old_proposal)
    assert p.ledger.head() is None
    assert p.store._connection.execute("SELECT COUNT(*) FROM state_part").fetchone()[0] == 0


@pytest.mark.parametrize("damage", ["unknown_field", "broken_task", "invalid_origin"])
def test_policy_match_cannot_hide_a_noncanonical_or_structurally_invalid_record(approved, monkeypatch, damage):
    p = approved
    old = p.append(None, state("title"))
    tighten(monkeypatch)
    db = p.store._connection
    with p.store.together():
        item = json.loads(db.execute("SELECT fragment FROM state_part WHERE section='items'").fetchone()[0])
        key, value = {"unknown_field": ("extra", False), "broken_task": ("task", "missing"),
                      "invalid_origin": ("origin", "unknown")}[damage]
        item[key] = value
        fragment = json.dumps(item, sort_keys=True, separators=(",", ":")).encode()
        db.execute("UPDATE state_part SET fragment=? WHERE section='items'", (fragment,))
    with pytest.raises(StateUnavailable):
        p.ledger.head()
    with pytest.raises(StateUnavailable):
        p.append(old, state())
    with pytest.raises(StateUnavailable), p.store.together():
        p.ledger.withdraw(old)


def test_backup_preserves_history_but_restore_cannot_activate_a_filtered_head(approved, monkeypatch, tmp_path):
    p = approved
    blocked = p.append(None, state("body"))
    old = p.app.create_backup(tmp_path / "old.sqlite3")
    tighten(monkeypatch)
    safety = p.app.create_backup(tmp_path / "safety.sqlite3")
    assert check_pair(safety)[0] == PAIR_MATCHED
    safe = p.append(blocked, state())
    later = p.app.create_backup(tmp_path / "later.sqlite3")
    with pytest.raises(BackupError):
        p.app.restore_backup(old, control=p.control)
    assert p.ledger.head().revision == safe
    p.app.restore_backup(later, control=p.control)
    reopened = StateLedger(p.app._store, "general")
    assert reopened.head().revision == safe and reopened.head().state == state()
    assert reopened.revision(blocked).filtered and reopened.revision(blocked).state is None
