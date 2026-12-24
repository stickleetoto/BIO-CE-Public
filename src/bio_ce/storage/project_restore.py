# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Project snapshot checks for explicit desktop backup and restore, never schema installation."""

from contextlib import closing, contextmanager, nullcontext
from pathlib import Path
import re
import sqlite3

from bio_ce.control_store import ControlStore, control_database_for
from bio_ce.core.models import normalize_timestamp, utc_now
from bio_ce.spaces import CURATED_NAMESPACE
from bio_ce.storage import backup, move_receipts, project_schema
from bio_ce.storage.project_migration import _ExistingControl, _identity
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from bio_ce.storage.state_ledger import StateLedger
from bio_ce.supersession import MAX_EDGES


def _require(condition) -> None:
    if not condition:
        raise backup.BackupValidationError("The project backup cannot be verified safely.")


@contextmanager
def _guard():
    try:
        yield
    except backup.BackupError:
        raise
    except (RuntimeError, ValueError, TypeError, LookupError, OSError, sqlite3.Error, OverflowError, RecursionError):
        raise backup.BackupValidationError("The project backup cannot be verified safely.") from None


def installed(store: SQLiteMemoryStore) -> bool:
    with _guard(), store._lock:
        return project_schema._installed(store._connection)


def _spaces(db):
    return dict(db.execute("SELECT space_id,project FROM spaces"))


def _endpoint(db, projects, space, memory, revision, *, current):
    row = db.execute(
        """SELECT m.project,m.namespace,m.current_revision_id,r.kind FROM memories m
           JOIN revisions r ON r.memory_id=m.memory_id WHERE m.memory_id=? AND r.revision_id=?""",
        (memory, revision)).fetchone()
    _require(row is not None and row[3] != "retraction" and space in projects)
    if current:
        _require(tuple(row[:3]) == (projects[space], CURATED_NAMESPACE, revision))


def _states(store, projects, *, restoring):
    db = store._connection
    _require(not db.execute("SELECT 1 FROM state_part p LEFT JOIN state_revision r ON r.rev=p.rev "
                            "WHERE r.rev IS NULL LIMIT 1").fetchone())
    for space, in db.execute("SELECT space FROM state_head UNION SELECT space FROM state_revision"):
        _require(space in projects)
        ledger = StateLedger(store, space)
        chain = ledger._chain()
        for revision in chain:
            # Purged or stale fragments remain unavailable. Never reconstruct their old content.
            impaired = db.execute("SELECT impaired FROM state_revision WHERE rev=?", (revision,)).fetchone()[0]
            stale = False
            for memory, evidence, invalid in db.execute(
                    "SELECT memory,evidence_rev,invalid FROM state_part WHERE rev=? AND memory IS NOT NULL",
                    (revision,)):
                _endpoint(db, projects, space, memory, evidence, current=not invalid)
                stale |= bool(invalid)
            if not impaired and not stale:
                record = ledger._load(chain, revision)
                # Preserve historical records in safety copies, but never
                # promote a policy-blocked approval to the active head.
                if restoring and revision == chain[0]:
                    _require(not record.screened().filtered)


def _relations(db, projects):
    now = utc_now()
    last = {}
    for row in db.execute("SELECT * FROM replacement_event ORDER BY seq"):
        src, dst, action = row["src"], row["dst"], row["action"]
        _require(row["seq"] > 0 and row["actor"] in ("user_app", "codex", "claude")
                 and row["confirmed_by"] == "user_app" and re.fullmatch("[0-9a-f]{32}", row["operation"]))
        _require(normalize_timestamp(row["recorded_at"], "recorded") <= now
                 and normalize_timestamp(row["effective_at"], "effective") <= now)
        previous = last.get(src)
        if row["prior"] is not None:
            _require(previous is not None and row["prior"] == previous["seq"])
        _endpoint(db, projects, row["space"], src, row["src_rev"], current=False)
        if action == "reactivate":
            _require(dst is None and row["link"] is None)
        else:
            _require(dst is not None and re.fullmatch("[0-9a-f]{32}", row["link"]))
            _endpoint(db, projects, row["space"], dst, row["dst_rev"], current=False)
            if action in ("reconfirm", "cancel"):
                _require(previous is not None and row["prior"] == previous["seq"]
                         and previous["action"] in ("link", "reconfirm")
                         and (row["space"], dst, row["link"]) ==
                         (previous["space"], previous["dst"], previous["link"]))
        last[src] = row

    graph = {}
    for src, seq, dst, usable in db.execute("SELECT src,event_seq,dst,usable FROM replacement_current"):
        event = last.pop(src, None)
        if seq is None:
            # Complete erasure can remove the last incident event, leaving only this stop.
            _require(dst is None and not usable and db.execute(
                "SELECT 1 FROM memories WHERE memory_id=?", (src,)).fetchone())
            continue
        _require(event is not None and event["seq"] == seq and event["dst"] == dst
                 and event["action"] in ("link", "reconfirm"))
        if usable:
            for key in ("src", "dst"):
                _endpoint(db, projects, event["space"], event[key], event[key + "_rev"], current=True)
        graph[src] = dst
    _require(all(event["action"] == "reactivate" for event in last.values()))
    for root in graph:
        seen = set()
        while root in graph:
            _require(root not in seen and len(seen) < MAX_EDGES)
            seen.add(root)
            root = graph[root]


