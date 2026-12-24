# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Pending move history in opted-in stores. Never reapply a memory move or an archive."""

from hashlib import sha256
import json
from pathlib import Path
import secrets
import sqlite3


DDL = """CREATE TABLE move_receipt (
  move_id TEXT PRIMARY KEY NOT NULL, batch_id TEXT NOT NULL,
  memory_id TEXT NOT NULL REFERENCES memories(memory_id) ON DELETE CASCADE,
  revision_id TEXT NOT NULL, from_project TEXT NOT NULL, from_namespace TEXT NOT NULL,
  to_project TEXT NOT NULL, to_namespace TEXT NOT NULL, connection_id TEXT,
  moved_at TEXT NOT NULL, undoes TEXT, pair_digest TEXT NOT NULL
) WITHOUT ROWID"""


_HISTORY = ("move_id", "memory_id", "from_project", "from_namespace", "to_project", "to_namespace",
            "connection_id", "moved_at", "undoes")
_COLUMNS = ", ".join(_HISTORY)
_MESSAGE = "Move history needs verification. Check the original database pair before trying another move."


class MoveRecoveryError(RuntimeError):
    """The original location, authority or event sequence can no longer be proved."""


def _require(value):
    if not value:
        raise MoveRecoveryError(_MESSAGE)


def _enabled(store):
    from bio_ce.storage.project_schema import _installed

    db = store._connection
    if not _installed(db):
        return False
    _require(db.execute("PRAGMA foreign_keys").fetchone()[0] == 1)
    return True


def _pair(control, store):
    from bio_ce.control_store import control_database_for

    memory = Path(store.path).resolve()
    other = Path(control.path).resolve()
    _require(other == control_database_for(memory))
    identity = []
    for owner, path in ((store, memory), (control, other)):
        opened = next(row[2] for row in owner._connection.execute("PRAGMA database_list") if row[1] == "main")
        _require(opened and Path(opened).resolve() == path and path.is_file())
        stat = path.stat()
        _require(stat.st_ino)
        token = owner._connection.execute("PRAGMA application_id").fetchone()[0]
        _require(token)
        identity.append((stat.st_dev, stat.st_ino, getattr(stat, "st_birthtime_ns", 0), token))
    _require(identity[0][:2] != identity[1][:2])
    return identity


def _authority(control, row):
    from bio_ce.spaces import PERSONAL_SPACE

    cid = row["connection_id"]
    db = control._connection
    proof = []
    for prefix in ("from_", "to_"):
        project, namespace = row[prefix + "project"], row[prefix + "namespace"]
        personal = (project, namespace) == (PERSONAL_SPACE.project, PERSONAL_SPACE.namespace)
        space = PERSONAL_SPACE if personal else control.space_for_project(project)
        _require(space is not None and space.namespace == namespace)
        # A bulk undo can archive its now-empty source in the same control
        # transaction. Bind the stable space identity, never replay the archive.
        created = db.execute("SELECT created_at FROM spaces WHERE space_id=?", (space.space_id,)).fetchone()
        _require(personal or created)
        proof.append((space.space_id, None if personal else created[0]))
        if cid is not None:
            _require(control.space_access(cid, space) == (True, True))
            explicit = db.execute("SELECT can_read,can_write FROM connection_spaces "
                                  "WHERE connection_id=? AND space_id=?", (cid, space.space_id)).fetchone()
            archive = db.execute("SELECT value FROM app_settings WHERE key=?", ("archive." + space.space_id,)).fetchone()
            proof.append((tuple(explicit or ()), tuple(archive or ())))
    if cid is not None:
        grant = db.execute("SELECT host,mode,created_at,updated_at,revoked_at FROM connections "
                           "WHERE connection_id=?", (cid,)).fetchone()
        _require(grant is not None and not grant["revoked_at"])
        settings = db.execute("SELECT all_projects,updated_at FROM connection_settings WHERE connection_id=?",
                              (cid,)).fetchone()
        proof.extend((tuple(grant), tuple(settings or ())))
    return proof


def _head(store, key):
    row = store._connection.execute(
        "SELECT m.project,m.namespace,m.current_revision_id,m.updated_at FROM memories m JOIN revisions r "
        "ON r.memory_id=m.memory_id AND r.revision_id=m.current_revision_id "
        "WHERE m.memory_id=? AND r.kind IN ('assertion','revision')", (key,)).fetchone()
    _require(row is not None)
    return tuple(row)


def _event(row):
    return tuple(row[name] for name in _HISTORY)


