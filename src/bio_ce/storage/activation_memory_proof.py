# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Verify legacy revisions and moves while the activation writers exclude other changes."""

from collections import defaultdict, deque
from contextlib import closing
from itertools import zip_longest
from pathlib import Path
import re

from bio_ce import memory_policy
from bio_ce.authorship import author_of
from bio_ce.control_store import DEFAULT_NAMESPACE, DEFAULT_PROJECT
from bio_ce.core.models import MemoryErrorBase, MemoryScope, SourceProvenance, normalize_timestamp
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.storage import backup, project_schema
from bio_ce.storage.project_schema import ProjectSchemaError
from bio_ce.storage.sqlite_store import SQLiteMemoryStore, _row_to_revision


_WRITES = {("create", "created"), ("update", "updated"), ("retract", "retracted")}


def _require(condition):
    if not condition:
        raise ProjectSchemaError("The activation append could not be verified.")


def _stamp(value):
    _require(value and normalize_timestamp(value, "recorded_at") == value)
    return value


def _same(left, right, sql):
    for one, two in zip_longest(left.execute(sql), right.execute(sql)):
        _require(one is not None and two is not None and repr(tuple(one)) == repr(tuple(two)))


def _space(control, cid, scope):
    space = PERSONAL_SPACE if scope == PERSONAL_SPACE.curated else control.space_for_project(scope.project)
    _require(space and space.curated == scope and control.space_access(cid, space) == (True, True))
    return space


def _route(row):
    return (MemoryScope(row["from_project"], row["from_namespace"]),
            MemoryScope(row["to_project"], row["to_namespace"]))


def _moves(control, before):
    db = control._connection
    _same(db, before, "SELECT * FROM sqlite_sequence WHERE name='space_moves' ORDER BY rowid")
    # A backup can have been vacuumed. Match every field in insertion order,
    # without requiring the implicit row numbers themselves to have survived.
    sql = "SELECT * FROM space_moves ORDER BY rowid"
    live = db.execute(sql)
    for previous in before.execute(sql):
        _require(next(live) == previous)
    paths = defaultdict(deque)
    for row in live:
        cid, key = row["connection_id"], row["memory_id"]
        _require(cid and row["undoes"] is None and row["undone_by"] is None)
        _require(re.fullmatch(r"move_[0-9a-f]{16}", row["move_id"]))
        source, target = _route(row)
        _require(source != target and not _space(control, cid, source).is_personal)
        _space(control, cid, target)
        stamp = _stamp(row["moved_at"])
        if paths[key]:
            previous = paths[key][-1]
            _require(previous["moved_at"] <= stamp and _route(previous)[1] == source)
        paths[key].append(row)
    return paths


def _move_audit(control, entry):
    # History commits separately. A receipt can predate preparation, or its
    # audit can still be outstanding. Never authorize a move from a count.
    cid = entry.connection_id
    _require(cid and entry.memory_id is None and entry.revision_id is None and entry.title is None)
    _require(set(entry.detail) == {"from", "to", "count"})
    count = entry.detail["count"]
    _require(type(count) is int and 0 <= count <= 30)
    source = control.space(entry.detail["from"])
    target = PERSONAL_SPACE if entry.detail["to"] == PERSONAL_SPACE.space_id else control.space(entry.detail["to"])
    _require(source != target and _space(control, cid, source.curated) == source)
    _require(_space(control, cid, target.curated) == target)
    if count:
        matching = control._connection.execute(
            "SELECT count(*) FROM space_moves WHERE connection_id=? AND from_project=? AND from_namespace=? "
            "AND to_project=? AND to_namespace=? AND undoes IS NULL AND moved_at<=?",
            (cid, source.project, source.namespace, target.project, target.namespace, entry.recorded_at))
        _require(matching.fetchone()[0] >= count)


def _head(db, key):
    row = db.execute("SELECT project,namespace,updated_at FROM memories WHERE memory_id=?", (key,)).fetchone()
    _require(row)
    return MemoryScope(*row[:2]), row[2]


def _source(entry, revision, current):
    from bio_ce.auto_memory import AUTO_SOURCE_TYPE, _category_of

    cid, host, detail = entry.connection_id, entry.host, entry.detail
    meta = revision.source.metadata
    _require(type(meta) is dict and type(meta["author"]) is dict)
    author = meta["author"]
    _require(author["kind"] == "ai" and author["host"] == host and author["connection_id"] == cid)
    reason = detail.get("reason", "")
    _require(type(reason) is str and len(reason) <= 500)
    fields = dict(author=author, host=host, connection_id=cid, reason=reason, confidence="", evidence="")
    if current is not None:
        other = author_of(current).get("connection_id") != cid
        _require(detail.get("other_author", False) is other)
    if entry.action == "retract":
        fields["kind"] = "retraction"
    else:
        fields.update(confidence=detail["confidence"], evidence=detail["evidence"])
        proposal = dict(title=revision.title, content=revision.content, confidence=fields["confidence"],
                        evidence=fields["evidence"])
        _require(type(revision.content) is str)
        if entry.action == "create":
            fields["kind"] = detail["category"]
            decision = memory_policy.decide_create(**proposal, category=fields["kind"])
        else:
            _require(detail["previous_revision_id"] == current.revision_id)
            fields["change_type"] = detail["change_type"]
            category = _category_of(current)
            if category:
                fields["kind"] = category
            decision = memory_policy.decide_update(**proposal, change_type=fields["change_type"],
                                                   current_text=f"{current.title}\n{current.content or ''}")
        _require(decision.action == memory_policy.STORE)
    return SourceProvenance(AUTO_SOURCE_TYPE, f"{host}:{cid}", fields)


