# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Owner-only flag decisions after opt-in. No schema or clock dependency."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import json
import sqlite3

from bio_ce.control_store import ControlStoreError


KEY = "flags.cutover.v1"
_ERROR = "The wrong-mark activation record is unavailable."


# An older app deletes flags before it even records its intent to erase the
# memory. Keep only the two identifiers until the desktop can prove the deletion.
GUARD = """CREATE TRIGGER remember_flag_erase AFTER DELETE ON memory_flags
BEGIN
  UPDATE app_settings SET value=json_insert(json_insert(value,'$.erased',json_array()),
      '$.erased[#]',json_array(OLD.flag_id,OLD.memory_id)) WHERE key='flags.cutover.v1';
  SELECT CASE WHEN changes() != 1 THEN RAISE(ABORT,'Missing activation evidence') END;
END"""


@dataclass(frozen=True)
class Boundary:
    upper: int
    opened: frozenset[int]
    erased: tuple[tuple[int, str], ...] = ()

    def encode(self):
        return json.dumps({"version": 1, "upper": self.upper, "open": sorted(self.opened)},
                          separators=(",", ":"))


@contextmanager
def snapshot(db):
    """Keep the setting and the flags on one snapshot, including on a read-only hook."""
    owned = not db.in_transaction
    if owned:
        db.execute("BEGIN")
    try:
        yield
    finally:
        if owned:
            db.rollback()


def _upper(db):
    seq = db.execute("SELECT seq FROM sqlite_sequence WHERE name='memory_flags'").fetchall()
    high = seq[0][0] if seq else 0
    if (len(seq) > 1 or type(high) is not int or high < 0
            or db.execute("SELECT 1 FROM memory_flags WHERE flag_id>? OR flag_id<=0 LIMIT 1", (high,)).fetchone()):
        raise ControlStoreError(_ERROR)
    return high


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ControlStoreError(_ERROR)
    return result


def _guard(db):
    rows = db.execute("SELECT type,tbl_name,sql FROM main.sqlite_master WHERE name='remember_flag_erase' "
                      "COLLATE NOCASE").fetchall()
    if not rows:
        return False
    if len(rows) != 1 or tuple(rows[0]) != ("trigger", "memory_flags", GUARD):
        raise ControlStoreError(_ERROR)
    return True


def _erased(db, value, high):
    if type(value) is not list or not value:
        raise ControlStoreError(_ERROR)
    seen = {}
    for item in value:
        if (type(item) is not list or len(item) != 2 or type(item[0]) is not int or not 0 < item[0] <= high
                or item[0] in seen or type(item[1]) is not str or not item[1]
                or db.execute("SELECT 1 FROM memory_flags WHERE flag_id=?", (item[0],)).fetchone()):
            raise ControlStoreError(_ERROR)
        seen[item[0]] = item[1]
    return tuple(seen.items())


def read(db, *, required=False, recovering=False):
    """Caller holds a read snapshot or the control writer. Never initialize on a read."""
    try:
        row = db.execute("SELECT value FROM app_settings WHERE key=?", (KEY,)).fetchone()
        guarded = _guard(db)
        if row is None and not required and not guarded:
            return None
        if row is None or not guarded or type(row[0]) is not str:
            raise ControlStoreError(_ERROR)
        value = json.loads(row[0], object_pairs_hook=_unique)
        erased = ()
        if type(value) is dict and "erased" in value:
            if not recovering:
                raise ControlStoreError(_ERROR)
            erased = _erased(db, value.pop("erased"), _upper(db))
        if (type(value) is not dict or set(value) != {"version", "upper", "open"}
                or type(value["version"]) is not int or value["version"] != 1
                or type(value["upper"]) is not int or not 0 <= value["upper"] <= _upper(db)
                or type(value["open"]) is not list):
            raise ControlStoreError(_ERROR)
        ids, upper = value["open"], value["upper"]
        if (any(type(k) is not int or not 0 < k <= upper for k in ids)
                or ids != sorted(set(ids))):
            raise ControlStoreError(_ERROR)
        opened = frozenset(ids)
        # Pre-cutover rows can close but cannot become newly open. Erasure
        # removes their IDs from the boundary in the same write transaction.
        remaining = set(opened)
        for key, status in db.execute("SELECT flag_id,status FROM memory_flags WHERE flag_id<=?", (upper,)):
            if status == "open" and key not in opened:
                raise ControlStoreError(_ERROR)
            remaining.discard(key)
        if remaining - {number for number, _ in erased}:
            raise ControlStoreError(_ERROR)
        return Boundary(upper, opened, erased)
    except (sqlite3.Error, ValueError, TypeError, RecursionError, OverflowError):
        raise ControlStoreError(_ERROR) from None


