# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""The approved additive project schema. Ordinary opens never install or repair it."""

import sqlite3

from bio_ce.storage.move_receipts import DDL as MOVE_RECEIPT_DDL
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


class ProjectSchemaError(RuntimeError):
    """Project data cannot be used safely on this store."""


# Keep each statement separate. executescript would commit the caller's transaction.
_DDL = (
    MOVE_RECEIPT_DDL,
    """CREATE TABLE state_head (
  space TEXT PRIMARY KEY, rev TEXT NOT NULL
) WITHOUT ROWID""",
    """CREATE TABLE state_revision (
  rev TEXT PRIMARY KEY, space TEXT NOT NULL, parent TEXT,
  action TEXT NOT NULL CHECK(action IN ('approve','withdraw','restore')),
  restored_from TEXT, author TEXT NOT NULL, editor TEXT NOT NULL,
  confirmed_by TEXT NOT NULL, recorded_at TEXT NOT NULL,
  impaired INTEGER NOT NULL DEFAULT 0 CHECK(impaired IN (0,1))
) WITHOUT ROWID""",
    """CREATE TABLE state_part (
  rev TEXT NOT NULL, section TEXT NOT NULL CHECK(section IN ('tasks','items')),
  pos INTEGER NOT NULL CHECK(pos>=0), fragment BLOB NOT NULL,
  memory TEXT, evidence_rev TEXT,
  invalid INTEGER NOT NULL DEFAULT 0 CHECK(invalid IN (0,1)),
  PRIMARY KEY(rev,section,pos),
  CHECK((memory IS NULL)=(evidence_rev IS NULL)),
  CHECK(section='items' OR memory IS NULL)
) WITHOUT ROWID""",
    """CREATE TABLE replacement_event (
  seq INTEGER PRIMARY KEY, operation TEXT NOT NULL, link TEXT,
  space TEXT NOT NULL, src TEXT NOT NULL, src_rev TEXT NOT NULL,
  dst TEXT, dst_rev TEXT, prior INTEGER,
  action TEXT NOT NULL CHECK(action IN ('link','cancel','reconfirm','reactivate')),
  recorded_at TEXT NOT NULL, effective_at TEXT NOT NULL,
  actor TEXT NOT NULL, confirmed_by TEXT NOT NULL,
  CHECK((dst IS NULL)=(dst_rev IS NULL)), CHECK(src<>dst)
)""",
    """CREATE TABLE replacement_current (
  src TEXT PRIMARY KEY, event_seq INTEGER, dst TEXT,
  usable INTEGER NOT NULL CHECK(usable IN (0,1)),
  CHECK(usable=0 OR (event_seq IS NOT NULL AND dst IS NOT NULL)),
  CHECK((event_seq IS NULL)=(dst IS NULL)), CHECK(src<>dst)
) WITHOUT ROWID""",
    "CREATE INDEX state_part_by_memory ON state_part(memory) WHERE memory IS NOT NULL",
    "CREATE INDEX replacement_current_by_dst ON replacement_current(dst) WHERE dst IS NOT NULL",
    "CREATE INDEX replacement_event_by_src ON replacement_event(src)",
    "CREATE INDEX replacement_event_by_dst ON replacement_event(dst) WHERE dst IS NOT NULL",
    "CREATE INDEX replacement_event_by_prior ON replacement_event(prior) WHERE prior IS NOT NULL",
    """CREATE TRIGGER state_changed AFTER UPDATE OF project,namespace,current_revision_id ON memories
WHEN OLD.project IS NOT NEW.project OR OLD.namespace IS NOT NEW.namespace
  OR OLD.current_revision_id IS NOT NEW.current_revision_id
BEGIN
  UPDATE state_part SET invalid=1 WHERE memory=OLD.memory_id AND invalid=0;
END""",
    """CREATE TRIGGER state_erased AFTER DELETE ON memories BEGIN
  UPDATE state_revision SET impaired=1 WHERE rev IN
    (SELECT rev FROM state_part WHERE memory=OLD.memory_id);
  DELETE FROM state_part WHERE memory=OLD.memory_id;
END""",
    # An incoming edge may already have been invalidated by an edit. Classify it
    # before disabling traversal. Only an actual retraction creates a new stop.
    """CREATE TRIGGER replacement_changed AFTER UPDATE OF project,namespace,current_revision_id ON memories
WHEN OLD.project IS NOT NEW.project OR OLD.namespace IS NOT NEW.namespace
  OR OLD.current_revision_id IS NOT NEW.current_revision_id
BEGIN
  INSERT INTO replacement_current(src,event_seq,dst,usable)
    SELECT OLD.memory_id,NULL,NULL,0
    WHERE OLD.current_revision_id IS NOT NEW.current_revision_id
      AND EXISTS (SELECT 1 FROM replacement_current WHERE dst=OLD.memory_id)
      AND NOT EXISTS (SELECT 1 FROM replacement_current WHERE src=OLD.memory_id)
      AND EXISTS (SELECT 1 FROM revisions WHERE memory_id=OLD.memory_id
                  AND revision_id=NEW.current_revision_id AND kind='retraction');
  UPDATE replacement_current SET event_seq=NULL,dst=NULL,usable=0
    WHERE src=OLD.memory_id AND dst IS NOT NULL
      AND OLD.current_revision_id IS NOT NEW.current_revision_id
      AND EXISTS (SELECT 1 FROM revisions WHERE memory_id=OLD.memory_id
                  AND revision_id=NEW.current_revision_id AND kind='retraction');
  UPDATE replacement_current SET usable=0
    WHERE src=OLD.memory_id OR dst=OLD.memory_id;
END""",
    """CREATE TRIGGER replacement_erased AFTER DELETE ON memories BEGIN
  DELETE FROM replacement_current WHERE src=OLD.memory_id;
  UPDATE replacement_current SET event_seq=NULL,dst=NULL,usable=0 WHERE dst=OLD.memory_id;
  UPDATE replacement_event SET prior=NULL WHERE prior IN
    (SELECT seq FROM replacement_event WHERE src=OLD.memory_id OR dst=OLD.memory_id);
  DELETE FROM replacement_event WHERE src=OLD.memory_id OR dst=OLD.memory_id;
END""",
)

