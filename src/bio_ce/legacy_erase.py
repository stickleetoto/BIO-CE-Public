# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A new desktop owner decision for one uncommitted 1.2 erase. Never restore or delete text."""

from contextlib import closing
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sys
from threading import current_thread, main_thread

from bio_ce import flag_cutover
from bio_ce.control_store import CURATION_CLEANUP_PENDING, CURATION_KEPT, ControlStoreError, _now, control_database_for
from bio_ce.core.models import MemoryScope
from bio_ce.storage import activation_recovery as activation, backup, project_schema, sidecars
from bio_ce.storage.move_receipts import _pair
from bio_ce.storage.project_migration import _ExistingControl, _ExistingMemories
from bio_ce.storage.sqlite_store import _revision_id


def _require(condition):
    if not condition:
        raise ControlStoreError(flag_cutover._ERROR)


def _alone(owner):
    # Other current and 1.2 writers record their session before opening SQLite.
    # Unknown liveness is not evidence that the process has exited.
    session = owner._session
    seen = False
    for path in session.folder.iterdir():
        if not path.name.startswith(session.name + ".") or not path.name.endswith(sidecars._SESSION_SUFFIX):
            continue
        record = sidecars._read_json(path)
        _require(isinstance(record, dict) and record.get("db") == session.name)
        if path == session.path:
            _require(record == session._data)
            seen = True
        else:
            _require(record.get("closed") is True or (type(record.get("pid")) is int and record["pid"] > 0
                                                      and sidecars._process(record) == sidecars.ENDED))
    _require(seen)


def _original(store):
    # Only the app's own unambiguous, standalone pre-activation pair. No paths
    # from the failed database, command line or browser.
    folder = Path(store.path).parent.parent / "backups"
    _require(folder == folder.resolve(strict=True))
    names = [match[1] for path in folder.iterdir()
             if (match := re.fullmatch(rf"before-projects-({activation._OPERATION})\.sqlite3", path.name))]
    _require(len(names) == 1)
    path = activation._desktop_backup(store, names[0])
    return path, activation.verified_backup(path)


def _intent(db, key):
    found = None
    for row in db.execute("SELECT * FROM main.curation_items"):
        ids = json.loads(row["memory_ids_json"])
        _require(type(ids) is list and all(type(mid) is str for mid in ids))
        if key not in ids and row["status"] != CURATION_CLEANUP_PENDING:
            continue
        _require(found is None and row["action"] == "discard" and row["status"] == CURATION_CLEANUP_PENDING
                 and row["memory_ids_json"] == json.dumps([key]) and row["due_at"] is None
                 and row["decided_at"] is None and row["item_id"] > 0)
        found = row["item_id"]
    return found


def _history(live, original, key, scope, head):
    # A backup memory file has its own application_id. Bind the actual target
    # and every revision to its verified snapshot, including the saved text.
    sql = "SELECT * FROM main.revisions WHERE memory_id=? ORDER BY revision_number"
    prior = original.execute(sql, (key,))
    previous, index = None, []
    for number, row in enumerate(live.execute(sql, (key,)), 1):
        _require(tuple(row) == prior.fetchone())
        values = dict(row)
        revision = values.pop("revision_id")
        _require(revision == _revision_id(values) and row["revision_number"] == number
                 and row["previous_revision_id"] == previous)
        previous = revision
        if row["content"] is not None:
            index.append((revision, scope.project, scope.namespace, row["title"], row["content"]))
    _require(previous == head and not prior.fetchone() and index)
    search = ("SELECT revision_id,project,namespace,title,content FROM main.memory_fts "
              "WHERE memory_id=? ORDER BY revision_id")
    _require(list(map(tuple, live.execute(search, (key,)))) == sorted(index))


def _match(control, store, pending, saved):
    db, memory = control._connection, store._connection
    (number, key), = pending.erased
    _require(not db.execute("SELECT 1 FROM main.memory_flags WHERE memory_id=?", (key,)).fetchone())
    sql = "SELECT * FROM main.memories WHERE memory_id=?"
    row = memory.execute(sql, (key,)).fetchone()
    _require(row is not None)
    scope = MemoryScope(row["project"], row["namespace"])
    space = control.space_for_project(scope.project)
    _require(space and space.curated == scope and space.archived_at is None)
    head = store.read(scope, key).revision_id
    with closing(backup._open_read_only(backup.pair_path(saved), immutable=True)) as prior:
        # The control snapshot retains the live file's identifier. The active
        # authority remains entirely local, never copied from this snapshot.
        _require(prior.execute("PRAGMA application_id").fetchone()[0]
                 == db.execute("PRAGMA application_id").fetchone()[0])
        _require(flag_cutover.read(prior) is None and pending.upper == flag_cutover._upper(prior))
        opened = {r[0] for r in prior.execute("SELECT flag_id FROM memory_flags WHERE status='open'")}
        _require(pending.opened <= opened)
        if number <= pending.upper:
            original = prior.execute("SELECT memory_id,revision_id,project,namespace FROM memory_flags WHERE flag_id=?",
                                     (number,)).fetchone()
            _require(number in pending.opened and original == (key, head, scope.project, scope.namespace))
        else:
            _require(not prior.execute("SELECT 1 FROM memory_flags WHERE memory_id=?", (key,)).fetchone())
        sql_space = "SELECT space_id,project,created_at,archived_at FROM spaces WHERE space_id=?"
        _require(prior.execute(sql_space, (space.space_id,)).fetchone()
                 == tuple(db.execute(sql_space, (space.space_id,)).fetchone()))
    with closing(backup._open_read_only(saved, immutable=True)) as original:
        _require(not project_schema._installed(original) and original.execute(sql, (key,)).fetchone() == tuple(row))
        _history(memory, original, key, scope, head)
    return scope, head