def _proof(control, store, pair, group):
    """Reconstruct the history preceding this batch, ignoring only its own undo links."""
    key = group[0]["memory_id"]
    head = _head(store, key)
    ids = {r["move_id"] for r in group}
    undo = {r["undoes"]: r["move_id"] for r in group if r["undoes"] is not None}
    prior = {}
    history = control._connection.execute(
        f"SELECT {_COLUMNS},undone_by FROM space_moves WHERE memory_id=? ORDER BY rowid", (key,))
    for row in history:
        mid = row["move_id"]
        if mid in ids:
            continue
        link = row["undone_by"]
        if mid in undo:
            _require(link is None or link == undo[mid])
            link = None
        prior[mid] = (*_event(row), link)
    _require(undo.keys() <= prior.keys())
    # Multiple moves of a single memory are possible only in a newest-first
    # bulk undo. Original row order also resolves identical clock readings.
    if len(group) > 1:
        _require(len(undo) == len(group))
        order = {mid: index for index, mid in enumerate(prior)}
        group.sort(key=lambda r: order[r["undoes"]], reverse=True)
    previous = None
    proof = []
    for row in group:
        _require(row["revision_id"] == head[2])
        event = _event(row)
        source, dest = event[2:4], event[4:6]
        _require(source != dest and (previous is None or previous == source))
        if row["undoes"] is not None:
            original = prior[row["undoes"]]
            _require(original[2:4] == dest and original[4:6] == source)
        proof.append((event, _authority(control, row)))
        previous = dest
    _require(previous == head[:2])
    raw = json.dumps((pair, group[0]["batch_id"], head, list(prior.values()), proof),
                     separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return sha256(raw).hexdigest()


def _groups(rows):
    groups = {}
    for row in rows:
        groups.setdefault(row["memory_id"], []).append(row)
    return groups.values()


def _pending(store):
    return store._connection.execute("SELECT 1 FROM move_receipt LIMIT 1").fetchone() is not None


def begin_moves(control, store):
    """Under both writer locks. Do not let a competing caller bypass recovery."""
    if not _enabled(store):
        return None
    _require(not _pending(store))
    return _pair(control, store)


def stage_moves(control, store, pair, events):
    if pair is None or not events:
        return None
    _require(pair == _pair(control, store))
    batch = secrets.token_hex(16)
    for events_for_key in _groups(events):
        revision = _head(store, events_for_key[0]["memory_id"])[2]
        group = [dict(event, batch_id=batch, revision_id=revision) for event in events_for_key]
        digest = _proof(control, store, pair, group)
        for row in group:
            store._connection.execute(
                f"INSERT INTO move_receipt ({_COLUMNS},batch_id,revision_id,pair_digest) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (*_event(row), batch, revision, digest))
    return batch


def _check(control, store, rows):
    """Validate every member before any insert. A partial control commit is inconsistent."""
    pair = _pair(control, store)
    _require(len({row["batch_id"] for row in rows}) == 1)
    found = set()
    ordered = []
    for group in _groups(rows):
        digest = _proof(control, store, pair, group)
        for row in group:
            _require(row["pair_digest"] == digest)
            existing = control.space_move(row["move_id"])
            found.add(existing is not None)
            if existing is not None:
                _require(_event(existing) == _event(row) and existing["undone_by"] is None)
            if row["undoes"] is not None:
                old = control.space_move(row["undoes"])
                _require(old and old["undone_by"] == (row["move_id"] if existing else None))
            ordered.append(row)
    _require(len(found) == 1)
    return ordered, found.pop()


def acknowledge(control, store, batch):
    """Clear only matching IDs after a separate durable history commit."""
    if batch is None:
        return
    # This second fence never writes control history. Take its ordinary
    # writer guard to exclude a changing authority during the memory DELETE.
    with control._write(), store.together():
        _require(_enabled(store))
        rows = store._connection.execute("SELECT * FROM move_receipt WHERE batch_id=?", (batch,)).fetchall()
        if not rows:
            return
        _, recorded = _check(control, store, rows)
        _require(recorded)
        for row in rows:
            removed = store._connection.execute("DELETE FROM move_receipt WHERE batch_id=? AND move_id=?",
                                                (batch, row["move_id"]))
            _require(removed.rowcount == 1)


def recover_moves(control, store, *, before_repair=None) -> int:
    """Reconcile an opted-in pair. Return inserted history count, not cleanup count."""
    try:
        with store._read_transaction():
            if not _enabled(store) or not _pending(store):
                return 0
        with control.held_write(), store.together():
            _require(_enabled(store))
            rows = store._connection.execute("SELECT * FROM move_receipt ORDER BY moved_at,move_id").fetchall()
            if not rows:
                return 0
            if before_repair is not None:
                before_repair(control, store)
            ordered, recorded = _check(control, store, rows)
            batch = rows[0]["batch_id"]
            if not recorded:
                db = control._connection
                for row in ordered:
                    db.execute(f"INSERT INTO space_moves ({_COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?)", _event(row))
                    if row["undoes"] is not None:
                        linked = db.execute("UPDATE space_moves SET undone_by=? WHERE move_id=? AND memory_id=? "
                                            "AND undone_by IS NULL", (row["move_id"], row["undoes"], row["memory_id"]))
                        _require(linked.rowcount == 1)
                _require(_check(control, store, rows)[1])
        acknowledge(control, store, batch)
        return 0 if recorded else len(rows)
    except MoveRecoveryError:
        raise
    except (OSError, RuntimeError, sqlite3.Error, TypeError, ValueError, KeyError, StopIteration):
        raise MoveRecoveryError(_MESSAGE) from None
