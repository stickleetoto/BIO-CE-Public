# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Prove the narrow append-only difference between preparation and acknowledgement."""

from contextlib import closing, contextmanager
from dataclasses import dataclass
import json
import sqlite3

from bio_ce import flag_cutover
from bio_ce.control_store import _audit
from bio_ce.core.models import normalize_timestamp
from bio_ce.storage import backup
from bio_ce.storage.project_schema import ProjectSchemaError
from bio_ce.storage.activation_control_proof import verify_control
from bio_ce.storage.activation_memory_proof import verify_memory


def _require(condition):
    if not condition:
        raise ProjectSchemaError("The activation append could not be verified.")


def _sequence(db):
    rows = db.execute("SELECT seq FROM main.sqlite_sequence WHERE name='audit_log'").fetchall()
    if not rows:
        return None
    value = rows[0][0]
    _require(len(rows) == 1 and type(value) is int and value >= 0)
    return value


def _observation(entry):
    """Only outcomes that do not claim a change to the protected pair."""
    if entry.revision_id is not None:
        return False
    action, outcome = entry.action, entry.outcome
    if action == "search":
        return outcome == "ok" and entry.memory_id is None and entry.title is None
    if action == "backup-prune":
        return (entry.host == "bio-ce-desktop" and entry.connection_id is None
                and outcome in ("removed", "failed") and entry.memory_id is None and entry.title is None)
    if not entry.connection_id:
        return False
    if action == "write":
        return outcome in ("rate-limited", "denied")
    if action in ("space-create", "space-move"):
        return outcome == "rejected"
    if action in ("create", "update", "retract"):
        return (outcome in ("rejected", "rate-limited")
                or (outcome == "duplicate" and action != "retract" and bool(entry.memory_id)))
    return False


def _audit_tail(control, previous):
    db = control._connection
    high = previous or 0
    entries = []
    for row in db.execute("SELECT * FROM main.audit_log WHERE entry_id>? ORDER BY entry_id", (high,)):
        high += 1
        entry = _audit(row)
        _require(entry.entry_id == high and entry.recorded_at
                 and entry.recorded_at == normalize_timestamp(entry.recorded_at, "recorded_at"))
        _require(all(type(value) is str and value for value in (entry.host, entry.action, entry.outcome)))
        _require(all(value is None or type(value) is str
                     for value in (entry.connection_id, entry.memory_id, entry.revision_id, entry.title)))
        _require(type(entry.detail) is dict and row["detail_json"] == json.dumps(
            entry.detail, ensure_ascii=False, sort_keys=True, allow_nan=False))
        if entry.connection_id is not None:
            _require(control.grant(entry.connection_id).host == entry.host)
        if (entry.action, entry.outcome) in {
            ("create", "created"), ("update", "updated"), ("retract", "retracted"),
            ("space-create", "created"), ("space-move", "moved"), ("flag", "kept"),
        }:
            _require(entry.connection_id and control.grant(entry.connection_id).can_write)
        else:
            _require(_observation(entry))
        entries.append(entry)
    # Some legitimate overlapping writes, such as asking about an open
    # flag, do not produce any audit event. Never accept a sequence gap.
    _require(_sequence(db) == (high if entries else previous))
    return entries


@dataclass(frozen=True)
class _Appends:
    previous: int | None
    before: sqlite3.Connection
    original: sqlite3.Connection
    boundary: str

    def original_rows(self, rows, name, selected, *, memory):
        # Only use a backup row set after accounting for its entire live delta.
        # Capture tables are absent from the backup, so their live contents
        # must still match the original preparation digest without substitution.
        if memory:
            return self.original.execute(selected)
        if name == "audit_log":
            return (row for row in rows if row[0] <= (self.previous or 0))
        if name == "sqlite_sequence":
            return ((row[0], self.previous) if row[0] == "audit_log" else row
                    for row in rows if row[0] != "audit_log" or self.previous is not None)
        if name == "app_settings":
            return self.before.execute(selected, (flag_cutover.KEY,))
        if name in {"space_moves", "spaces", "memory_flags"}:
            return self.before.execute(selected)
        return rows


@contextmanager
def checked_appends(control, store, saved):
    """Both writers are held. The caller still verifies the original full receipt."""
    with (closing(backup._open_read_only(backup.pair_path(saved), immutable=True)) as before,
          closing(backup._open_read_only(saved, immutable=True)) as original):
        before.row_factory = original.row_factory = sqlite3.Row
        previous = _sequence(before)
        _require(not before.execute("SELECT 1 FROM main.audit_log WHERE entry_id>? LIMIT 1",
                                    (previous or 0,)).fetchone())
        entries = _audit_tail(control, previous)
        visited = verify_memory(control, store, before, original, entries)
        boundary = verify_control(control, before, original, visited, entries)
        yield _Appends(previous, before, original, boundary)