def _validate(store, projects, *, restoring=False):
    _require(installed(store))
    db = store._connection
    # A paired snapshot cannot carry unfinished move history across file identities.
    _require(not db.execute("SELECT 1 FROM main.move_receipt LIMIT 1").fetchone())
    _validate_contents(store, projects, restoring=restoring)


def _validate_contents(store, projects, *, restoring=False):
    db = store._connection
    _require(not db.execute("PRAGMA foreign_key_check").fetchone())
    _require(not db.execute("SELECT 1 FROM memories m LEFT JOIN revisions r "
                            "ON m.memory_id=r.memory_id AND m.current_revision_id=r.revision_id "
                            "WHERE r.revision_id IS NULL LIMIT 1").fetchone())
    _states(store, projects, restoring=restoring)
    _relations(db, projects)


def _check_repair(control, store):
    # Called only under both writer guards. A snapshot must still pass _validate afterwards.
    _require(control._connection.execute("PRAGMA user_version").fetchone()[0] == 2)
    control.require_flag_cutover()
    _validate_contents(store, _spaces(control._connection))


def create_project_backup(store: SQLiteMemoryStore, destination: str | Path, version: str) -> Path:
    """Freeze both writers through validation and snapshot. The backup API uses separate readers."""
    authority = control_database_for(store.path)
    with _guard():
        _require(authority.is_file())
        with _ExistingControl(authority) as control:
            # History must commit before its receipt can be cleared. Never enclose
            # these two transactions in the snapshot's transaction.
            try:
                move_receipts.recover_moves(control, store, before_repair=_check_repair)
            except move_receipts.MoveRecoveryError:
                raise backup.BackupValidationError(
                    "Backup stopped because move history could not be verified. Close the app and connected AI tools. "
                    "Keep a separate local copy of the entire data folder, including any WAL and SHM files. "
                    "Do not replace individual files.") from None
            with control.held_write(), store.together():
                _require(control._connection.execute("PRAGMA user_version").fetchone()[0] == 2)
                control.require_flag_cutover()
                _validate(store, _spaces(control._connection))
                saved = backup.create_backup(store.path, destination, control=authority, app_version=version)
                _require(backup.check_pair(saved) == (backup.PAIR_MATCHED, backup.pair_path(saved)))
                return saved


def _same_rows(source, live, table, order):
    # Names are fixed by this module. Stream the records instead of copying the history into a cache.
    left = source.execute(f"SELECT * FROM {table} ORDER BY {order}")
    right = live.execute(f"SELECT * FROM {table} ORDER BY {order}")
    for row in left:
        other = right.fetchone()
        _require(other is not None and tuple(row) == tuple(other))
    _require(right.fetchone() is None)


def _same_snapshot(source, live):
    # SQLite backup may rewrite header counters. Compare the records in key order.
    for table, order in (("sqlite_master", "rowid"), ("memories", "memory_id"),
                         ("revisions", "revision_id"), ("memory_fts", "rowid"),
                         ("state_head", "space"), ("state_revision", "rev"),
                         ("state_part", "rev,section,pos"), ("replacement_event", "seq"),
                         ("replacement_current", "src"), ("move_receipt", "move_id")):
        _same_rows(source, live, table, order)