def _write(control, scratch, entry, row, scope):
    cid, key = entry.connection_id, entry.memory_id
    grant = control.grant(cid)
    _require(grant.active and grant.can_write and grant.host == entry.host)
    if (grant.project, grant.namespace) == (DEFAULT_PROJECT, DEFAULT_NAMESPACE):
        _space(control, cid, scope)
    else:
        # A bound grant serves only its exact pair. It never grants moves.
        _require((grant.project, grant.namespace) == (scope.project, scope.namespace))
    revision = _row_to_revision(row, scope)
    _require(revision.memory_id == key and revision.title == entry.title)
    current = None if entry.action == "create" else scratch.read(scope, key)
    source = _source(entry, revision, current)
    options = dict(source=source, recorded_at=revision.recorded_at)
    if current is None:
        saved = scratch.add(scope, memory_id=key, title=revision.title, content=revision.content, **options)
    elif entry.action == "update":
        saved = scratch.revise(scope, key, expected_revision_id=current.revision_id,
                               title=revision.title, content=revision.content, **options)
    else:
        saved = scratch.retract(scope, key, expected_revision_id=current.revision_id, **options)
    # The store recomputes the ID, predecessor, number and canonical provenance.
    _require(saved == revision)


def _move(scratch, row, seen):
    key = row["memory_id"]
    source, target = _route(row)
    scratch.read(source, key)  # A missing, retracted or differently located head cannot move.
    _require(scratch.move(source, target, [key]) == 1)
    seen[key].update((source, target))


def _replay(control, live, scratch, paths, entries):
    seen = defaultdict(set)
    for entry in entries:
        if (entry.action, entry.outcome) == ("space-move", "moved"):
            _move_audit(control, entry)
        if (entry.action, entry.outcome) not in _WRITES:
            continue
        key = entry.memory_id
        _require(key and entry.connection_id and entry.revision_id)
        row = live.execute("SELECT * FROM revisions WHERE revision_id=?", (entry.revision_id,)).fetchone()
        _require(row and _stamp(row["recorded_at"]) <= entry.recorded_at)
        pending = paths[key]
        if entry.action == "create":
            scope = _route(pending[0])[0] if pending else _head(live, key)[0]
            _require(not pending or row["recorded_at"] <= pending[0]["moved_at"])
        else:
            # The legacy writer serialized both kinds of operation on control.
            # Each move names its source, while each revision names its parent.
            while pending and pending[0]["moved_at"] <= row["recorded_at"]:
                _move(scratch, pending.popleft(), seen)
            scope = _head(scratch._connection, key)[0]
        _write(control, scratch, entry, row, scope)
        seen[key].add(scope)
    for key, pending in paths.items():
        if not pending:
            continue
        # move() stamps the memory just before recording the history row. Only
        # this final timestamp is non-reproducible. Bound it by the adjacent writes.
        _, stamp = _head(live, key)
        lower = pending[-2]["moved_at"] if len(pending) > 1 else _head(scratch._connection, key)[1]
        _require(lower <= _stamp(stamp) <= pending[-1]["moved_at"])
        for row in pending:
            _move(scratch, row, seen)
        scratch._connection.execute("UPDATE memories SET updated_at=? WHERE memory_id=?", (stamp, key))
    return {key: frozenset((scope.project, scope.namespace) for scope in scopes) for key, scopes in seen.items()}


def _schema(db):
    return [tuple(row) for row in db.execute(
        "SELECT type,name,tbl_name,sql FROM main.sqlite_master ORDER BY type,name")
        if row[1] not in project_schema._EXPECTED]


def _index(store, scratch, trusted):
    # SQLite can merge identical FTS content into different segments. Check the
    # locked index itself in private memory. A writer cannot back up its own
    # connection, so use a separate WAL reader and bind its copy to the writer.
    with closing(backup._open_read_only(Path(store.path))) as reader:
        _require(reader.execute("PRAGMA main.journal_mode").fetchone()[0] == "wal")
        reader.backup(scratch)
    project_schema._installed(scratch)
    _require(_schema(scratch) == trusted)
    for suffix, order in (("data", "id"), ("idx", "segid,term"), ("content", "id"),
                          ("docsize", "id"), ("config", "k")):
        _same(store._connection, scratch, f"SELECT * FROM memory_fts_{suffix} ORDER BY {order}")
    scratch.execute("INSERT INTO memory_fts(memory_fts,rank) VALUES('integrity-check',1)")


def verify_memory(control, store, before, original, entries):
    """Return only the verified scopes visited by changed memories during this activation."""
    live = store._connection
    paths = _moves(control, before)
    with SQLiteMemoryStore(":memory:") as scratch:
        db = scratch._connection
        trusted = _schema(db)
        _require(not project_schema._installed(original) and _schema(original) == trusted == _schema(live))
        original.backup(db)
        _require(_schema(db) == trusted)
        try:
            visited = _replay(control, live, scratch, paths, entries)
        except MemoryErrorBase:
            raise ProjectSchemaError("The activation append could not be verified.") from None
        for name in ("memories", "revisions", "memory_fts_content", "memory_fts_docsize"):
            _same(live, db, f"SELECT rowid,* FROM {name} ORDER BY rowid")
        _same(live, db, "SELECT * FROM memory_fts_config ORDER BY k")
        if visited:
            _index(store, db, trusted)
        else:
            _same(live, db, "SELECT * FROM memory_fts_data ORDER BY id")
            _same(live, db, "SELECT * FROM memory_fts_idx ORDER BY segid,term")
    return visited