@dataclass(frozen=True, repr=False)
class _Choice:
    boundary: flag_cutover.Boundary
    scope: MemoryScope
    head: str
    item: int | None
    pair: tuple
    stamps: tuple
    original: tuple


def _inspect(control, store):
    db, memory = control._connection, store._connection
    _alone(control)
    _alone(store)
    pair = tuple(_pair(control, store))
    _require(project_schema._installed(memory) and db.execute("PRAGMA user_version").fetchone()[0] == 2)
    _require(not db.execute("SELECT 1 FROM sqlite_temp_master LIMIT 1").fetchone())
    _require(not db.execute("SELECT 1 FROM main.sqlite_master WHERE name='backup_info' OR "
                            "(type='trigger' AND name!='remember_flag_erase') LIMIT 1").fetchone())
    pending = flag_cutover.read(db, required=True, recovering=True)
    _require(len(pending.erased) == 1)
    for conn in (db, memory):
        _require([row[0] for row in conn.execute("PRAGMA main.quick_check")] == ["ok"])
        _require(not conn.execute("PRAGMA main.foreign_key_check").fetchone())
    item = _intent(db, pending.erased[0][1])
    original = _original(store)
    scope, head = _match(control, store, pending, original[0])
    stamps = tuple((conn.total_changes, conn.execute("PRAGMA data_version").fetchone()[0]) for conn in (db, memory))
    return _Choice(pending, scope, head, item, pair, stamps, original)


def _still_bound(control, store, choice):
    saved, (identities, _) = choice.original
    _require(identities == (activation._file(saved), activation._file(backup.pair_path(saved))))
    _require(choice.pair == tuple(_pair(control, store)))
    _alone(control)
    _alone(store)


def _keep(control, choice):
    db = control._connection
    (old, key), = choice.boundary.erased
    # All four changes are one control transaction. Only the existing marker
    # is retired. Neither its number nor a missing historical flag is reused.
    if choice.item is not None:
        control.set_curation_status(choice.item, CURATION_KEPT)
    flag_cutover._acknowledge(db, choice.boundary, _now())
    new = control.flag_wrong(key, choice.head, project=choice.scope.project, namespace=choice.scope.namespace)
    _require(new > old and any(row["flag_id"] == new and row["revision_id"] == choice.head
                               and row["memory_id"] == key for row in control.open_flags()))
    control.record(host="bio-ce-desktop", connection_id=None, action="forget", outcome="kept",
                   memory_id=key, revision_id=choice.head,
                   detail={"previous_flag_id": old, "flag_id": new, "item_id": choice.item})


def offer_keep(database, *, confirm):
    """Startup only. A failed preflight, dismissal or changed snapshot leaves ordinary refusal in place."""
    from bio_ce.desktop_projects import _installed_gui

    if not getattr(sys, "frozen", False) or current_thread() is not main_thread():
        return False
    trust = _installed_gui()
    if trust is None:
        return False
    verify, peer = trust
    with closing(verify):
        _require(peer.role == "gui" and verify(peer) is True)
        path = Path(database)
        authority = control_database_for(path)
        _require(path == path.resolve(strict=True) and authority == authority.resolve(strict=True))
        for source in (path, authority):
            activation._file(source)
        with _ExistingControl(authority) as control, _ExistingMemories(path) as store:
            with activation.writers(control, store):
                choice = _inspect(control, store)
                _still_bound(control, store, choice)
            # No transaction or SQLite writer lock is held while the owner answers.
            if confirm("closed") is not True or verify(peer) is not True:
                return False
            if confirm("confirm") is not True or verify(peer) is not True:
                return False
            with activation.writers(control, store):
                _require(_inspect(control, store) == choice)
                _keep(control, choice)
                _still_bound(control, store, choice)
                _require(verify(peer) is True)
    return True