def _continuity(source, live):
    # A matching backup pair proves pairing, not that an erasure was authorized to be undone.
    # A move can narrow access even without changing the revision. Never
    # re-expose a withdrawn memory by restoring an older visible head.
    heads = ("SELECT m.memory_id,m.project,m.namespace,r.kind FROM memories m "
             "JOIN revisions r ON r.revision_id=m.current_revision_id AND r.memory_id=m.memory_id")
    for memory, project, namespace, kind in source.execute(heads):
        current = live.execute(heads + " WHERE m.memory_id=?", (memory,)).fetchone()
        _require(current is not None and tuple(current[1:3]) == (project, namespace)
                 and (current[3] != "retraction" or kind == "retraction"))
    # Revisions are append-only. A matching identifier alone cannot attest
    # to the approved text, source metadata, validity interval or parent.
    for row in source.execute("SELECT * FROM revisions"):
        current = live.execute("SELECT * FROM revisions WHERE revision_id=?", (row["revision_id"],)).fetchone()
        _require(current is not None and tuple(current) == tuple(row))
    for revision in source.execute("SELECT * FROM state_revision"):
        current = live.execute("SELECT * FROM state_revision WHERE rev=?", (revision["rev"],)).fetchone()
        _require(current is not None and tuple(current) == tuple(revision))
        args = (revision["rev"],)
        sql = "SELECT * FROM state_part WHERE rev=? ORDER BY section,pos"
        _require(list(source.execute(sql, args)) == list(live.execute(sql, args)))
    for space, head in source.execute("SELECT space,rev FROM state_head"):
        row = live.execute("SELECT r.rev,r.action FROM state_head h JOIN state_revision r ON h.rev=r.rev "
                           "WHERE h.space=?", (space,)).fetchone()
        _require(row is not None and (row["rev"] == head or row["action"] != "withdraw"))
    # No approval to roll a cancellation, a withdrawal or a replacement back into force.
    _same_rows(source, live, "replacement_event", "seq")
    _same_rows(source, live, "replacement_current", "src")


def verify_restore(store: SQLiteMemoryStore, source: Path, pair: Path | None, *,
                   staged: Path | None = None, control: ControlStore | None = None) -> None:
    """Check the selected pair and the actual staging copy before replacing the live file."""
    with _guard():
        backup.validate_database(source, standalone=True)
        if staged is None and not installed(store):
            # The selected legacy snapshot can have a WAL-mode header even
            # when it is self-contained. A normal mode=ro connection would
            # create sidecars beside it. Check the schema without touching
            # its folder, then validate the actual staging copy before swap.
            with closing(backup._open_read_only(source, immutable=True)) as selected:
                _require(not project_schema._installed(selected))
            return
        with SQLiteMemoryStore(staged or source, read_only=True) as candidate:
            if not installed(candidate):
                _require(not installed(store))
                return
            _require(pair is not None and backup.check_pair(source) == (backup.PAIR_MATCHED, pair))
            if staged is not None:
                with closing(backup._open_read_only(source, immutable=True)) as selected:
                    _same_snapshot(selected, candidate._connection)
            authority = control_database_for(store.path)
            _require(authority.is_file() and (control is None or control.path == authority))
            with closing(backup._open_read_only(pair, immutable=True)) as paired:
                from bio_ce import flag_cutover

                flag_cutover.read(paired, required=True)
                projects = _spaces(paired)
            with ControlStore(authority, read_only=True) as current:
                current.require_flag_cutover()
                active = _spaces(current._connection)
            _require(all(active.get(key) == project for key, project in projects.items()))
            _validate(candidate, projects, restoring=True)
            with store.together():
                _validate(store, active)
                _continuity(candidate._connection, store._connection)


def selection(store, source, pair):
    """Pin both chosen files and the live pair for this operation only."""
    with _guard():
        _require(pair is not None)
        return (_identity(Path(store.path)), _identity(control_database_for(store.path)),
                backup.file_sha256(source), backup.file_sha256(pair))


@contextmanager
def _restore_writer(control):
    with control._lock:
        _require(not control.read_only and not control._connection.in_transaction)
        try:
            with control.held_write():
                yield
        except Exception:
            # SQLite can keep a transaction open after a failed COMMIT.
            # Never roll back a transaction that belonged to the caller.
            if control._connection.in_transaction:
                control._connection.rollback()
            raise


@contextmanager
def prepare_replacement(store, source, pair, staged, control, selected, safety):
    if selected is None:
        verify_restore(store, source, pair, staged=staged, control=control)
        _require(not installed(store))
        yield None
        return

    # Stage control reconciliation before the swap. Its writes and audit row
    # roll back if validation, checkpointing or file replacement fails.
    with _guard():
        _require(selection(store, source, pair) == selected)
        authority = control_database_for(store.path)
        with (nullcontext(control) if control is not None else _ExistingControl(authority)) as current:
            _require(current.path == authority)
            with _restore_writer(current), store._lock:
                _require(not store._connection.in_transaction)
                with store.together():
                    verify_restore(store, source, pair, staged=staged, control=current)
                    _require(installed(store))
                    _require(backup.check_pair(safety) == (backup.PAIR_MATCHED, backup.pair_path(safety)))
                    with closing(backup._open_read_only(safety, immutable=True)) as saved:
                        _same_snapshot(saved, store._connection)
                    with SQLiteMemoryStore(staged, read_only=True) as candidate:
                        report = current.apply_restore(memories=candidate.inventory(), backup_control=pair,
                                                       pair_status=backup.PAIR_MATCHED)
                    current.require_flag_cutover()
                    _require(selection(store, source, pair) == selected)
                # The live memory handle must leave its transaction for WAL
                # checkpointing. Retain the local lock and control writer.
                yield report
