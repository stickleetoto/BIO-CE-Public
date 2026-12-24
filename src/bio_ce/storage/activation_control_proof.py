# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Verify the control rows that a still-running legacy server can change."""

from itertools import zip_longest
import json
import re

from bio_ce import flag_cutover
from bio_ce.authorship import OTHER_HOST, client_matches, normalized_client_name
from bio_ce.control_store import DEFAULT_NAMESPACE, DEFAULT_PROJECT, _audit, _note_text, _space_name, check_space_text
from bio_ce.core.models import normalize_timestamp
from bio_ce.spaces import PERSONAL_SPACE, PROJECT_PREFIX, is_reserved_name, normalize_space_name, slugify
from bio_ce.storage.project_schema import ProjectSchemaError


def _require(condition):
    if not condition:
        raise ProjectSchemaError("The activation append could not be verified.")


def _timestamp(value):
    _require(type(value) is str and value == normalize_timestamp(value, "recorded_at"))


def _tail(db, before, query):
    # The control backup is vacuumed. Compare every original column in order,
    # without relying on the implicit rowid values themselves.
    rows = db.execute(query)
    for old in before.execute(query):
        _require(next(rows) == old)
    return rows


def _spaces(db, before):
    names = {normalize_space_name(row[0]) for row in before.execute("SELECT alias FROM space_aliases")}
    taken = set()
    for project, name, archived in before.execute("SELECT project,display_name,archived_at FROM spaces"):
        if archived is None:
            names.add(normalize_space_name(name))
        if project.startswith(PROJECT_PREFIX):
            taken.add(project[len(PROJECT_PREFIX):])
    for row in _tail(db, before, "SELECT * FROM spaces ORDER BY rowid"):
        name = row["display_name"]
        _require(row["kind"] == "project" and row["archived_at"] is None and row["recall"] is None)
        _require(re.fullmatch(r"space_[0-9a-f]{12}", row["space_id"]))
        _require(_space_name(name) == name and not is_reserved_name(name))
        key = normalize_space_name(name)
        slug = slugify(name, taken)
        _require(key not in names and row["project"] == PROJECT_PREFIX + slug)
        _timestamp(row["created_at"])
        description = row["description"]
        if description is not None:
            _require(type(description) is str and 0 < len(description) <= 200
                     and description == " ".join(description.split()))
            check_space_text(description)
        taken.add(slug)
        names.add(key)


def _client(control, cid, name, raw):
    grant = control.grant(cid)
    _require(grant.active)
    note = json.loads(raw)
    _require(type(note) is dict and set(note) == {"at", "name", "version"}
             and raw == json.dumps(note, ensure_ascii=False, sort_keys=True))
    _timestamp(note["at"])
    for field, limit in (("name", 128), ("version", 64)):
        text = note[field]
        # v1.2 trims first, then clips. The final clipped character can be a space.
        _require(type(text) is str and _note_text(text + ("x" if len(text) == limit else ""), limit) == text)
    if grant.host != OTHER_HOST:
        _require(name == "mismatch_client" and not client_matches(grant.host, note["name"]))
    elif name == "other_client":
        first = json.loads(control.connection_notes(cid)["first_client"])
        _require(normalized_client_name(first["name"]) != normalized_client_name(note["name"]))
    else:
        _require(name == "first_client")


def _settings(control, before):
    # The marker itself is authenticated by the original receipt, not this list.
    db = control._connection
    query = "SELECT * FROM app_settings WHERE key IS NOT ? ORDER BY rowid"
    live = db.execute(query, (flag_cutover.KEY,))
    for row in before.execute(query, (flag_cutover.KEY,)):
        _require(next(live) == row)
    for key, value, updated in live:
        _timestamp(updated)
        kind, middle, last = key.split(".")
        if kind == "brake":
            _require(middle in ("edit", "retract") and control.grant(last).can_write)
            _timestamp(value)
        else:
            _require(kind == "connection")
            _client(control, middle, last, value)


