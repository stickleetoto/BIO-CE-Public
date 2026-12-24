# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Prove the narrow append-only difference between preparation and acknowledgement."""

from contextlib import closing, contextmanager
from dataclasses import dataclass
from itertools import zip_longest
import json
import sqlite3

from bio_ce import memory_policy
from bio_ce.control_store import _audit
from bio_ce.core.models import MemoryScope, normalize_timestamp
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.storage import backup
from bio_ce.storage.project_schema import ProjectSchemaError
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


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
    created = []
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
        if (entry.action, entry.outcome) == ("create", "created"):
            _require(entry.connection_id and entry.memory_id and entry.revision_id)
            created.append(entry)
        else:
            _require(_observation(entry))
    _require(high > (previous or 0) and _sequence(db) == high)
    return created


def _replay_create(control, store, scratch, entry):
    from bio_ce.auto_memory import AUTO_SOURCE_TYPE

    cid = entry.connection_id
    grant = control.grant(cid)
    _require(grant.active and grant.can_write and grant.host == entry.host)
    row = store._connection.execute("SELECT project,namespace FROM main.memories WHERE memory_id=?",
                                    (entry.memory_id,)).fetchone()
    _require(row)
    scope = MemoryScope(*row)
    space = PERSONAL_SPACE if scope == PERSONAL_SPACE.curated else control.space_for_project(scope.project)
    _require(space and space.curated == scope and control.space_access(cid, space) == (True, True))
    revision = store.read(scope, entry.memory_id)
    _require(revision.revision_id == entry.revision_id and revision.title == entry.title)
    source = revision.source
    _require(source.source_type == AUTO_SOURCE_TYPE and source.source_ref == f"{grant.host}:{cid}")
    meta = source.metadata
    _require(type(meta) is dict and type(meta["author"]) is dict and meta["author"]["kind"] == "ai")
    for details in (meta, meta["author"]):
        _require(details["connection_id"] == cid and details["host"] == grant.host)
    _require((meta["kind"], meta["confidence"], meta["evidence"]) ==
             (entry.detail["category"], entry.detail["confidence"], entry.detail["evidence"]))
    _require(type(meta["reason"]) is str and meta["reason"] == entry.detail.get("reason", ""))
    decision = memory_policy.decide_create(title=revision.title, content=revision.content, category=meta["kind"],
                                           confidence=meta["confidence"], evidence=meta["evidence"])
    _require(decision.action == memory_policy.STORE)
    # add() independently reconstructs the first revision, its ID and all FTS
    # changes. Neither live database nor either protected backup is written.
    added = scratch.add(scope, title=revision.title, content=revision.content, source=source,
                        memory_id=entry.memory_id, recorded_at=revision.recorded_at)
    _require(added == revision)


@dataclass(frozen=True)
class _Appends:
    previous: int | None
    original: sqlite3.Connection | None = None
    replay: sqlite3.Connection | None = None

    def original_rows(self, rows, name, selected, *, memory):
        if not memory and name == "audit_log":
            # Every original row still participates in the prepared digest.
            return (row for row in rows if row[0] <= (self.previous or 0))
        if not memory and name == "sqlite_sequence":
            return ((row[0], self.previous) if row[0] == "audit_log" else row
                    for row in rows if row[0] != "audit_log" or self.previous is not None)
        if memory and self.original is not None:
            # Even FTS segment merges must match. A changed prior row, an
            # unlogged insert or an altered search index invalidates the proof.
            expected = self.replay.execute(selected)
            for live, simulated in zip_longest(rows, expected):
                _require(live is not None and simulated is not None and repr(tuple(live)) == repr(tuple(simulated)))
            return self.original.execute(selected)
        return rows


def _schema(db):
    return list(map(tuple, db.execute("SELECT type,name,tbl_name,sql FROM main.sqlite_master ORDER BY type,name")))


@contextmanager
def checked_appends(control, store, saved):
    """Both writers are held. The caller still verifies the original full receipt."""
    with closing(backup._open_read_only(backup.pair_path(saved), immutable=True)) as before:
        previous = _sequence(before)
        _require(not before.execute("SELECT 1 FROM main.audit_log WHERE entry_id>? LIMIT 1",
                                    (previous or 0,)).fetchone())
    created = _audit_tail(control, previous)
    if not created:
        yield _Appends(previous)
        return
    # Only the overlapping legacy create needs a private copy. Reject any
    # unfamiliar schema before executing writes, including extra triggers.
    with closing(backup._open_read_only(saved, immutable=True)) as original, SQLiteMemoryStore(":memory:") as scratch:
        trusted = _schema(scratch._connection)
        _require(_schema(original) == trusted)
        original.backup(scratch._connection)
        _require(_schema(scratch._connection) == trusted)
        for entry in created:
            _replay_create(control, store, scratch, entry)
        yield _Appends(previous, original, scratch._connection)