def install(db, now):
    if read(db) is not None:
        return
    ids = frozenset(r[0] for r in db.execute("SELECT flag_id FROM memory_flags WHERE status='open'"))
    boundary = Boundary(_upper(db), ids)
    db.execute(GUARD)
    db.execute("INSERT INTO app_settings(key,value,updated_at) VALUES(?,?,?)", (KEY, boundary.encode(), now))
    read(db, required=True)


def _acknowledge(db, pending, now):
    numbers = {number for number, _ in pending.erased}
    updated = Boundary(pending.upper, pending.opened - numbers)
    db.execute("UPDATE app_settings SET value=?,updated_at=? WHERE key=?", (updated.encode(), now, KEY))
    if read(db, required=True) != updated:
        raise ControlStoreError(_ERROR)


def forget(db, memory_ids, now):
    """The new client calls this inside the control write after the memory erase."""
    boundary = read(db)
    marks = ",".join("?" for _ in memory_ids)
    removed = db.execute(f"DELETE FROM memory_flags WHERE memory_id IN ({marks})", memory_ids).rowcount
    if boundary is not None and removed:
        pending = read(db, required=True, recovering=True)
        if len(pending.erased) != removed or any(mid not in memory_ids for _, mid in pending.erased):
            raise ControlStoreError(_ERROR)
        _acknowledge(db, pending, now)


def resume_erasure(control, store):
    """Desktop startup only. Never recreate a mark, change a memory or finish a discard here."""
    from bio_ce.control_store import CURATION_CLEANUP_PENDING, CURATION_DISCARDED, _now
    from bio_ce.storage.move_receipts import _pair
    from bio_ce.storage.project_schema import ensure_schema

    with control._lock, snapshot(control._connection):
        initial = read(control._connection, required=True, recovering=True)
        if not initial.erased:
            return
    try:
        pair = _pair(control, store)
        with control.held_write(), store.together():
            db, memories = control._connection, store._connection
            ensure_schema(store)
            pending = read(db, required=True, recovering=True)
            if pending != initial or _pair(control, store) != pair:
                raise ControlStoreError(_ERROR)
            for key in {mid for _, mid in pending.erased}:
                # Only the exact single-memory intent used by the older desktop.
                row = db.execute("SELECT status FROM curation_items WHERE action='discard' "
                                 "AND memory_ids_json=? ORDER BY item_id DESC LIMIT 1",
                                 (json.dumps([key]),)).fetchone()
                if (not row or row[0] not in (CURATION_CLEANUP_PENDING, CURATION_DISCARDED)
                        or db.execute("SELECT 1 FROM memory_flags WHERE memory_id=?", (key,)).fetchone()
                        or memories.execute("SELECT 1 FROM memories WHERE memory_id=?", (key,)).fetchone()
                        or memories.execute("SELECT 1 FROM revisions WHERE memory_id=?", (key,)).fetchone()
                        or memories.execute("SELECT 1 FROM memory_fts WHERE memory_id=? LIMIT 1", (key,)).fetchone()):
                    raise ControlStoreError(_ERROR)
            _acknowledge(db, pending, _now())
    except (OSError, RuntimeError, sqlite3.Error, ValueError, StopIteration):
        raise ControlStoreError(_ERROR) from None


def effective(db, boundary, memory_id=None):
    """Return one effective mark per memory after cutover, leaving legacy decisions intact."""
    if boundary is None:
        query = "SELECT * FROM memory_flags WHERE status='open'"
        if memory_id is not None:
            query += " AND memory_id=?"
        return tuple(dict(row) for row in db.execute(
            query + " ORDER BY created_at,flag_id", () if memory_id is None else (memory_id,)))

    query = "SELECT * FROM memory_flags"
    if memory_id is not None:
        query += " WHERE memory_id=?"
    seen, result = set(), []
    for row in db.execute(query + " ORDER BY flag_id DESC", () if memory_id is None else (memory_id,)):
        key, mid = row["flag_id"], row["memory_id"]
        if mid in seen or (key <= boundary.upper and key not in boundary.opened):
            continue
        # Newer owner decisions dominate older AI closures for the same memory.
        seen.add(mid)
        if row["closed_by"] == "user_app" and row["status"] in ("cleared", "retracted") and row["closed_at"]:
            continue
        result.append({**dict(row), "status": "open", "closed_by": None,
                       "closed_at": None, "closed_revision_id": None})
    result.sort(key=lambda row: (row["created_at"], row["flag_id"]))
    return tuple(result)