def _prepared_change(before, original, row, action):
    """The writer can commit a revision and its audit just before preparation, then close the flag."""
    key, rev, cid = row["memory_id"], row["closed_revision_id"], row["closed_by"]
    head = original.execute(
        "SELECT r.* FROM revisions r JOIN memories m ON r.memory_id=m.memory_id "
        "AND r.revision_id=m.current_revision_id WHERE m.memory_id=? AND r.revision_id=?",
        (key, rev)).fetchone()
    _require(head and head["previous_revision_id"] and head["recorded_at"] >= row["created_at"])
    _require(head["kind"] == ("revision" if action == "update" else "retraction"))
    audit, = before.execute("SELECT * FROM audit_log WHERE memory_id=? AND revision_id=?", (key, rev))
    entry = _audit(audit)
    _require(entry.connection_id == cid and entry.action == action and entry.title == head["title"])
    _require(entry.outcome == ("updated" if action == "update" else "retracted"))
    _require(head["recorded_at"] <= entry.recorded_at <= row["closed_at"])
    _require(head["source_ref"] == f"{entry.host}:{cid}")
    author = json.loads(head["source_metadata_json"])["author"]
    _require(author["kind"] == "ai" and author["host"] == entry.host and author["connection_id"] == cid)


def _flag_change(control, before, original, old, row, visited, writes):
    key = old["memory_id"]
    _require(old["status"] == "open")
    closure = ("status", "closed_at", "closed_by", "closed_revision_id")
    asked = ("asked_at", "asked_by")
    _require(all(old[name] == row[name] for name in old.keys() if name not in closure + asked))
    location = original.execute(
        "SELECT project,namespace FROM memories WHERE memory_id=?", (key,)).fetchone()
    scope = (old["project"], old["namespace"])
    _require(location and (tuple(location) == scope or scope in visited.get(key, ())))
    _require(original.execute("SELECT 1 FROM revisions WHERE revision_id=? AND memory_id=?",
                              (old["revision_id"], key)).fetchone())
    if any(old[name] != row[name] for name in asked):
        _timestamp(row["asked_at"])
        _require(scope in control.readable_scopes(row["asked_by"]))
    if row["status"] == "open":
        _require(all(old[name] == row[name] for name in closure))
        return
    cid = row["closed_by"]
    _timestamp(row["closed_at"])
    grant = control.grant(cid)
    _require(grant.can_write and scope in control.readable_scopes(cid))
    if (grant.project, grant.namespace) == (DEFAULT_PROJECT, DEFAULT_NAMESPACE):
        space = PERSONAL_SPACE if scope == (PERSONAL_SPACE.project, PERSONAL_SPACE.namespace) else (
            control.space_for_project(scope[0]))
        _require(space and control.space_access(cid, space) == (True, True))
    revision = row["closed_revision_id"]
    if row["status"] == "kept":
        _require(revision is None)
    else:
        action = {"fixed": "update", "retracted": "retract"}[row["status"]]
        if (key, cid, action, revision) not in writes:
            _prepared_change(before, original, row, action)


def _flags(control, before, original, visited, entries):
    db = control._connection
    writes = {(e.memory_id, e.connection_id, e.action, e.revision_id)
              for e in entries if (e.action, e.outcome) in (("update", "updated"), ("retract", "retracted"))}
    query = "SELECT * FROM memory_flags ORDER BY flag_id"
    opened = set()
    for old, row in zip_longest(before.execute(query), db.execute(query)):
        _require(old is not None and row is not None)
        if old["status"] == "open":
            opened.add(old["flag_id"])
        if old != row:
            _flag_change(control, before, original, old, row, visited, writes)
    upper = flag_cutover._upper(before)
    _require(upper == flag_cutover._upper(db))
    return flag_cutover.Boundary(upper, frozenset(opened)).encode()


def verify_control(control, before, original, visited, entries):
    """Check every changed row, including writes whose optional audit has not committed yet."""
    db = control._connection
    _spaces(db, before)
    _settings(control, before)
    boundary = _flags(control, before, original, visited, entries)
    seen = set()
    for entry in entries:
        if (entry.action, entry.outcome) == ("space-create", "created"):
            _require(entry.memory_id is None and entry.revision_id is None and entry.title is None)
            _require(set(entry.detail) == {"space_id"})
            space = control.space(entry.detail["space_id"])
            _require(space.kind == "project" and space.archived_at is None)
            claim = ("space", space.space_id)
        elif (entry.action, entry.outcome) == ("flag", "kept"):
            _require(entry.memory_id and entry.revision_id is None and entry.title is None and not entry.detail)
            _require(db.execute("SELECT 1 FROM memory_flags WHERE memory_id=? AND status='kept' AND closed_by=?",
                                (entry.memory_id, entry.connection_id)).fetchone())
            claim = ("kept", entry.memory_id)
        else:
            continue
        _require(claim not in seen)
        seen.add(claim)
    return boundary