_EXPECTED = {sql.split()[2]: (sql.split()[1].lower(), sql) for sql in _DDL}
_BASE = {"memories", "revisions", "memory_fts"}


def _installed(db: sqlite3.Connection) -> bool:
    """Check one snapshot. Only an entirely absent set qualifies for installation."""
    if db.execute("PRAGMA main.user_version").fetchone()[0] != 1:
        raise ProjectSchemaError("Unsupported memory store.")
    base = set()
    found = {}
    for kind, name, table, sql in db.execute("SELECT type,name,tbl_name,sql FROM main.sqlite_master"):
        key = name.lower()
        if kind == "table" and name in _BASE:
            base.add(name)
        if key in _EXPECTED:
            if key != name or key in found or (kind, sql) != _EXPECTED[key]:
                raise ProjectSchemaError("Incompatible project schema.")
            found[key] = (kind, sql)
        elif table.lower() in _EXPECTED:
            raise ProjectSchemaError("Unexpected project schema object.")
    if base != _BASE:
        raise ProjectSchemaError("Incomplete memory store.")
    if any(row[0].lower() in _EXPECTED or row[0].lower() in _BASE
           for row in db.execute("SELECT name FROM sqlite_temp_master")):
        raise ProjectSchemaError("A temporary object hides the project store.")
    if found and found != _EXPECTED:
        raise ProjectSchemaError("Incomplete project schema.")
    return bool(found)


def ensure_schema(store: SQLiteMemoryStore, *, initialize: bool = False) -> None:
    """Validate by default. Creation requires the caller's explicit migration and verified backup.

    The store joins an enclosing together() block. A savepoint also protects callers
    that handle an installation failure before leaving their own transaction.
    """
    try:
        write = initialize is True and not store.read_only
        transaction = store._write_transaction if write else store._read_transaction
        with transaction():
            db = store._connection
            if _installed(db):
                return
            if not write:
                raise ProjectSchemaError("Project schema is not installed.")
            db.execute("SAVEPOINT install_projects")
            try:
                for statement in _DDL:
                    db.execute(statement)
                if not _installed(db):
                    raise ProjectSchemaError("Project schema was not installed.")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK TO install_projects")
                    db.execute("RELEASE install_projects")
                raise
            db.execute("RELEASE install_projects")
    except ProjectSchemaError:
        raise
    except (sqlite3.Error, OSError, RuntimeError):
        raise ProjectSchemaError("Project schema could not be verified.") from None
