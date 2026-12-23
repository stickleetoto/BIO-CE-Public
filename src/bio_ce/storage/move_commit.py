# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Keep a move's original history if the final control COMMIT rolls back.

The in-process copy cannot survive termination. Never repeat a move, change a
permission, or recreate an archive decision here. Any intervening write on
either handle (or a peer) disqualifies the copy.
"""

from contextlib import contextmanager
import sqlite3

from bio_ce.exact_candidates import _generation


def _boundary(control, store):
    db = control._connection
    return (db, db.total_changes, db.execute("PRAGMA data_version").fetchone()[0], _generation(store))


_HISTORY = ("move_id, memory_id, from_project, from_namespace, to_project, to_namespace, "
            "connection_id, moved_at, undoes, undone_by")
_AUDIT = "recorded_at, connection_id, host, action, outcome, detail_json"


def _repair(control, store, boundary, events, audit):
    # This is a separate, history-only operation using the original connections and
    # their normal write guards. A persistent refusal still fails. No IDs are minted.
    with control._write(), store.together():
        if _boundary(control, store) != boundary:
            return
        if any(control.space_move(event["move_id"]) is not None for event in events):
            return  # Includes a successful control commit followed by a cleanup error.
        destinations = {e["memory_id"]: (e["to_project"], e["to_namespace"]) for e in events}
        if any(store.location(key) != where for key, where in destinations.items()):
            return
        db = control._connection
        for event in events:
            db.execute(f"INSERT INTO space_moves ({_HISTORY}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", tuple(event))
            if event["undoes"]:
                changed = db.execute(
                    "UPDATE space_moves SET undone_by = ? WHERE move_id = ? AND memory_id = ? AND undone_by IS NULL",
                    (event["move_id"], event["undoes"], event["memory_id"]))
                if changed.rowcount != 1:
                    raise sqlite3.IntegrityError("Move history changed.")
        # Only ordinary moves have a count-only audit that can be restored verbatim.
        # A bulk undo might also have attempted to archive spaces. Do not claim it did.
        for row in audit:
            db.execute(f"INSERT INTO audit_log ({_AUDIT}) VALUES (?, ?, ?, ?, ?, ?)", tuple(row))


@contextmanager
def move_write(control, store):
    """Commit as before. On a confirmed split, recover only this call's event rows."""
    committed = False
    try:
        with control.held_write():
            db = control._connection
            first = db.execute("SELECT coalesce(max(rowid), 0) FROM space_moves").fetchone()[0]
            start = db.execute("SELECT coalesce(max(entry_id), 0) FROM audit_log").fetchone()[0]
            # FTS maintenance during COMMIT also increments total_changes. Hold
            # the local handle through that step, but pin peer versions before it.
            with store._lock:
                with store.together():
                    yield
                    events = db.execute(
                        f"SELECT {_HISTORY} FROM space_moves WHERE rowid > ? ORDER BY rowid", (first,)).fetchall()
                    audit = db.execute(
                        f"SELECT {_AUDIT} FROM audit_log WHERE entry_id > ? AND action = 'space-move' "
                        "AND outcome = 'moved' ORDER BY entry_id", (start,)).fetchall()
                    boundary = _boundary(control, store)
                peer, _, handle = boundary[-1]
                boundary = (*boundary[:-1], (peer, handle.total_changes, handle))
            committed = True
    except sqlite3.DatabaseError as failure:
        code = getattr(failure, "sqlite_errorcode", 0) & 255
        if committed and events and code not in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB,
                                                  sqlite3.SQLITE_FULL, sqlite3.SQLITE_IOERR):
            try:
                _repair(control, store, boundary, events, audit)
            except sqlite3.Error as repair_error:
                raise failure from repair_error
        # The caller must still be told about the original error.
        raise
