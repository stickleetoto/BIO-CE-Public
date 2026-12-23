# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Connection grants, AI write audit log, and the review queue.

This lives in its own SQLite file beside the memory database so the memory
schema (and v0.2 databases, backups, and restore) stays unchanged. Each AI host
connection holds a random token; only its SHA-256 hash is stored here. The MCP
server re-reads the grant on every call, so a mode change or revocation in the
desktop app applies to connections that are already running.

Each grant is bound to exactly one memory scope (project and namespace) when
it is created. Servers and hooks take their scope from the authenticated grant;
a scope string supplied by a host never widens what a connection can reach.

Trust boundary: any program running as the same Windows user can read the
host configuration that contains the token and can open these files directly.
The grant protects against an AI host doing more than the user allowed through
BIO CE's tools; it is not protection against local malware.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import sqlite3
import threading
from typing import Any, Iterator, Mapping
from urllib.parse import quote

from bio_ce.db_diagnostics import watched
from bio_ce.storage import sidecars

from bio_ce.spaces import (
    GENERAL_SPACE_ID,
    PERSONAL_SPACE,
    PERSONAL_SPACE_ID,
    PROJECT_PREFIX,
    Space,
    folder_key,
    is_reserved_name,
    normalize_space_name,
    normalize_folder,
    slugify,
)


MODE_READ_ONLY = "read_only"
MODE_AUTO_MEMORY = "auto_memory"
MODE_PAUSED = "paused"
MODES = (MODE_READ_ONLY, MODE_AUTO_MEMORY, MODE_PAUSED)
MODE_LABELS = {
    MODE_READ_ONLY: "Read only",
    MODE_AUTO_MEMORY: "Auto memory",
    MODE_PAUSED: "Paused",
}

DEFAULT_PROJECT = "bio-ce-personal"
DEFAULT_NAMESPACE = "default"

REVIEW_PENDING = "pending"
REVIEW_APPROVED = "approved"
REVIEW_REJECTED = "rejected"
REVIEW_FAILED = "failed"

_SCHEMA_VERSION = 2
_SCOPE_COLUMNS = (
    ("project", f"TEXT NOT NULL DEFAULT '{DEFAULT_PROJECT}'"),
    ("namespace", f"TEXT NOT NULL DEFAULT '{DEFAULT_NAMESPACE}'"),
)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS connections (
    connection_id TEXT PRIMARY KEY,
    host TEXT NOT NULL,
    token_sha256 TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('read_only', 'auto_memory', 'paused')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    revoked_at TEXT
);
CREATE TABLE IF NOT EXISTS audit_log (
    entry_id INTEGER PRIMARY KEY AUTOINCREMENT,
    recorded_at TEXT NOT NULL,
    connection_id TEXT,
    host TEXT NOT NULL,
    action TEXT NOT NULL,
    outcome TEXT NOT NULL,
    memory_id TEXT,
    revision_id TEXT,
    title TEXT,
    detail_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS audit_log_recent ON audit_log (recorded_at DESC);
CREATE TABLE IF NOT EXISTS review_queue (
    review_id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    connection_id TEXT,
    host TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('create', 'update', 'retract')),
    memory_id TEXT,
    expected_revision_id TEXT,
    title TEXT NOT NULL,
    content TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    review_reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'rejected', 'failed')),
    resolved_at TEXT,
    resolution TEXT
);
CREATE INDEX IF NOT EXISTS review_queue_status ON review_queue (status, created_at);
"""
# v0.4.2 tables. Added at the same user_version: v0.4.0 and v0.4.1 only run CREATE TABLE IF NOT EXISTS for
# their own tables and ignore these, so a rollback keeps working.
_SCHEMA_V042 = """
CREATE TABLE IF NOT EXISTS spaces (
    space_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('general', 'project')),
    project TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    archived_at TEXT
);
CREATE TABLE IF NOT EXISTS space_folders (
    space_id TEXT NOT NULL,
    folder_key TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY (space_id, folder_key)
);
CREATE TABLE IF NOT EXISTS connection_spaces (
    connection_id TEXT NOT NULL,
    space_id TEXT NOT NULL,
    can_read INTEGER NOT NULL DEFAULT 1,
    can_write INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (connection_id, space_id)
);
CREATE TABLE IF NOT EXISTS connection_settings (
    connection_id TEXT PRIMARY KEY,
    save_mode TEXT NOT NULL DEFAULT 'curated' CHECK (save_mode IN ('curated', 'collect')),
    default_space_id TEXT NOT NULL DEFAULT 'general',
    all_projects INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS inbox_usage (
    memory_id TEXT PRIMARY KEY,
    first_seen TEXT NOT NULL,
    last_used_at TEXT,
    hit_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS curation_items (
    item_id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('discard')),
    memory_ids_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'kept', 'cleanup_pending', 'discarded', 'failed')),
    decided_at TEXT,
    due_at TEXT
);
CREATE INDEX IF NOT EXISTS curation_items_status ON curation_items (status, due_at);
CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""
# v0.4.3 tables (V1 approved: two tables, same user_version). Older versions never read them, so rollback works.
_SCHEMA_V043 = """
CREATE TABLE IF NOT EXISTS import_batches (
    batch_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    source TEXT NOT NULL,
    default_space_id TEXT NOT NULL,
    stage TEXT NOT NULL DEFAULT 'inbox',
    counts_json TEXT NOT NULL DEFAULT '{}',
    memory_ids_json TEXT NOT NULL DEFAULT '[]',
    review_ids_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'partial' CHECK (status IN ('complete', 'partial', 'undone')),
    undone_at TEXT
);
CREATE TABLE IF NOT EXISTS curation_proposals (
    proposal_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_at TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('merge', 'promote', 'update_existing')),
    space_id TEXT NOT NULL,
    memory_ids_json TEXT NOT NULL,
    target_memory_id TEXT,
    target_revision_id TEXT,
    draft_title TEXT NOT NULL,
    draft_content TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    batch_id TEXT,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected', 'stale')),
    decided_at TEXT,
    signature TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS curation_proposals_status ON curation_proposals (status, run_at);
CREATE INDEX IF NOT EXISTS curation_proposals_signature ON curation_proposals (signature);
"""
# v0.4.5 capture candidates (design R2 §11.1, owner 2026-11-21 "추가 전용", same user_version as the v0.4.3 tables
# and the v0.4.5 list index). Older versions never read them, so a rollback keeps working (test_capture_rollback).
_SCHEMA_V045 = """
CREATE TABLE IF NOT EXISTS capture_candidates (
    candidate_id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    host TEXT NOT NULL,
    session_id TEXT NOT NULL DEFAULT '',
    record_ref TEXT NOT NULL DEFAULT '',
    said_at TEXT,
    space_id TEXT NOT NULL DEFAULT 'general',
    rule_id TEXT NOT NULL,
    category TEXT NOT NULL,
    evidence TEXT NOT NULL DEFAULT 'user_stated',
    title TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL DEFAULT '',
    quote TEXT NOT NULL DEFAULT '',
    flags_json TEXT NOT NULL DEFAULT '[]',
    related_memory_id TEXT,
    related_revision_id TEXT,
    seen_count INTEGER NOT NULL DEFAULT 1,
    signature TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'held'
        CHECK (status IN ('held', 'pending', 'approved', 'rejected', 'expired', 'duplicate')),
    expires_at TEXT,
    decided_at TEXT,
    result_memory_id TEXT,
    result_revision_id TEXT
);
CREATE INDEX IF NOT EXISTS capture_candidates_status ON capture_candidates (status, created_at);
CREATE INDEX IF NOT EXISTS capture_candidates_signature ON capture_candidates (signature);
CREATE UNIQUE INDEX IF NOT EXISTS capture_candidates_once ON capture_candidates (signature);
CREATE TABLE IF NOT EXISTS capture_metrics (
    day TEXT NOT NULL, key TEXT NOT NULL, value INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (day, key)
);
CREATE TABLE IF NOT EXISTS capture_files (
    file_key TEXT PRIMARY KEY,
    host TEXT NOT NULL,
    session_id TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'active' CHECK (state IN ('active', 'skipped', 'unknown_format')),
    skip_reason TEXT NOT NULL DEFAULT '',
    read_offset INTEGER NOT NULL DEFAULT 0,
    last_assistant_offset INTEGER,
    head_sha256 TEXT NOT NULL DEFAULT '',
    size_seen INTEGER NOT NULL DEFAULT 0,
    last_growth_at TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS capture_repeats (
    signature TEXT NOT NULL, host TEXT NOT NULL, session_id TEXT NOT NULL, said_at TEXT NOT NULL,
    length INTEGER NOT NULL, PRIMARY KEY (signature, host, session_id)
);
"""
# LLM-only stage 1 (owner 2026-11-22): the person's "wrong" mark on a memory, added only (user_version stays 2; an
# older BIO CE never reads it). Owner, dev9 review: a mark stays in force until it is resolved — a new revision does
# not end it — and the row says how and by whom: ``cleared`` (the person took it off), ``kept`` (an AI recorded that
# the user said it is right), ``fixed`` (an AI replaced it with ``closed_revision_id``), ``retracted``. No note
# (owner: no note field). ``revision_id``: the revision marked. ``asked_*``: when and by which connection an AI asked.
# (dev9's shape of this table, never installed anywhere, is not carried over.)
_SCHEMA_FLAGS = """
CREATE TABLE IF NOT EXISTS memory_flags (
    flag_id INTEGER PRIMARY KEY AUTOINCREMENT,
    memory_id TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    project TEXT NOT NULL,
    namespace TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'cleared', 'kept', 'fixed', 'retracted')),
    created_at TEXT NOT NULL,
    closed_at TEXT,
    closed_by TEXT,
    closed_revision_id TEXT,
    asked_at TEXT,
    asked_by TEXT
);
CREATE INDEX IF NOT EXISTS memory_flags_open ON memory_flags(status, memory_id);
"""
# LLM-only stage 2 (owner approval 2026-11-24, item F; design §9 lists these tables): one row per bulk revert (or
# its undo) and one per memory it changed, so the batch can be undone as a whole. Ids and actions only, no text.
_SCHEMA_BULK = """
CREATE TABLE IF NOT EXISTS bulk_reverts (
    batch_id TEXT PRIMARY KEY,
    connection_id TEXT,
    period_start TEXT,
    period_end TEXT,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('running', 'done')),
    undoes TEXT,
    undone_by TEXT,
    skipped INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS bulk_revert_items (
    batch_id TEXT NOT NULL,
    memory_id TEXT NOT NULL,
    project TEXT NOT NULL,
    namespace TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('revert', 'retract', 'restore')),
    before_revision_id TEXT NOT NULL,
    made_revision_id TEXT NOT NULL,
    target_revision_id TEXT,
    PRIMARY KEY (batch_id, memory_id)
);
"""
# v0.5 V2 (owner 2026-11-24; BIO_CE_V05_MODEL.md §6): spaces as the classification. Added only (user_version stays
# 2): two columns on spaces (description, recall — NULL means the kind's default: General always, a project space
# relevant, so a space an older version adds is a project space) and two tables. Older versions read spaces by
# column name and insert with their own columns, so a rollback keeps working.
_SCHEMA_V05 = """
CREATE TABLE IF NOT EXISTS space_aliases (
    space_id TEXT NOT NULL,
    alias TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (space_id, alias)
);
CREATE TABLE IF NOT EXISTS space_moves (
    move_id TEXT PRIMARY KEY,
    memory_id TEXT NOT NULL,
    from_project TEXT NOT NULL,
    from_namespace TEXT NOT NULL,
    to_project TEXT NOT NULL,
    to_namespace TEXT NOT NULL,
    connection_id TEXT,
    moved_at TEXT NOT NULL,
    undoes TEXT,
    undone_by TEXT
);
CREATE INDEX IF NOT EXISTS space_moves_memory ON space_moves(memory_id, moved_at);
CREATE TABLE IF NOT EXISTS migration_items (
    batch_id TEXT NOT NULL,
    memory_id TEXT NOT NULL,
    project TEXT NOT NULL,
    namespace TEXT NOT NULL,
    kind TEXT NOT NULL,
    made_revision_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (batch_id, memory_id)
);
"""
_SPACE_COLUMNS = (("description", "TEXT"), ("recall", "TEXT"))
RECALL_ALWAYS = "always"
RECALL_RELEVANT = "relevant"
FLAG_CLOSINGS = ("cleared", "kept", "fixed", "retracted")
# v0.5 V1 brakes (owner 2026-11-24): per connection, within BRAKE_WINDOW; the next change past the limit is refused
# and trips the brake, which only a person releases (O2 for retractions, M2 for other authors' memories).
BRAKE_RETRACT = "retract"
BRAKE_EDIT = "edit"
BRAKES = (BRAKE_RETRACT, BRAKE_EDIT)
BRAKE_LIMITS = {BRAKE_RETRACT: 3, BRAKE_EDIT: 5}
BRAKE_WINDOW_MINUTES = 10
# v0.5 V5: conversation capture's keys and ranking are gone with it (its app_settings rows stay, unread).


SAVE_CURATED = "curated"
SAVE_COLLECT = "collect"
SAVE_MODES = (SAVE_CURATED, SAVE_COLLECT)
PRE_UPGRADE_SNAPSHOT = "control.before-0.4.2.sqlite3"
CURATION_PENDING = "pending"
CURATION_KEPT = "kept"
CURATION_CLEANUP_PENDING = "cleanup_pending"
CURATION_DISCARDED = "discarded"
CURATION_FAILED = "failed"
RESTORE_KEEP_DAYS = 7
PERSONAL_ENABLED_KEY = "personal_enabled"
UI_LANGUAGE_KEY = "ui_language"  # v0.4.4: app_settings row, no schema change
UI_LANGUAGES = ("auto", "en", "ko")
AUTO_BACKUP_KEEP_KEY = "auto_backup_keep"  # v0.4.4 §7.2: app_settings row, no schema change
AUTO_BACKUP_KEEP = (10, 1, 100)  # default, lowest, highest
BUSY_TIMEOUT_MS = 5000  # every connection's wait for a lock (PRAGMA busy_timeout below)
# Owner 2026-12-08 (A): the MCP server's per-call check waits this long per try for a lock (it retries, bounded).
CHECK_BUSY_MS = 100
# Connection notes (app_settings "connection.<id>.<name>", v1.2): the clients that used it (E1) and an uninstall's
# token block (B).
NOTE_TOKEN_BLOCKED = "token_blocked"
CLIENT_NOTES = ("first_client", "other_client", "mismatch_client")
NOTE_USED = "used"  # the client notes were cleared (E2), but the connection had been used
HUB_VIEW_KEY = "hub_view"  # v0.4.4 F4: the memory screen's filters and sort, an app_settings row (JSON)
HUB_VIEW = {"source": ("any", "added", "imported", "ai"), "host": ("any", "codex", "claude", "claude_desktop"),
            "period": ("any", "7d", "30d", "1y"), "sensitive": ("any", "only"), "sort": ("changed", "created", "title")}
# The only control tables a restore reads from the backup's pair file. Everything else (connections, their space
# permissions and settings, the audit log, the review queue, app_settings) keeps its current rows.
# memory_flags (owner 2026-11-24 item 4): the "wrong" marks open in the backup come back with the memories they
# mark, so a restored memory is not recalled again and its question waits again; the current file's decision wins.
# v0.5 V2: space_aliases too (spaces' description and recall come with their rows); space_moves are not restored
# (like the activity log, the current file's moves stay; M18).
RESTORED_FROM_BACKUP = ("spaces", "space_folders", "inbox_usage", "curation_items", "memory_flags", "space_aliases")
# Inbox settings (D7, R2-1): defaults and the ranges the user may choose from.
INBOX_SETTINGS = {
    "inbox_expire_days": (30, 7, 365),   # unused this long -> proposed for discarding
    "inbox_wait_days": (7, 1, 30),       # then discarded unless the user keeps it
    "file_content_limit": (2000, 200, 2000),  # title + content of file-derived text; may only be lowered
}


class ControlStoreError(RuntimeError):
    """The control database could not be used safely."""


class ControlStoreBusy(ControlStoreError):
    """Another connection holds the control file write-locked, and this write did not wait (v1.2: note_client)."""


class AccessDenied(ControlStoreError):
    """The caller's connection is unknown, revoked, paused, or lacks permission."""


@dataclass(frozen=True, slots=True)
class Grant:
    connection_id: str
    host: str
    mode: str
    created_at: str
    updated_at: str
    revoked_at: str | None
    project: str = DEFAULT_PROJECT
    namespace: str = DEFAULT_NAMESPACE

    @property
    def active(self) -> bool:
        return self.revoked_at is None

    @property
    def can_read(self) -> bool:
        return self.active and self.mode in (MODE_READ_ONLY, MODE_AUTO_MEMORY)

    @property
    def can_write(self) -> bool:
        return self.active and self.mode == MODE_AUTO_MEMORY


@dataclass(frozen=True, slots=True)
class AuditEntry:
    entry_id: int
    recorded_at: str
    connection_id: str | None
    host: str
    action: str
    outcome: str
    memory_id: str | None
    revision_id: str | None
    title: str | None
    detail: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class ReviewItem:
    review_id: int
    created_at: str
    connection_id: str | None
    host: str
    kind: str
    memory_id: str | None
    expected_revision_id: str | None
    title: str
    content: str | None
    metadata: Mapping[str, Any]
    review_reason: str
    status: str
    resolved_at: str | None
    resolution: str | None


@dataclass(frozen=True, slots=True)
class CaptureCandidate:
    candidate_id: int
    created_at: str
    host: str
    session_id: str
    record_ref: str
    said_at: str | None
    space_id: str
    rule_id: str
    category: str
    evidence: str
    title: str
    content: str
    quote: str
    flags: tuple[str, ...]
    related_memory_id: str | None
    related_revision_id: str | None
    seen_count: int
    signature: str
    status: str
    expires_at: str | None
    decided_at: str | None
    result_memory_id: str | None
    result_revision_id: str | None


def control_database_for(memory_database: str | Path) -> Path:
    """The control file sits beside the memory database it governs."""
    path = Path(memory_database).expanduser().resolve()
    return path.with_name("control.sqlite3")


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _new_token(prefix: str = "") -> str:
    token = prefix + secrets.token_urlsafe(32)
    while token.startswith("-"):  # tokens travel as command-line values in host hook settings
        token = prefix + secrets.token_urlsafe(32)
    return token


def _note_text(value: Any, limit: int) -> str:
    """A client's name or version as a note: text only, no control characters, cut to ``limit``."""
    if not isinstance(value, str):
        return ""
    return "".join(char for char in value if ord(char) >= 32 and ord(char) != 127).strip()[:limit]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


class ControlStore:
    """Small SQLite store shared by the desktop app, MCP servers, and hooks."""

    def __init__(self, path: str | Path, *, read_only: bool = False) -> None:
        self.path = Path(path).expanduser().resolve()
        self.read_only = read_only
        self._lock = threading.RLock()
        self._held = 0
        # D-127 (owner 2026-11-22): the same check as the memories file, for readers and writers alike.
        self._session = sidecars.check(self.path, writable=not read_only)
        if read_only:
            # D-111 (owner 2026-11-22): a reader (a session hook) takes no write lock. Every open used to run the
            # schema statements in a write transaction, so under load a hook waited out busy_timeout behind
            # another writer and failed. Only a file already at this version is opened so; see for_reading().
            if not self.path.is_file():
                raise ControlStoreError("BIO CE control database does not exist.")
            self._connection = sqlite3.connect(
                f"file:{quote(self.path.as_posix(), safe='/:')}?mode=ro", uri=True, timeout=5.0,
                isolation_level=None, check_same_thread=False)
            self._connection.row_factory = sqlite3.Row
            self._connection.execute("PRAGMA busy_timeout = 5000")
            version = int(self._connection.execute("PRAGMA user_version").fetchone()[0])
            tables = {row[0] for row in self._connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'")}
            if version != _SCHEMA_VERSION or not {"connection_settings", "memory_flags"} <= tables:
                self._connection.close()
                raise ControlStoreError("BIO CE control database is not at this version yet.")
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._open_writable()
        except BaseException:
            # Owner 2026-12-08 (A (다)): an open that fails (the file stayed locked past busy_timeout) closes what it
            # opened, so no handle stays on control.sqlite3 until garbage collection and no session record is left
            # behind as if a writer still ran.
            connection = getattr(self, "_connection", None)
            if connection is not None:
                connection.close()
            if self._session is not None:
                self._session.end()
                self._session = None
            raise

    def _open_writable(self) -> None:
        self._connection = sqlite3.connect(
            str(self.path), timeout=5.0, isolation_level=None, check_same_thread=False
        )
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA busy_timeout = 5000")
        self._connection.execute("PRAGMA journal_mode = WAL")
        self._connection.execute("PRAGMA synchronous = FULL")
        # Deleted rows (for example titles of discarded inbox items) are overwritten, not just unlinked.
        self._connection.execute("PRAGMA secure_delete = ON")
        version = int(self._connection.execute("PRAGMA user_version").fetchone()[0])
        if version not in (0, 1, _SCHEMA_VERSION):
            raise ControlStoreError("BIO CE control database has an unsupported version.")
        self._snapshot_before_upgrade()
        # Every statement is idempotent, so concurrent first opens are safe.
        self._connection.executescript(_SCHEMA)
        self._connection.executescript(_SCHEMA_V042)
        self._connection.executescript(_SCHEMA_V043)
        self._connection.executescript(_SCHEMA_V045)
        self._connection.executescript(_SCHEMA_FLAGS)
        self._connection.executescript(_SCHEMA_BULK)
        self._connection.executescript(_SCHEMA_V05)
        with self._write():
            have = {row["name"] for row in self._connection.execute("PRAGMA table_info(spaces)")}
            for column, definition in _SPACE_COLUMNS:
                if column not in have:
                    self._connection.execute(f"ALTER TABLE spaces ADD COLUMN {column} {definition}")
            self._connection.execute(
                "INSERT OR IGNORE INTO spaces (space_id, kind, project, display_name, created_at) "
                "VALUES (?, 'general', ?, 'General', ?)",
                (GENERAL_SPACE_ID, DEFAULT_PROJECT, _now()),
            )
            self._ensure_connection_defaults()
            # v1 grants predate scope binding; the desktop app only ever granted the personal scope.
            existing = {row["name"] for row in self._connection.execute("PRAGMA table_info(connections)")}
            for column, definition in _SCOPE_COLUMNS:
                if column not in existing:
                    self._connection.execute(f"ALTER TABLE connections ADD COLUMN {column} {definition}")
            self._connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
        if self._session is not None:
            self._session.opened(self._connection)

    def close(self) -> None:
        with self._lock:
            session, self._session = getattr(self, "_session", None), None
            if session is not None:  # D-127 a: a normal close leaves no -wal behind (recorded)
                session.checkpoint(self._connection, "TRUNCATE", wait=False)
            self._connection.close()
            if session is not None:
                session.end()

    def _snapshot_before_upgrade(self) -> None:
        """Copy an existing pre-0.4.2 control file once, before the v0.4.2 tables are added."""
        tables = {row[0] for row in self._connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "connections" not in tables or "spaces" in tables:
            return
        target = self.path.with_name(PRE_UPGRADE_SNAPSHOT)
        if target.exists():
            return
        temporary = self.path.with_name(f".{PRE_UPGRADE_SNAPSHOT}.{secrets.token_hex(4)}.tmp")
        try:
            destination = sqlite3.connect(str(temporary))
            try:
                self._connection.backup(destination)
                destination.execute("PRAGMA journal_mode = DELETE")
            finally:
                destination.close()
            os.rename(temporary, target)  # refuses an existing file: another process made it first
        except (OSError, sqlite3.Error):
            pass  # the snapshot is a safety copy; the upgrade itself only adds tables
        finally:
            temporary.unlink(missing_ok=True)

    def _ensure_connection_defaults(self) -> None:
        """Every connection gets General access and curated saving unless it already has settings. Idempotent.

        The connection's mode stays the outer switch: Read only never writes and Paused never reads, whatever these
        rows say. A row only narrows what the mode allows.
        """
        stamp = _now()
        self._connection.execute(
            "INSERT OR IGNORE INTO connection_spaces (connection_id, space_id, can_read, can_write) "
            "SELECT connection_id, ?, 1, 1 FROM connections", (GENERAL_SPACE_ID,))
        self._connection.execute(
            "INSERT OR IGNORE INTO connection_settings (connection_id, save_mode, default_space_id, all_projects, "
            "updated_at) SELECT connection_id, 'curated', ?, 1, ? FROM connections", (GENERAL_SPACE_ID, stamp))

    def checkpoint(self) -> bool:
        """Fold the write-ahead log into the file and empty it; False while another process holds a snapshot."""
        with self._lock:
            if getattr(self, "_session", None) is not None:  # D-127: every change to the file is recorded
                return self._session.checkpoint(self._connection, "TRUNCATE")
            row = self._connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        return row is not None and int(row[0]) == 0

    @classmethod
    def for_reading(cls, path: str | Path) -> "ControlStore":
        """A reader's connection (D-111): read-only when the file is at this version; otherwise (an older file right
        after an upgrade, before the app or a server opened it) the usual open, which brings it up to date."""
        try:
            return cls(path, read_only=True)
        except (ControlStoreError, sqlite3.Error):
            return cls(path)

    def __enter__(self) -> "ControlStore":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    @contextmanager
    def held_write(self) -> Iterator[None]:
        """One control-file write transaction around a change to the memories file and its audit entry.

        The control write lock is taken first, so when control.sqlite3 stays locked past busy_timeout the caller
        fails before the memories file is touched ("nothing was changed" stays true). Writes inside the block join
        this transaction; an exception rolls all of them back. The memories write itself commits on its own file, so
        only a failure of this final commit (disk error) can still leave a stored memory without its audit entry.
        """
        with self._write():
            self._held += 1
            try:
                yield
            finally:
                self._held -= 1

    @contextmanager
    def _write(self) -> Iterator[None]:
        if getattr(self, "read_only", False):
            raise ControlStoreError("This BIO CE control connection is read-only.")
        with watched(self.path, "control.write"), self._lock:  # D-114 a: serious SQLite errors are recorded
            if getattr(self, "_held", 0):
                yield  # part of an outer held_write(): it commits or rolls back
                return
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                yield
                self._connection.commit()
            except BaseException:
                # A denied COMMIT can leave the transaction active. Never let
                # another request inherit pending rows or a reserved lock.
                if self._connection.in_transaction:
                    try:
                        self._connection.rollback()
                    except BaseException:
                        self._connection.close()
                        raise
                raise
            if getattr(self, "_session", None) is not None:
                self._session.after_commit(self._connection)

    # Grants ---------------------------------------------------------------

    def create_grant(
        self,
        host: str,
        *,
        mode: str = MODE_READ_ONLY,
        project: str = DEFAULT_PROJECT,
        namespace: str = DEFAULT_NAMESPACE,
        token_prefix: str = "",
    ) -> tuple[Grant, str]:
        """Create a connection bound to one scope and return it with its one-time plaintext token.

        ``token_prefix`` (v1.2, owner 2026-12-07): the "Other AI tool" connections' tokens start with a local-token
        prefix, so a later server can tell a local token and refuse it. The other connections' tokens have none."""
        _validate_mode(mode)
        if not project or not namespace:
            raise ValueError("a connection must be bound to a project and namespace")
        connection_id = f"conn_{secrets.token_hex(8)}"
        token = _new_token(token_prefix)
        stamp = _now()
        with self._write():
            self._connection.execute(
                "INSERT INTO connections (connection_id, host, token_sha256, mode, created_at, updated_at, "
                "revoked_at, project, namespace) VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?)",
                (connection_id, host, hash_token(token), mode, stamp, stamp, project, namespace),
            )
            self._ensure_connection_defaults()
        return self.grant(connection_id), token

    def grant(self, connection_id: str) -> Grant:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM connections WHERE connection_id = ?", (connection_id,)
            ).fetchone()
        if row is None:
            raise AccessDenied("This BIO CE connection is unknown. Reconnect the host in BIO CE.")
        return _grant(row)

    def authenticate(self, connection_id: str, token: str) -> Grant:
        """Verify a token without revealing whether the connection exists."""
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM connections WHERE connection_id = ?", (connection_id,)
            ).fetchone()
        expected = row["token_sha256"] if row is not None else hash_token(secrets.token_hex(16))
        if not hmac.compare_digest(expected, hash_token(token or "")) or row is None:
            raise AccessDenied("BIO CE rejected this connection's credentials.")
        grant = _grant(row)
        if not grant.active:
            raise AccessDenied("Access for this connection was revoked in BIO CE.")
        return grant

    def grants(self, *, include_revoked: bool = False) -> tuple[Grant, ...]:
        query = "SELECT * FROM connections"
        if not include_revoked:
            query += " WHERE revoked_at IS NULL"
        with self._lock:
            rows = self._connection.execute(query + " ORDER BY created_at").fetchall()
        return tuple(_grant(row) for row in rows)

    def active_grant_for(self, host: str) -> Grant | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM connections WHERE host = ? AND revoked_at IS NULL "
                "ORDER BY created_at DESC LIMIT 1",
                (host,),
            ).fetchone()
        return _grant(row) if row is not None else None

    def set_mode(self, connection_id: str, mode: str) -> Grant:
        _validate_mode(mode)
        with self._write():
            changed = self._connection.execute(
                "UPDATE connections SET mode = ?, updated_at = ? "
                "WHERE connection_id = ? AND revoked_at IS NULL",
                (mode, _now(), connection_id),
            ).rowcount
        if not changed:
            raise AccessDenied("That connection no longer exists or was revoked.")
        return self.grant(connection_id)

    def revoke(self, connection_id: str) -> None:
        stamp = _now()
        with self._write():
            self._connection.execute(
                "UPDATE connections SET revoked_at = COALESCE(revoked_at, ?), updated_at = ? "
                "WHERE connection_id = ?",
                (stamp, stamp, connection_id),
            )

    def pause_all(self) -> int:
        with self._write():
            return self._connection.execute(
                "UPDATE connections SET mode = 'paused', updated_at = ? WHERE revoked_at IS NULL",
                (_now(),),
            ).rowcount

    def reissue_token(self, connection_id: str, *, token_prefix: str = "") -> str:
        """A new token for the same connection (v1.2 H4, owner 2026-12-07): the old one stops working at once (a server
        already running with it is refused on its next call, see ``token_matches``); the connection ID, and so the
        author of everything it wrote, stays. Returns the new plaintext token, shown once."""
        token = _new_token(token_prefix)
        with self._write():
            changed = self._connection.execute(
                "UPDATE connections SET token_sha256 = ?, updated_at = ? WHERE connection_id = ? AND revoked_at IS NULL",
                (hash_token(token), _now(), connection_id)).rowcount
            if changed:
                # Owner 2026-12-08 (B, E2): a new token ends an uninstall's block and starts the client notes anew.
                self._delete_notes(connection_id, (NOTE_TOKEN_BLOCKED,))
                self._forget_clients(connection_id)
        if not changed:
            raise AccessDenied("That connection no longer exists or was revoked.")
        return token

    def block_token(self, connection_id: str) -> bool:
        """The uninstaller's "disconnect all" for an "Other AI tool" connection (owner 2026-12-08, B): its token stops
        working at once (a running server is refused on its next call) while the connection, its notes and the
        author of what it wrote stay, so after a reinstall the person reissues the token on the same card. The stored
        hash becomes that of a random token nobody is ever shown, and the note ``token_blocked`` says so; a reissue
        clears it. No table or column changes (1.1.0 reads such a row as a connection whose token is wrong). Returns
        False when the connection is gone or disconnected."""
        with self._write():
            changed = self._connection.execute(
                "UPDATE connections SET token_sha256 = ?, updated_at = ? WHERE connection_id = ? AND revoked_at IS NULL",
                (hash_token(_new_token()), _now(), connection_id)).rowcount
            if changed:
                self._connection.execute(
                    "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                    (self._note_key(connection_id, NOTE_TOKEN_BLOCKED), _now(), _now()))
        return bool(changed)

    def token_matches(self, connection_id: str, token: str | None) -> bool:
        """Whether ``token`` is this connection's current token (a reissued token makes the old one False)."""
        with self._lock:
            row = self._connection.execute("SELECT token_sha256 FROM connections WHERE connection_id = ?",
                                           (connection_id,)).fetchone()
        return row is not None and hmac.compare_digest(row[0], hash_token(token or ""))

    def access_stamp(self) -> tuple[object, int, int]:
        """Conservative in-process fence, valid only across the same open handle.

        Both local writes and peer commits matter. A checkpoint may also roll
        the stamp. Never treat a matching stamp alone as proof of permission.
        """
        with self._lock:
            conn = self._connection
            if conn.in_transaction:
                raise ControlStoreError("check access outside the transaction")
            return conn, conn.total_changes, int(conn.execute("PRAGMA data_version").fetchone()[0])

    def connection_check(self, connection_id: str, token: str | None) -> tuple[Grant | None, bool]:
        """The MCP server's per-call check (owner 2026-12-08, A): ONE read of the connection's row gives its grant
        (None when the connection is unknown) and whether ``token`` is its current token.

        It never runs inside a write transaction of this store (RuntimeError: a programming error), so it never holds
        the control write lock. SQLite waits at most ``CHECK_BUSY_MS`` for a lock here; a file still locked raises
        ``sqlite3.OperationalError`` (busy), and the caller retries within a bounded time (mcp_server)."""
        with self._lock:
            if getattr(self, "_held", 0) or self._connection.in_transaction:
                raise RuntimeError("the per-call connection check runs outside a write transaction")
            self._connection.execute(f"PRAGMA busy_timeout = {CHECK_BUSY_MS}")
            try:
                row = self._connection.execute("SELECT * FROM connections WHERE connection_id = ?",
                                               (connection_id,)).fetchone()
            finally:
                self._connection.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        if row is None:
            return None, False
        return _grant(row), hmac.compare_digest(row["token_sha256"], hash_token(token or ""))

    # Connection notes (v1.2, owner 2026-12-07): app_settings rows "connection.<id>.<name>", no schema change -------
    # An "Other AI tool" connection keeps its display name, the first MCP client that used it (and a different one
    # when it appears), its token kind, the server program its snippet named, and an uninstall's token block. Every
    # connection keeps the client notes (owner 2026-12-08, E1: a built-in tool's connection notes a client whose name
    # does not fit the tool). Versions before 1.2 never read them.

    @staticmethod
    def _note_key(connection_id: str, name: str) -> str:
        return f"connection.{connection_id}.{name}"

    def connection_notes(self, connection_id: str) -> dict[str, str]:
        """The notes of one connection, by name."""
        prefix = self._note_key(connection_id, "")
        with self._lock:
            rows = self._connection.execute("SELECT key, value FROM app_settings WHERE substr(key, 1, ?) = ?",
                                            (len(prefix), prefix)).fetchall()
        return {row[0][len(prefix):]: row[1] for row in rows}

    def set_connection_note(self, connection_id: str, name: str, value: str) -> None:
        with self._write():
            self._connection.execute(
                "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (self._note_key(connection_id, name), str(value), _now()))

    def remove_connection_notes(self, connection_id: str) -> None:
        prefix = self._note_key(connection_id, "")
        with self._write():
            self._connection.execute("DELETE FROM app_settings WHERE substr(key, 1, ?) = ?", (len(prefix), prefix))

    def clear_client_notes(self, connection_id: str) -> None:
        """Forget which clients used this connection (owner 2026-12-08, E2): the card's client warning goes."""
        with self._write():
            self._forget_clients(connection_id)

    def _forget_clients(self, connection_id: str) -> None:
        """Inside a write: the client notes go; a connection that had been used keeps the note ``used`` (when it was
        cleared), so it stays a used connection (it can't be deleted, and what it wrote keeps its name)."""
        keys = [self._note_key(connection_id, name) for name in CLIENT_NOTES]
        had = self._connection.execute(
            f"SELECT 1 FROM app_settings WHERE key IN ({', '.join('?' for _ in keys)}) LIMIT 1", keys).fetchone()
        if had is not None:
            self._connection.execute(
                "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (self._note_key(connection_id, NOTE_USED), _now(), _now()))
        self._delete_notes(connection_id, CLIENT_NOTES)

    def _delete_notes(self, connection_id: str, names) -> None:
        keys = [self._note_key(connection_id, name) for name in names]
        self._connection.execute(f"DELETE FROM app_settings WHERE key IN ({', '.join('?' for _ in keys)})", keys)

    def note_client(self, connection_id: str, client: Mapping[str, Any] | None, *, host: str | None = None
                    ) -> str | None:
        """Remember which MCP client uses this connection, for the card (v1.2 H2/H7; owner 2026-12-08, E1: every
        connection). Never refuses anything.

        - An "Other AI tool" connection (host ``other``): ``first_client`` is written once; a client with a different
          name writes ``other_client`` once, so the card can warn. Returns "first" or "other".
        - A built-in tool's connection (``claude``, ``codex``, ``claude_desktop``): a client whose name does not fit
          the tool (``authorship.client_matches``; the Claude app has two client names, so the first name seen is no
          measure) writes ``mismatch_client`` once, and the card says another program uses the connection. Returns
          "mismatch".

        Returns None when nothing was written. The notes are read first; the write lock is taken only when there is
        something to write (E4). v1.2 (owner 2026-12-18): that write never waits for the lock. When another
        connection holds the control file write-locked it raises ``ControlStoreBusy`` at once and writes nothing, so
        the caller can try again on a later call; before, it waited busy_timeout, and the call that followed
        waited a second time."""
        from bio_ce.authorship import OTHER_HOST, client_matches, normalized_client_name

        client = client or {}
        if host is None:
            host = self.grant(connection_id).host
        first_key, other_key, mismatch_key = (self._note_key(connection_id, name) for name in CLIENT_NOTES)

        def wanted(rows: dict[str, str]) -> str | None:
            if host != OTHER_HOST:
                if mismatch_key in rows or client_matches(host, client.get("name")):
                    return None
                return mismatch_key
            if first_key not in rows:
                return first_key
            if other_key in rows:
                return None
            try:
                first_name = json.loads(rows[first_key]).get("name")
            except (ValueError, AttributeError):
                first_name = None
            if normalized_client_name(first_name) == normalized_client_name(client.get("name")):
                return None
            return other_key

        def read() -> dict[str, str]:
            return dict(self._connection.execute("SELECT key, value FROM app_settings WHERE key IN (?, ?, ?)",
                                                 (first_key, other_key, mismatch_key)).fetchall())

        with self._lock:
            if wanted(read()) is None:
                return None
        note = json.dumps({"name": _note_text(client.get("name"), 128), "version": _note_text(client.get("version"), 64),
                           "at": _now()}, ensure_ascii=False, sort_keys=True)
        try:
            # v1.2 (owner 2026-12-18): busy_timeout 0 for this write only, put back afterwards (as
            # Session.checkpoint(wait=False) does); inside the store's lock, so no other write of this connection
            # runs meanwhile.
            with self._lock:
                previous = int(self._connection.execute("PRAGMA busy_timeout").fetchone()[0])
                self._connection.execute("PRAGMA busy_timeout = 0")
                try:
                    with self._write():
                        key = wanted(read())  # again inside the write: another server may have written it meanwhile
                        if key is None:
                            return None
                        self._connection.execute("INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?)",
                                                 (key, note, _now()))
                finally:
                    self._connection.execute(f"PRAGMA busy_timeout = {previous}")
        except sqlite3.OperationalError as exc:
            if str(getattr(exc, "sqlite_errorname", "") or "").startswith(("SQLITE_BUSY", "SQLITE_LOCKED")):
                raise ControlStoreBusy from None  # never shown: the MCP server swallows it
            raise
        return {first_key: "first", other_key: "other", mismatch_key: "mismatch"}[key]

    # Audit ------------------------------------------------------------------

    def record(
        self,
        *,
        host: str,
        connection_id: str | None,
        action: str,
        outcome: str,
        memory_id: str | None = None,
        revision_id: str | None = None,
        title: str | None = None,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        payload = json.dumps(dict(detail or {}), ensure_ascii=False, sort_keys=True)
        with self._write():
            self._connection.execute(
                "INSERT INTO audit_log (recorded_at, connection_id, host, action, outcome, memory_id, "
                "revision_id, title, detail_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (_now(), connection_id, host, action, outcome, memory_id, revision_id, title, payload),
            )

    def recent_activity(self, *, limit: int = 50) -> tuple[AuditEntry, ...]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM audit_log ORDER BY entry_id DESC LIMIT ?", (limit,)
            ).fetchall()
        return tuple(_audit(row) for row in rows)

    def writes_since(self, connection_id: str, since: timedelta) -> int:
        """Count the memory changes this connection made in the window, for the hourly write cap.

        Owner 2026-11-30: creating a space and moving memories don't count (only memory changes do), and counting
        starts again when a person releases the cap in the app (``release_write_cap``)."""
        cutoff = (datetime.now(timezone.utc) - since).isoformat(timespec="microseconds").replace("+00:00", "Z")
        with self._lock:
            released = self._connection.execute("SELECT value FROM app_settings WHERE key = ?",
                                                (f"write_cap_released.{connection_id}",)).fetchone()
            if released is not None and str(released[0]) > cutoff:
                cutoff = str(released[0])
            row = self._connection.execute(
                "SELECT COUNT(*) FROM audit_log WHERE connection_id = ? AND recorded_at >= ? "
                "AND outcome IN ('created', 'updated', 'queued', 'retracted') "
                "AND action NOT IN ('space-create', 'space-move')",
                (connection_id, cutoff),
            ).fetchone()
        return int(row[0])

    def write_cap_reached(self, connection_id: str, limit: int) -> bool:
        """Whether this connection is at its hourly write cap now (shown on its card like a brake)."""
        return self.writes_since(connection_id, timedelta(hours=1)) >= limit

    def release_write_cap(self, connection_id: str, *, released_by: str) -> None:
        """A person lets this connection write again at once: the hour's count starts again from now (owner
        2026-11-30; the cap itself stays and is not a setting)."""
        with self._write():
            self._connection.execute(
                "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (f"write_cap_released.{connection_id}", _now(), _now()))
            self._connection.execute(
                "INSERT INTO audit_log (recorded_at, connection_id, host, action, outcome, detail_json) "
                "VALUES (?, ?, 'bio-ce-desktop', 'write-cap', 'released', ?)",
                (_now(), connection_id, json.dumps({"by": str(released_by)[:80]})))

    # Brakes (v0.5 V1, owner 2026-11-24; BIO_CE_V05_MODEL.md §1.2, §4) -------------------------------------------
    # A tripped brake is an app_settings row "brake.<kind>.<connection_id>" holding when it tripped (no new table).
    # It stays until a person releases it in the app.

    def changes_since(self, connection_id: str, since: timedelta, *, kind: str) -> int:
        """Changes this connection made in the window: ``retract`` counts its retractions, ``edit`` its updates and
        retractions of memories another author wrote (recorded with ``other_author`` in the detail)."""
        cutoff = (datetime.now(timezone.utc) - since).isoformat(timespec="microseconds").replace("+00:00", "Z")
        with self._lock:
            released = self._connection.execute("SELECT value FROM app_settings WHERE key = ?",
                                                (f"brake_released.{connection_id}",)).fetchone()
        if released is not None and str(released[0]) > cutoff:
            cutoff = str(released[0])  # a person released the brakes: counting starts again from then
        if kind == BRAKE_RETRACT:
            where = "outcome = 'retracted'"
        elif kind == BRAKE_EDIT:
            where = ("outcome IN ('updated', 'retracted') AND json_extract(detail_json, '$.other_author') = 1")
        else:
            raise ValueError("kind must be retract or edit")
        with self._lock:
            row = self._connection.execute(
                f"SELECT COUNT(*) FROM audit_log WHERE connection_id = ? AND recorded_at >= ? AND {where}",
                (connection_id, cutoff)).fetchone()
        return int(row[0])

    def refusals(self, connection_id: str, *, days: int = 7) -> dict[str, int]:
        """What BIO CE refused for this connection in the last ``days``, by reason code (v0.5 V1: counted from the
        activity log; a refusal recorded before codes existed counts as ``other``; the hourly limit as
        ``rate_limited``)."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="microseconds").replace(
            "+00:00", "Z")
        with self._lock:
            rows = self._connection.execute(
                "SELECT CASE WHEN outcome = 'rate-limited' THEN 'rate_limited' "
                "ELSE COALESCE(json_extract(detail_json, '$.code'), 'other') END AS code, COUNT(*) "
                "FROM audit_log WHERE connection_id = ? AND recorded_at >= ? AND outcome IN ('rejected', 'rate-limited') "
                "GROUP BY code", (connection_id, cutoff)).fetchall()
        return {str(code): int(count) for code, count in rows}

    def brakes(self, connection_id: str) -> dict[str, str]:
        """The brakes on for this connection: kind -> when it tripped."""
        prefix = "brake."
        with self._lock:
            rows = self._connection.execute(
                "SELECT key, value FROM app_settings WHERE key LIKE 'brake.%' ESCAPE '\\'").fetchall()
        found = {}
        for key, value in rows:
            kind, _sep, owner = str(key)[len(prefix):].partition(".")
            if owner == connection_id and kind in BRAKES:
                found[kind] = str(value)
        return found

    def trip_brake(self, connection_id: str, kind: str) -> None:
        if kind not in BRAKES:
            raise ValueError("kind must be retract or edit")
        with self._write():
            self._connection.execute(
                "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO NOTHING",
                (f"brake.{kind}.{connection_id}", _now(), _now()))

    def release_brakes(self, connection_id: str, *, released_by: str) -> list[str]:
        """A person releases every brake of this connection (in the app). Returns the kinds released."""
        released = sorted(self.brakes(connection_id))
        if not released:
            return []
        with self._write():
            for kind in released:
                self._connection.execute("DELETE FROM app_settings WHERE key = ?", (f"brake.{kind}.{connection_id}",))
            self._connection.execute(
                "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (f"brake_released.{connection_id}", _now(), _now()))
            self._connection.execute(
                "INSERT INTO audit_log (recorded_at, connection_id, host, action, outcome, detail_json) "
                "VALUES (?, ?, 'bio-ce-desktop', 'brake', 'released', ?)",
                (_now(), connection_id, json.dumps({"kinds": released, "by": str(released_by)[:80]})))
        return released

    # Review items an earlier version left (v0.5 V5: the queue is gone; BIO_CE_V05_MODEL.md §9.1, §9.2). What stays
    # is what the migration reads and closes, what Forget completely erases, and what a restore marks failed.

    def reviews(self, *, status: str | None = REVIEW_PENDING, limit: int = 100) -> tuple[ReviewItem, ...]:
        query, values = "SELECT * FROM review_queue", []
        if status is not None:
            query += " WHERE status = ?"
            values.append(status)
        query += " ORDER BY review_id DESC LIMIT ?"
        values.append(limit)
        with self._lock:
            rows = self._connection.execute(query, values).fetchall()
        return tuple(_review(row) for row in rows)

    def review(self, review_id: int) -> ReviewItem:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM review_queue WHERE review_id = ?", (review_id,)
            ).fetchone()
        if row is None:
            raise ControlStoreError("That review item no longer exists.")
        return _review(row)

    def resolve_review(self, review_id: int, status: str, resolution: str) -> None:
        if status not in (REVIEW_APPROVED, REVIEW_REJECTED, REVIEW_FAILED):
            raise ValueError("invalid review status")
        with self._write():
            changed = self._connection.execute(
                "UPDATE review_queue SET status = ?, resolved_at = ?, resolution = ? "
                "WHERE review_id = ? AND status = 'pending'",
                (status, _now(), resolution, review_id),
            ).rowcount
        if not changed:
            raise ControlStoreError("That review item was already handled.")

    def forget_reviews(self, memory_ids: list[str] | tuple[str, ...], *,
                       review_ids: list[int] | tuple[int, ...] = ()) -> int:
        """Forget completely (v0.4.4): review items about forgotten memories lose their text; returns how many.

        Items that target one of ``memory_ids``, and the items in ``review_ids`` (the reviews a forgotten memory was
        approved from), keep their row as the record: a pending one is closed as failed, every one loses its title,
        text, and the host's evidence (only the space stays). Audit entries that name one of these items lose their
        title and details, as :meth:`forget_memories` does for entries that name the memory.
        """
        ids = sorted(set(memory_ids))
        wanted = {int(review_id) for review_id in review_ids}
        stamp = _now()
        touched = 0
        with self._write():
            if ids:
                marks = ", ".join("?" for _ in ids)
                wanted |= {int(row[0]) for row in self._connection.execute(
                    f"SELECT review_id FROM review_queue WHERE memory_id IN ({marks})", ids)}
            for review_id in sorted(wanted):
                row = self._connection.execute("SELECT metadata_json FROM review_queue WHERE review_id = ?",
                                               (review_id,)).fetchone()
                if row is None:
                    continue
                touched += 1
                try:
                    metadata = json.loads(row[0] or "{}")
                except ValueError:
                    metadata = {}
                where = {key: metadata[key] for key in ("project", "namespace")
                         if isinstance(metadata, dict) and isinstance(metadata.get(key), str)}
                self._connection.execute(
                    "UPDATE review_queue SET status = ?, resolved_at = ?, resolution = ? "
                    "WHERE review_id = ? AND status = 'pending'",
                    (REVIEW_FAILED, stamp, "the memory was forgotten", review_id))
                self._connection.execute(
                    "UPDATE review_queue SET title = '', content = NULL, metadata_json = ? WHERE review_id = ?",
                    (json.dumps(where, sort_keys=True), review_id))
            if wanted:
                for entry_id, detail in self._connection.execute(
                        "SELECT entry_id, detail_json FROM audit_log WHERE detail_json LIKE '%review_id%'").fetchall():
                    try:
                        named = json.loads(detail).get("review_id")
                    except (ValueError, AttributeError):
                        continue
                    if isinstance(named, int) and named in wanted:
                        self._connection.execute(
                            "UPDATE audit_log SET title = NULL, detail_json = '{\"discarded\": true}' "
                            "WHERE entry_id = ?", (entry_id,))
        return touched

    # Spaces -----------------------------------------------------------------

    def spaces(self, *, include_archived: bool = False) -> tuple[Space, ...]:
        query = "SELECT * FROM spaces" + ("" if include_archived else " WHERE archived_at IS NULL")
        with self._lock:
            rows = self._connection.execute(query + " ORDER BY kind = 'project', display_name COLLATE NOCASE")
            return tuple(_space(row) for row in rows.fetchall())

    def space(self, space_id: str) -> Space:
        with self._lock:
            row = self._connection.execute("SELECT * FROM spaces WHERE space_id = ?", (space_id,)).fetchone()
        if row is None:
            raise ControlStoreError("That space no longer exists.")
        return _space(row)

    def space_for_project(self, project: str) -> Space | None:
        with self._lock:
            row = self._connection.execute("SELECT * FROM spaces WHERE project = ?", (project,)).fetchone()
        return _space(row) if row is not None else None

    # v0.5 V2: a space's description, recall kind and aliases ---------------------------------------------------

    def set_space_description(self, space_id: str, description: str) -> None:
        text = " ".join(str(description or "").split())
        if len(text) > 200:
            raise ControlStoreError("A space description can be at most 200 characters.")
        check_space_text(text)
        with self._write():
            if not self._connection.execute("UPDATE spaces SET description = ? WHERE space_id = ?",
                                            (text or None, space_id)).rowcount:
                raise ControlStoreError("That space no longer exists.")

    def set_space_recall(self, space_id: str, recall: str) -> None:
        """Only the person, in the app (owner 2026-11-24, A2): whether a space is recalled in every conversation."""
        if recall not in (RECALL_ALWAYS, RECALL_RELEVANT):
            raise ValueError("recall must be always or relevant")
        with self._write():
            if not self._connection.execute("UPDATE spaces SET recall = ? WHERE space_id = ?",
                                            (recall, space_id)).rowcount:
                raise ControlStoreError("That space no longer exists.")

    def add_space_alias(self, space_id: str, alias: str) -> None:
        name = _space_name(alias)
        key = normalize_space_name(name)
        with self._write():
            if self._connection.execute("SELECT 1 FROM spaces WHERE space_id = ?", (space_id,)).fetchone() is None:
                raise ControlStoreError("That space no longer exists.")
            taken = [row[0] for row in self._connection.execute(
                "SELECT display_name FROM spaces WHERE archived_at IS NULL AND space_id != ?", (space_id,))]
            taken += [row[0] for row in self._connection.execute(
                "SELECT alias FROM space_aliases WHERE space_id != ?", (space_id,))]
            if any(normalize_space_name(other) == key for other in taken) or is_reserved_name(name):
                raise ControlStoreError("Another space already uses this name.")
            self._connection.execute("INSERT OR IGNORE INTO space_aliases (space_id, alias, created_at) "
                                     "VALUES (?, ?, ?)", (space_id, name, _now()))

    def remove_space_alias(self, space_id: str, alias: str) -> None:
        with self._write():
            self._connection.execute("DELETE FROM space_aliases WHERE space_id = ? AND alias = ?", (space_id, alias))

    # v0.5 V2: moves between spaces (no new revision; one row each, so they show and can be undone) -------------

    def record_space_move(self, *, memory_id: str, source, target, connection_id: str | None,
                          undoes: str | None = None) -> str:
        move_id = f"move_{secrets.token_hex(8)}"
        with self._write():
            self._connection.execute(
                "INSERT INTO space_moves (move_id, memory_id, from_project, from_namespace, to_project, to_namespace, "
                "connection_id, moved_at, undoes) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (move_id, memory_id, source.project, source.namespace, target.project, target.namespace,
                 connection_id, _now(), undoes))
            if undoes:
                self._connection.execute("UPDATE space_moves SET undone_by = ? WHERE move_id = ?", (move_id, undoes))
        return move_id

    def space_move(self, move_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute("SELECT * FROM space_moves WHERE move_id = ?", (move_id,)).fetchone()
        return dict(row) if row is not None else None

    def space_moves_of(self, memory_id: str) -> tuple[dict[str, Any], ...]:
        """A memory's moves, oldest first (for its history)."""
        with self._lock:
            rows = self._connection.execute("SELECT * FROM space_moves WHERE memory_id = ? ORDER BY moved_at, rowid",
                                            (memory_id,)).fetchall()
        return tuple(dict(row) for row in rows)

    def space_moves_by(self, connection_id: str, start: str, end: str) -> tuple[dict[str, Any], ...]:
        """The moves one connection made in ``start`` <= moved_at < ``end`` (not its undos), newest first."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM space_moves WHERE connection_id = ? AND moved_at >= ? AND moved_at < ? "
                "AND undoes IS NULL ORDER BY moved_at DESC, rowid DESC", (connection_id, start, end)).fetchall()
        return tuple(dict(row) for row in rows)

    def spaces_created_by(self, connection_id: str, start: str, end: str) -> tuple[str, ...]:
        """Ids of the spaces one connection created in the period (from the activity log)."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT json_extract(detail_json, '$.space_id') FROM audit_log WHERE connection_id = ? "
                "AND action = 'space-create' AND outcome = 'created' AND recorded_at >= ? AND recorded_at < ?",
                (connection_id, start, end)).fetchall()
        return tuple(str(row[0]) for row in rows if row[0])

    # v0.5 V3: the one-time migration (BIO_CE_V05_MODEL.md §5) ---------------------------------------------------

    def add_migration_item(self, batch_id: str, *, memory_id: str, scope, kind: str, made_revision_id: str) -> None:
        with self._write():
            self._connection.execute(
                "INSERT OR REPLACE INTO migration_items (batch_id, memory_id, project, namespace, kind, "
                "made_revision_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (batch_id, memory_id, scope.project, scope.namespace, kind, made_revision_id, _now()))

    def migration_items(self, batch_id: str) -> tuple[dict[str, Any], ...]:
        with self._lock:
            rows = self._connection.execute("SELECT * FROM migration_items WHERE batch_id = ? ORDER BY rowid",
                                            (batch_id,)).fetchall()
        return tuple(dict(row) for row in rows)

    def set_migration_done(self, batch_id: str, *, choice: str, export_path: str) -> None:
        value = json.dumps({"batch_id": batch_id, "choice": choice, "export": export_path, "at": _now()})
        with self._write():
            self._connection.execute(
                "INSERT INTO app_settings (key, value, updated_at) VALUES ('migration.v05', ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (value, _now()))

    def migration_state(self) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute("SELECT value FROM app_settings WHERE key = 'migration.v05'").fetchone()
        return json.loads(row[0]) if row is not None else None

    def set_migration_undone(self, batch_id: str) -> None:
        state = self.migration_state() or {}
        if state.get("batch_id") == batch_id:
            state["undone_at"] = _now()
            with self._write():
                self._connection.execute("UPDATE app_settings SET value = ?, updated_at = ? WHERE key = 'migration.v05'",
                                         (json.dumps(state), _now()))

    def close_capture_candidates(self, candidate_ids: list[int]) -> int:
        """v0.5 migration: candidates go to the export file only (M7); here they are closed and their text erased."""
        if not candidate_ids:
            return 0
        with self._write():
            closed = 0
            for candidate_id in candidate_ids:
                closed += self._connection.execute(
                    "UPDATE capture_candidates SET status = 'expired', decided_at = ?, title = '', content = '', "
                    "quote = '' WHERE candidate_id = ? AND status IN ('held', 'pending')",
                    (_now(), int(candidate_id))).rowcount
        return closed

    def space_aliases(self) -> dict[str, list[str]]:
        """space_id -> its aliases (empty when the file predates v0.5)."""
        try:
            with self._lock:
                rows = self._connection.execute(
                    "SELECT space_id, alias FROM space_aliases ORDER BY created_at, alias").fetchall()
        except sqlite3.OperationalError:
            return {}
        found: dict[str, list[str]] = {}
        for space_id, alias in rows:
            found.setdefault(str(space_id), []).append(str(alias))
        return found

    def create_space(self, display_name: str) -> Space:
        name = _space_name(display_name)
        if is_reserved_name(name):
            raise ControlStoreError("Personal is a built-in space. Choose another name.")
        with self._write():
            rows = self._connection.execute("SELECT project, display_name, archived_at FROM spaces").fetchall()
            # v0.5 V2 (M5 narrowed): the same name after normalize_space_name, also an alias of another space.
            key = normalize_space_name(name)
            aliases = [row[0] for row in self._connection.execute("SELECT alias FROM space_aliases")]
            if any(normalize_space_name(row["display_name"]) == key and row["archived_at"] is None for row in rows) \
                    or any(normalize_space_name(alias) == key for alias in aliases):
                raise ControlStoreError("A space with this name already exists. Choose another name.")
            taken = {row["project"][len(PROJECT_PREFIX):] for row in rows if row["project"].startswith(PROJECT_PREFIX)}
            space_id = f"space_{secrets.token_hex(6)}"
            project = PROJECT_PREFIX + slugify(name, taken)
            self._connection.execute(
                "INSERT INTO spaces (space_id, kind, project, display_name, created_at) VALUES (?, 'project', ?, ?, ?)",
                (space_id, project, name, _now()))
        return self.space(space_id)

    def rename_space(self, space_id: str, display_name: str) -> Space:
        """Only the name changes; the slug in project:<slug> stays, so stored memories keep their space."""
        name = _space_name(display_name)
        if space_id == GENERAL_SPACE_ID:
            raise ControlStoreError("General can't be renamed.")
        if is_reserved_name(name):
            raise ControlStoreError("Personal is a built-in space. Choose another name.")
        with self._write():
            clash = self._connection.execute(
                "SELECT 1 FROM spaces WHERE space_id != ? AND archived_at IS NULL AND display_name = ? COLLATE NOCASE",
                (space_id, name)).fetchone()
            if clash:
                raise ControlStoreError("A space with this name already exists. Choose another name.")
            self._connection.execute("UPDATE spaces SET display_name = ? WHERE space_id = ?", (name, space_id))
        return self.space(space_id)

    def archive_space(self, space_id: str) -> None:
        """Hide a project space from hosts and the app. Its memories stay in the database file."""
        if space_id == GENERAL_SPACE_ID:
            raise ControlStoreError("General can't be archived.")
        with self._write():
            stamp = _now()
            changed = self._connection.execute(
                "UPDATE spaces SET archived_at = ? WHERE space_id = ? AND archived_at IS NULL",
                (stamp, space_id))
            if changed.rowcount:
                # A subsequent unarchive must not revive any already open review.
                # Existing control settings store only an opaque permission generation, never draft data.
                self._connection.execute(
                    "INSERT INTO app_settings (key, value, updated_at) VALUES (?, lower(hex(randomblob(16))), ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                    ("archive." + space_id, stamp))

    def unarchive_space(self, space_id: str) -> Space:
        """Show an archived space again (owner 2026-11-30, dev7: a memory of it was brought back). When another space
        took its name meanwhile (or an alias), it comes back as "Name (2)", "Name (3)", ... so two spaces never share
        a name."""
        with self._write():
            row = self._connection.execute("SELECT display_name, archived_at FROM spaces WHERE space_id = ?",
                                           (space_id,)).fetchone()
            if row is None:
                raise ControlStoreError("That space no longer exists.")
            if row["archived_at"] is None:
                return self.space(space_id)
            taken = {normalize_space_name(other[0]) for other in self._connection.execute(
                "SELECT display_name FROM spaces WHERE archived_at IS NULL AND space_id != ?", (space_id,))}
            taken |= {normalize_space_name(other[0]) for other in self._connection.execute(
                "SELECT alias FROM space_aliases WHERE space_id != ?", (space_id,))}
            name, number = str(row["display_name"]), 2
            while normalize_space_name(name) in taken:
                name = f"{row['display_name']} ({number})"
                number += 1
            self._connection.execute("UPDATE spaces SET archived_at = NULL, display_name = ? WHERE space_id = ?",
                                     (name, space_id))
        return self.space(space_id)

    def folder_links(self) -> tuple[tuple[str, str, str], ...]:
        """(space_id, folder_key, label) for every linked folder. Only a hash of the path is stored."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT space_id, folder_key, label FROM space_folders ORDER BY label COLLATE NOCASE").fetchall()
        return tuple((row[0], row[1], row[2]) for row in rows)

    def link_folder(self, space_id: str, folder: str | Path) -> str:
        space = self.space(space_id)
        if space.archived_at is not None:
            raise ControlStoreError("Archived spaces can't get new folders.")
        key = folder_key(folder)
        label = Path(normalize_folder(folder)).name or str(folder)
        with self._write():
            self._connection.execute(
                "INSERT OR IGNORE INTO space_folders (space_id, folder_key, label, created_at) VALUES (?, ?, ?, ?)",
                (space_id, key, label[:120], _now()))
        return key

    def unlink_folder(self, space_id: str, key: str) -> None:
        with self._write():
            self._connection.execute("DELETE FROM space_folders WHERE space_id = ? AND folder_key = ?", (space_id, key))

    def connection_settings(self, connection_id: str) -> dict[str, Any]:
        with self._lock:
            row = self._connection.execute(
                "SELECT save_mode, default_space_id, all_projects FROM connection_settings WHERE connection_id = ?",
                (connection_id,)).fetchone()
        if row is None:
            return {"save_mode": SAVE_CURATED, "default_space_id": GENERAL_SPACE_ID, "all_projects": True}
        return {"save_mode": row[0], "default_space_id": row[1], "all_projects": bool(row[2])}

    def set_connection_settings(self, connection_id: str, *, save_mode: str | None = None,
                                all_projects: bool | None = None) -> dict[str, Any]:
        if save_mode is not None and save_mode not in SAVE_MODES:
            raise ValueError(f"save_mode must be one of {', '.join(SAVE_MODES)}")
        current = self.connection_settings(connection_id)
        new_mode = save_mode if save_mode is not None else current["save_mode"]
        new_all = all_projects if all_projects is not None else current["all_projects"]
        with self._write():
            self._connection.execute(
                "INSERT INTO connection_settings (connection_id, save_mode, default_space_id, all_projects, updated_at) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT(connection_id) DO UPDATE SET save_mode = excluded.save_mode, "
                "all_projects = excluded.all_projects, updated_at = excluded.updated_at",
                (connection_id, new_mode, GENERAL_SPACE_ID, int(bool(new_all)), _now()))
        return self.connection_settings(connection_id)

    def space_access(self, connection_id: str, space: Space) -> tuple[bool, bool]:
        """(can_read, can_write) for one connection in one space, under the connection's current mode."""
        try:
            grant = self.grant(connection_id)
        except ControlStoreError:
            return False, False
        if not grant.active or space.archived_at is not None:
            return False, False
        if (grant.project, grant.namespace) != (DEFAULT_PROJECT, DEFAULT_NAMESPACE):
            return False, False  # a grant bound to another scope serves only that scope, never spaces
        if space.is_personal:
            # Only an explicit row opens Personal, and only while Personal is on. "All project spaces" never does.
            read, write = self.personal_access(connection_id)
            return grant.can_read and read, grant.can_write and write
        with self._lock:
            row = self._connection.execute(
                "SELECT can_read, can_write FROM connection_spaces WHERE connection_id = ? AND space_id = ?",
                (connection_id, space.space_id)).fetchone()
        if row is not None:
            allowed = (bool(row[0]), bool(row[1]))
        elif space.is_general:
            allowed = (True, True)
        else:
            allowed = (True, True) if self.connection_settings(connection_id)["all_projects"] else (False, False)
        return grant.can_read and allowed[0], grant.can_write and allowed[1]

    def readable_scopes(self, connection_id: str) -> frozenset[tuple[str, str]]:
        """v1.2 (owner 2026-12-19): the (project, namespace) scopes this connection may read now, as the ordinary
        reads allow them: a grant bound to one scope reads that scope only; any other reads each space (Personal
        included) for which ``space_access`` allows reading. An unknown connection reads nothing."""
        try:
            grant = self.grant(connection_id)
        except ControlStoreError:
            return frozenset()
        if not grant.can_read:
            return frozenset()
        if (grant.project, grant.namespace) != (DEFAULT_PROJECT, DEFAULT_NAMESPACE):
            return frozenset({(grant.project, grant.namespace)})
        return frozenset((space.curated.project, space.curated.namespace)
                         for space in (*self.spaces(), PERSONAL_SPACE) if self.space_access(connection_id, space)[0])

    # Personal -----------------------------------------------------------------

    # Capture candidates an earlier version left (v0.5 V5: capture is gone; BIO_CE_V05_MODEL.md §5.2, M8). The
    # migration reads and closes them, and their text still goes after 14 days (bio_ce.migration.expire_candidates).

    @staticmethod
    def _capture_row(row: sqlite3.Row) -> CaptureCandidate:
        values = dict(row)
        try:
            flags = tuple(str(flag) for flag in json.loads(values.pop("flags_json") or "[]"))
        except ValueError:
            flags = ()
        return CaptureCandidate(flags=flags, **values)

    def capture_candidates(self, *, status: str = "pending", space_id: str | None = None,
                           limit: int = 200, session: tuple[str, str] | None = None) -> list[CaptureCandidate]:
        """Candidates in ``status``, newest first; ``session`` = (host, session_id) for one conversation's."""
        query = "SELECT * FROM capture_candidates WHERE status = ?"
        values: list[Any] = [status]
        if space_id is not None:
            query += " AND space_id = ?"
            values.append(space_id)
        if session is not None:
            query += " AND host = ? AND session_id = ?"
            values.extend(session)
        query += " ORDER BY created_at DESC, candidate_id DESC LIMIT ?"
        values.append(int(limit))
        with self._lock:
            rows = self._connection.execute(query, values).fetchall()
        return [self._capture_row(row) for row in rows]

    def expire_capture_candidates(self, now: str) -> int:
        with self._write():
            cursor = self._connection.execute(
                "UPDATE capture_candidates SET status = 'expired', decided_at = ?, title = '', content = '', "
                "quote = '' WHERE status IN ('held', 'pending') AND expires_at IS NOT NULL AND expires_at <= ?",
                (now, now))
        if cursor.rowcount:
            self.checkpoint()
        return cursor.rowcount

    # Measurements (design R2 §10): numbers only, by day ------------------------------------------------------

    def bump_metric(self, key: str, amount: int = 1, *, day: str | None = None) -> None:
        """Add ``amount`` to ``key`` for ``day`` (YYYY-MM-DD, local; today by default). Keys hold no text."""
        when = day or datetime.now().astimezone().date().isoformat()
        with self._write():
            self._connection.execute(
                "INSERT INTO capture_metrics (day, key, value) VALUES (?, ?, ?) ON CONFLICT(day, key) DO UPDATE "
                "SET value = value + excluded.value", (when, key[:120], int(amount)))

    def set_metric(self, key: str, value: int, *, day: str | None = None) -> None:
        """A daily snapshot (``pending.count``): the day's value is replaced, not added to."""
        when = day or datetime.now().astimezone().date().isoformat()
        with self._write():
            self._connection.execute(
                "INSERT INTO capture_metrics (day, key, value) VALUES (?, ?, ?) ON CONFLICT(day, key) DO UPDATE "
                "SET value = excluded.value", (when, key[:120], int(value)))

    def metrics(self, since: str) -> list[tuple[str, str, int]]:
        """(day, key, value) from ``since`` (YYYY-MM-DD) on."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT day, key, value FROM capture_metrics WHERE day >= ? ORDER BY day, key", (since,)).fetchall()
        return [(row[0], row[1], int(row[2])) for row in rows]

    def personal_enabled(self) -> bool:
        with self._lock:
            row = self._connection.execute("SELECT value FROM app_settings WHERE key = ?",
                                           (PERSONAL_ENABLED_KEY,)).fetchone()
        return row is not None and row[0] == "1"

    def set_personal_enabled(self, enabled: bool) -> None:
        """Turn Personal on or off. Turning it off keeps its memories and removes every host's Personal access."""
        with self._write():
            self._connection.execute(
                "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (PERSONAL_ENABLED_KEY, "1" if enabled else "0", _now()))
            if not enabled:
                self._connection.execute("DELETE FROM connection_spaces WHERE space_id = ?", (PERSONAL_SPACE_ID,))

    def personal_space(self) -> Space | None:
        """The built-in Personal space while it is on, else None."""
        return PERSONAL_SPACE if self.personal_enabled() else None

    # One-time notices (v0.4.5) ---------------------------------------------------

    def notice_shown(self, name: str) -> bool:
        """Whether the one-time notice ``name`` was shown (an app_settings row ``notice.<name>``, no schema
        change)."""
        with self._lock:
            row = self._connection.execute("SELECT value FROM app_settings WHERE key = ?",
                                           (f"notice.{name}",)).fetchone()
        return row is not None

    def mark_notice_shown(self, name: str) -> None:
        with self._write():
            self._connection.execute(
                "INSERT OR IGNORE INTO app_settings (key, value, updated_at) VALUES (?, '1', ?)",
                (f"notice.{name}", _now()))

    # App language (v0.4.4) ----------------------------------------------------

    def ui_language(self) -> str:
        """The app language the user chose: "auto" (the default: same as Windows), "en", or "ko"."""
        with self._lock:
            row = self._connection.execute("SELECT value FROM app_settings WHERE key = ?",
                                           (UI_LANGUAGE_KEY,)).fetchone()
        return row[0] if row is not None and row[0] in UI_LANGUAGES else "auto"

    def set_ui_language(self, choice: str) -> None:
        if choice not in UI_LANGUAGES:
            raise ValueError("the app language is auto, en, or ko")
        with self._write():
            self._connection.execute(
                "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (UI_LANGUAGE_KEY, choice, _now()))

    # Automatic backups (v0.4.4) -------------------------------------------------

    def auto_backup_keep(self) -> int:
        """How many automatic backup pairs BIO CE keeps (default 10, 1 to 100); a damaged value reads as 10."""
        default, low, high = AUTO_BACKUP_KEEP
        with self._lock:
            row = self._connection.execute("SELECT value FROM app_settings WHERE key = ?",
                                           (AUTO_BACKUP_KEEP_KEY,)).fetchone()
        try:
            value = int(row[0]) if row is not None else default
        except (TypeError, ValueError):
            return default
        return min(max(value, low), high)

    def set_auto_backup_keep(self, keep: int) -> int:
        _default, low, high = AUTO_BACKUP_KEEP
        if type(keep) is not int or not low <= keep <= high:
            raise ValueError(f"the number of automatic backups to keep is from {low} to {high}")
        with self._write():
            self._connection.execute(
                "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (AUTO_BACKUP_KEEP_KEY, str(keep), _now()))
        return keep

    # The memory screen's filters (v0.4.4 F4) -------------------------------------------------------------------

    def hub_view(self) -> dict[str, str]:
        """The filters and sort the user last chose on the memory screen; anything unknown reads as the default."""
        with self._lock:
            row = self._connection.execute("SELECT value FROM app_settings WHERE key = ?",
                                           (HUB_VIEW_KEY,)).fetchone()
        try:
            stored = json.loads(row[0]) if row is not None else {}
        except ValueError:
            stored = {}
        stored = stored if isinstance(stored, dict) else {}
        return {key: stored.get(key) if stored.get(key) in choices else choices[0]
                for key, choices in HUB_VIEW.items()}

    def set_hub_view(self, view: dict[str, str]) -> dict[str, str]:
        clean = {}
        for key, choices in HUB_VIEW.items():
            value = view.get(key, choices[0])
            if value not in choices:
                raise ValueError(f"{key} is one of {', '.join(choices)}")
            clean[key] = value
        with self._write():
            self._connection.execute(
                "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (HUB_VIEW_KEY, json.dumps(clean, sort_keys=True), _now()))
        return clean

    def personal_access(self, connection_id: str) -> tuple[bool, bool]:
        """The stored Personal permission for one connection (before its mode): (can_read, can_write)."""
        if not self.personal_enabled():
            return False, False
        with self._lock:
            row = self._connection.execute(
                "SELECT can_read, can_write FROM connection_spaces WHERE connection_id = ? AND space_id = ?",
                (connection_id, PERSONAL_SPACE_ID)).fetchone()
        return (bool(row[0]), bool(row[1])) if row is not None else (False, False)

    def set_personal_access(self, connection_id: str, *, can_read: bool, can_write: bool) -> tuple[bool, bool]:
        """Allow or remove one connection's Personal access. The app asks for the transfer consent before this."""
        if can_write and not can_read:
            raise ValueError("Personal write access needs read access")
        self.grant(connection_id)  # unknown connections raise
        if (can_read or can_write) and not self.personal_enabled():
            raise ControlStoreError("Turn on Personal in Settings → Spaces first.")
        with self._write():
            if can_read or can_write:
                self._connection.execute(
                    "INSERT INTO connection_spaces (connection_id, space_id, can_read, can_write) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(connection_id, space_id) DO UPDATE SET can_read = excluded.can_read, "
                    "can_write = excluded.can_write",
                    (connection_id, PERSONAL_SPACE_ID, int(can_read), int(can_write)))
            else:
                self._connection.execute("DELETE FROM connection_spaces WHERE connection_id = ? AND space_id = ?",
                                         (connection_id, PERSONAL_SPACE_ID))
        return self.personal_access(connection_id)

    # App settings -----------------------------------------------------------

    def inbox_settings(self) -> dict[str, int]:
        with self._lock:
            rows = dict(self._connection.execute("SELECT key, value FROM app_settings").fetchall())
        result = {}
        for key, (default, low, high) in INBOX_SETTINGS.items():
            try:
                value = int(rows.get(key, default))
            except (TypeError, ValueError):
                value = default
            result[key] = min(max(value, low), high)
        return result

    def set_inbox_setting(self, key: str, value: int) -> int:
        if key not in INBOX_SETTINGS:
            raise ValueError("unknown setting")
        _default, low, high = INBOX_SETTINGS[key]
        if not low <= int(value) <= high:
            raise ValueError(f"{key} must be between {low} and {high}")
        with self._write():
            self._connection.execute(
                "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (key, str(int(value)), _now()))
        return int(value)

    # v0.5 V5: the inbox usage writers, discard proposals and Keep are gone with the inbox (the inbox_usage rows an
    # earlier version left stay, and a restore still brings back the ones for items it restores).

    # Inbox clean-up ---------------------------------------------------------

    def open_discard(self, memory_ids: list[str] | tuple[str, ...], *, status: str = CURATION_CLEANUP_PENDING,
                     due_at: str | None = None) -> int:
        """Record a discard: a proposal waiting for the user (pending) or one being carried out."""
        if status not in (CURATION_PENDING, CURATION_CLEANUP_PENDING):
            raise ValueError("a new discard is either pending or being cleaned up")
        with self._write():
            cursor = self._connection.execute(
                "INSERT INTO curation_items (created_at, action, memory_ids_json, status, due_at) "
                "VALUES (?, 'discard', ?, ?, ?)",
                (_now(), json.dumps(sorted(set(memory_ids))), status, due_at),
            )
            return int(cursor.lastrowid)

    def set_curation_status(self, item_id: int, status: str) -> None:
        if status not in (CURATION_PENDING, CURATION_KEPT, CURATION_CLEANUP_PENDING, CURATION_DISCARDED,
                          CURATION_FAILED):
            raise ValueError("invalid clean-up status")
        with self._write():
            self._connection.execute(
                "UPDATE curation_items SET status = ?, decided_at = ? WHERE item_id = ?", (status, _now(), item_id)
            )

    def curation_items(self, *, statuses: tuple[str, ...] = (CURATION_PENDING,)) -> tuple[dict[str, Any], ...]:
        marks = ", ".join("?" for _ in statuses)
        with self._lock:
            rows = self._connection.execute(
                f"SELECT * FROM curation_items WHERE status IN ({marks}) ORDER BY item_id", statuses
            ).fetchall()
        return tuple({**dict(row), "memory_ids": json.loads(row["memory_ids_json"])} for row in rows)

    # The "wrong" flag (LLM-only stage 1) ------------------------------------------------------------------------

    def install_flag_cutover(self) -> None:
        """Called only by explicit activation inside the existing control transaction."""
        from bio_ce import flag_cutover

        with self._lock:
            if self.read_only or not self._held or not self._connection.in_transaction:
                raise ControlStoreError("Activation requires the control writer.")
            flag_cutover.install(self._connection, _now())

    def require_flag_cutover(self) -> None:
        """Reject missing or damaged activation evidence without ever replacing it."""
        from bio_ce import flag_cutover

        with self._lock, flag_cutover.snapshot(self._connection):
            flag_cutover.read(self._connection, required=True)

    def flag_wrong(self, memory_id: str, revision_id: str, *, project: str, namespace: str) -> int:
        """The person marks the memory wrong (its text is not touched). A mark already open on it stays; returns the
        open mark's id."""
        from bio_ce import flag_cutover

        with self._write():
            rows = flag_cutover.effective(self._connection, flag_cutover.read(self._connection), memory_id)
            if rows:
                return int(rows[0]["flag_id"])
            cursor = self._connection.execute(
                "INSERT INTO memory_flags (memory_id, revision_id, project, namespace, created_at) "
                "VALUES (?, ?, ?, ?, ?)", (memory_id, revision_id, project, namespace, _now()))
            return int(cursor.lastrowid)

    def close_flag(self, memory_id: str, status: str, *, closed_by: str, closed_revision_id: str | None = None,
                   expected_flag_id: int | None = None) -> bool:
        """Only an owner action can end an effective mark after activation."""
        from bio_ce import flag_cutover

        if status not in FLAG_CLOSINGS:
            raise ValueError("status must be cleared, kept, fixed, or retracted")
        with self._write():
            boundary = flag_cutover.read(self._connection)
            if boundary is not None and (closed_by != "user_app" or status not in ("cleared", "retracted")):
                return False
            if boundary is not None or expected_flag_id is not None:
                rows = flag_cutover.effective(self._connection, boundary, memory_id)
                if not rows:
                    return False
                latest = max(row["flag_id"] for row in rows)
                if expected_flag_id is not None and (type(expected_flag_id) is not int or expected_flag_id != latest):
                    return False
                return self._connection.execute(
                    "UPDATE memory_flags SET status=?, closed_at=?, closed_by=?, closed_revision_id=? "
                    "WHERE memory_id=? AND flag_id=?",
                    (status, _now(), closed_by, closed_revision_id, memory_id, latest)).rowcount == 1
            return bool(self._connection.execute(
                "UPDATE memory_flags SET status = ?, closed_at = ?, closed_by = ?, closed_revision_id = ? "
                "WHERE memory_id = ? AND status = 'open'",
                (status, _now(), str(closed_by)[:80], closed_revision_id, memory_id)).rowcount)

    def open_flags(self) -> tuple[dict[str, Any], ...]:
        """Effective marks, oldest first. The caller checks location and read rights."""
        from bio_ce import flag_cutover

        with self._lock, flag_cutover.snapshot(self._connection):
            return flag_cutover.effective(self._connection, flag_cutover.read(self._connection))

    def mark_flag_asked(self, flag_id: int, connection_id: str | None) -> None:
        with self._write():
            self._connection.execute("UPDATE memory_flags SET asked_at = ?, asked_by = ? WHERE flag_id = ?",
                                     (_now(), connection_id, int(flag_id)))

    # Bulk reverts (LLM-only stage 2) ------------------------------------------------------------------------------

    def start_bulk_revert(self, batch_id: str, *, connection_id: str | None, period_start: str | None,
                          period_end: str | None, undoes: str | None = None) -> None:
        """A batch begins (written first, so one cut off by a crash still lists what it changed)."""
        with self._write():
            self._connection.execute(
                "INSERT INTO bulk_reverts (batch_id, connection_id, period_start, period_end, created_at, status, "
                "undoes) VALUES (?, ?, ?, ?, ?, 'running', ?)",
                (batch_id, connection_id, period_start, period_end, _now(), undoes))

    def add_bulk_revert_item(self, batch_id: str, *, memory_id: str, project: str, namespace: str, action: str,
                             before_revision_id: str, made_revision_id: str,
                             target_revision_id: str | None = None) -> None:
        with self._write():
            self._connection.execute(
                "INSERT INTO bulk_revert_items (batch_id, memory_id, project, namespace, action, before_revision_id, "
                "made_revision_id, target_revision_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (batch_id, memory_id, project, namespace, action, before_revision_id, made_revision_id,
                 target_revision_id))

    def finish_bulk_revert(self, batch_id: str, *, skipped: int) -> None:
        with self._write():
            self._connection.execute("UPDATE bulk_reverts SET status = 'done', skipped = ? WHERE batch_id = ?",
                                     (int(skipped), batch_id))
            row = self._connection.execute("SELECT undoes FROM bulk_reverts WHERE batch_id = ?",
                                           (batch_id,)).fetchone()
            if row is not None and row["undoes"]:
                self._connection.execute("UPDATE bulk_reverts SET undone_by = ? WHERE batch_id = ?",
                                         (batch_id, row["undoes"]))

    def bulk_reverts(self) -> tuple[dict[str, Any], ...]:
        """Every batch, newest first, with how many memories it changed."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT b.*, (SELECT COUNT(*) FROM bulk_revert_items i WHERE i.batch_id = b.batch_id) AS changed "
                "FROM bulk_reverts b ORDER BY b.created_at DESC, b.batch_id DESC").fetchall()
        return tuple(dict(row) for row in rows)

    def bulk_revert(self, batch_id: str) -> tuple[dict[str, Any] | None, tuple[dict[str, Any], ...]]:
        with self._lock:
            batch = self._connection.execute("SELECT * FROM bulk_reverts WHERE batch_id = ?", (batch_id,)).fetchone()
            items = self._connection.execute(
                "SELECT * FROM bulk_revert_items WHERE batch_id = ? ORDER BY memory_id", (batch_id,)).fetchall()
        return (dict(batch) if batch is not None else None), tuple(dict(item) for item in items)

    def forget_memories(self, memory_ids: list[str] | tuple[str, ...]) -> None:
        """Drop every text this file keeps about discarded inbox items (and forgotten memories): audit titles and
        details, usage rows, suggestion drafts.

        The audit rows themselves stay (with their outcome and time) so the history of changes stays complete.
        """
        ids = sorted(set(memory_ids))
        if not ids:
            return
        marks = ", ".join("?" for _ in ids)
        with self._write():
            self._connection.execute(
                f"UPDATE audit_log SET title = NULL, detail_json = '{{\"discarded\": true}}' "
                f"WHERE memory_id IN ({marks})", ids)
            self._connection.execute(f"DELETE FROM inbox_usage WHERE memory_id IN ({marks})", ids)
            # A "wrong" flag's note may quote the memory (LLM-only stage 1): it goes with the memory.
            from bio_ce import flag_cutover
            flag_cutover.forget(self._connection, ids, _now())
            # A forgotten memory leaves no trace in a bulk revert either (ids only, but forgetting means gone).
            self._connection.execute(f"DELETE FROM bulk_revert_items WHERE memory_id IN ({marks})", ids)
            # A suggestion's draft repeats its items' text (found 2026-11-16: it outlived a discard). An undo needs
            # only the ids, so the text goes; the row stays as the record of what was decided.
            for memory_id in ids:
                self._connection.execute(
                    "UPDATE curation_proposals SET draft_title = '', draft_content = '' "
                    "WHERE memory_ids_json LIKE ? OR target_memory_id = ?",
                    (f'%"{memory_id}"%', memory_id))

    # Import batches -----------------------------------------------------------
    # No file names or paths are stored: they can be personal. Entries are referenced only by id and line number.

    def create_import_batch(self, batch_id: str, *, source: str, default_space_id: str, created_at: str) -> None:
        with self._write():
            self._connection.execute(
                "INSERT INTO import_batches (batch_id, created_at, source, default_space_id) VALUES (?, ?, ?, ?)",
                (batch_id, created_at, source, default_space_id))

    def update_import_batch(self, batch_id: str, *, memory_ids: list | None = None, review_ids: list | None = None,
                            status: str | None = None, counts: dict | None = None,
                            undone_at: str | None = None) -> None:
        values: dict[str, Any] = {}
        if memory_ids is not None:
            values["memory_ids_json"] = json.dumps(memory_ids)
        if review_ids is not None:
            values["review_ids_json"] = json.dumps(review_ids)
        if status is not None:
            values["status"] = status
        if counts is not None:
            values["counts_json"] = json.dumps(counts, ensure_ascii=False, sort_keys=True)
        if undone_at is not None:
            values["undone_at"] = undone_at
        if not values:
            return
        assignments = ", ".join(f"{column} = ?" for column in values)
        with self._write():
            changed = self._connection.execute(f"UPDATE import_batches SET {assignments} WHERE batch_id = ?",
                                               (*values.values(), batch_id)).rowcount
        if not changed:
            raise ControlStoreError("That import no longer exists.")

    def import_batch(self, batch_id: str) -> dict[str, Any]:
        with self._lock:
            row = self._connection.execute("SELECT * FROM import_batches WHERE batch_id = ?", (batch_id,)).fetchone()
        if row is None:
            raise ControlStoreError("That import no longer exists.")
        return _batch(row)

    def import_batches(self, *, limit: int = 50) -> tuple[dict[str, Any], ...]:
        with self._lock:
            rows = self._connection.execute("SELECT * FROM import_batches ORDER BY created_at DESC LIMIT ?",
                                            (limit,)).fetchall()
        return tuple(_batch(row) for row in rows)

    # Sorting suggestions an earlier version left (v0.5 V5: the suggestions are gone; the migration reads and closes
    # them, BIO_CE_V05_MODEL.md §5)

    def curation_proposals(self, *, status: str = "pending") -> tuple[dict[str, Any], ...]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM curation_proposals WHERE status = ? ORDER BY proposal_id", (status,)).fetchall()
        return tuple(_proposal(row) for row in rows)

    def set_curation_proposal_status(self, proposal_id: int, status: str) -> None:
        if status not in ("pending", "approved", "rejected", "stale"):
            raise ValueError("invalid suggestion status")
        with self._write():
            self._connection.execute(
                "UPDATE curation_proposals SET status = ?, decided_at = ? WHERE proposal_id = ?",
                (status, _now(), int(proposal_id)))

    # Restore ----------------------------------------------------------------

    def apply_restore(self, *, memories: list[tuple[str, str, str]], backup_control: Path | None,
                      pair_status: str) -> dict[str, Any]:
        """Bring this control file in line with a memory database that was just restored.

        ``memories`` lists (memory_id, project, namespace) of the restored database. Connections, permissions,
        the audit log, and app settings (inbox periods, the file text limit) always stay as they are now: a backup
        must never bring back a revoked connection, a wider permission, or a looser limit. From a matching pair file, spaces and folder links are merged (current rows win) and
        inbox usage and pending discards come back for the restored inbox items, with a fresh waiting period.
        """
        restored = {memory_id for memory_id, _project, _namespace in memories}
        inbox = {memory_id for memory_id, _project, namespace in memories if namespace.endswith(".inbox")}
        backup_rows: dict[str, list[sqlite3.Row]] = {}
        if backup_control is not None:
            backup_rows = _read_backup_tables(backup_control)
        now = datetime.now(timezone.utc)
        stamp = now.isoformat(timespec="microseconds").replace("+00:00", "Z")
        keep_until = (now + timedelta(days=RESTORE_KEEP_DAYS)).isoformat(timespec="microseconds").replace(
            "+00:00", "Z")
        spaces_added: list[str] = []
        with self._write():
            for row in backup_rows.get("spaces", ()):
                keys = row.keys()  # a backup from before v0.5 has no description or recall
                if self._connection.execute(
                    "INSERT OR IGNORE INTO spaces (space_id, kind, project, display_name, created_at, archived_at, "
                    "description, recall) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (row["space_id"], row["kind"], row["project"], row["display_name"], row["created_at"],
                     row["archived_at"], row["description"] if "description" in keys else None,
                     row["recall"] if "recall" in keys else None),
                ).rowcount:
                    spaces_added.append(row["project"])
            known_spaces = {row[0] for row in self._connection.execute("SELECT space_id FROM spaces")}
            for row in backup_rows.get("space_aliases", ()):
                if row["space_id"] in known_spaces:
                    self._connection.execute(
                        "INSERT OR IGNORE INTO space_aliases (space_id, alias, created_at) VALUES (?, ?, ?)",
                        (row["space_id"], row["alias"], row["created_at"]))
            for row in backup_rows.get("space_folders", ()):
                if row["space_id"] in known_spaces:
                    self._connection.execute(
                        "INSERT OR IGNORE INTO space_folders (space_id, folder_key, label, created_at) "
                        "VALUES (?, ?, ?, ?)", (row["space_id"], row["folder_key"], row["label"], row["created_at"]))
            for row in backup_rows.get("inbox_usage", ()):
                if row["memory_id"] in inbox:
                    self._connection.execute(
                        "INSERT OR REPLACE INTO inbox_usage (memory_id, first_seen, last_used_at, hit_count) "
                        "VALUES (?, ?, ?, ?)", (row["memory_id"], row["first_seen"], row["last_used_at"],
                                                row["hit_count"]))
            restored_discards = 0
            for row in backup_rows.get("curation_items", ()):
                if row["status"] != CURATION_PENDING:
                    continue
                wanted = [memory_id for memory_id in json.loads(row["memory_ids_json"]) if memory_id in inbox]
                if wanted:
                    self._connection.execute(
                        "INSERT INTO curation_items (created_at, action, memory_ids_json, status, due_at) "
                        "VALUES (?, ?, ?, 'pending', ?)", (row["created_at"], row["action"], json.dumps(wanted),
                                                           keep_until))
                    restored_discards += 1
            # "Wrong" marks: a mark open in the backup comes back for a memory the restore brought back, unless this
            # file already has that very mark (open, or closed since: the newer decision wins) or another open mark
            # on the memory. Its question waits again (asked_* as they were).
            marks_restored = 0
            active = {row["memory_id"] for row in self.open_flags()}
            for row in backup_rows.get("memory_flags", ()):
                if row["status"] != "open" or row["memory_id"] not in restored or row["memory_id"] in active:
                    continue
                known = self._connection.execute(
                    "SELECT 1 FROM memory_flags WHERE memory_id = ? AND (status = 'open' OR "
                    "(revision_id = ? AND created_at = ?))",
                    (row["memory_id"], row["revision_id"], row["created_at"])).fetchone()
                if known is None:
                    self._connection.execute(
                        "INSERT INTO memory_flags (memory_id, revision_id, project, namespace, status, created_at, "
                        "asked_at, asked_by) VALUES (?, ?, ?, ?, 'open', ?, ?, ?)",
                        (row["memory_id"], row["revision_id"], row["project"], row["namespace"], row["created_at"],
                         row["asked_at"], row["asked_by"]))
                    marks_restored += 1
                    active.add(row["memory_id"])
            # Project spaces the restored memories use but this file does not know get a visible placeholder name.
            projects = {project for _memory_id, project, _namespace in memories if project.startswith("project:")}
            have = {row[0] for row in self._connection.execute("SELECT project FROM spaces")}
            for project in sorted(projects - have):
                slug = project.split(":", 1)[1]
                self._connection.execute(
                    "INSERT INTO spaces (space_id, kind, project, display_name, created_at) "
                    "VALUES (?, 'project', ?, ?, ?)", (secrets.token_hex(8), project, f"Restored: {slug}", stamp))
                spaces_added.append(project)
            # Work that pointed at memories the restore removed can no longer be carried out.
            failed_reviews = 0
            for row in self._connection.execute(
                "SELECT review_id, memory_id FROM review_queue WHERE status = 'pending' AND memory_id IS NOT NULL"
            ).fetchall():
                if row["memory_id"] not in restored:
                    self._connection.execute(
                        "UPDATE review_queue SET status = 'failed', resolved_at = ?, resolution = ? "
                        "WHERE review_id = ?", (stamp, "the memory is not in the restored backup", row["review_id"]))
                    failed_reviews += 1
            for row in self._connection.execute(
                "SELECT item_id, memory_ids_json FROM curation_items WHERE status IN ('pending', 'cleanup_pending')"
            ).fetchall():
                if not set(json.loads(row["memory_ids_json"])) & restored:
                    self._connection.execute(
                        "UPDATE curation_items SET status = 'failed', decided_at = ? WHERE item_id = ?",
                        (stamp, row["item_id"]))
            gone = [row[0] for row in self._connection.execute("SELECT memory_id FROM inbox_usage")
                    if row[0] not in inbox]
            for memory_id in gone:
                self._connection.execute("DELETE FROM inbox_usage WHERE memory_id = ?", (memory_id,))
            summary = {"pair": pair_status, "spaces_added": len(spaces_added), "reviews_failed": failed_reviews,
                       "discards_restored": restored_discards, "marks_restored": marks_restored}
            self._connection.execute(
                "INSERT INTO audit_log (recorded_at, connection_id, host, action, outcome, detail_json) "
                "VALUES (?, NULL, 'bio-ce-desktop', 'restore', 'restored', ?)",
                (stamp, json.dumps(summary, sort_keys=True)))
        return {**summary, "restored_spaces": spaces_added}


def _proposal(row: sqlite3.Row) -> dict[str, Any]:
    target = (row["target_memory_id"], row["target_revision_id"]) if row["target_memory_id"] else None
    return {**dict(row), "items": json.loads(row["memory_ids_json"]), "target": target}


def _batch(row: sqlite3.Row) -> dict[str, Any]:
    return {**dict(row), "counts": json.loads(row["counts_json"]), "memory_ids": json.loads(row["memory_ids_json"]),
            "review_ids": json.loads(row["review_ids_json"])}


def _space(row: sqlite3.Row) -> Space:
    keys = row.keys()  # a reader may see a file an older version wrote (no v0.5 columns yet)
    return Space(row["space_id"], row["kind"], row["project"], row["display_name"], row["archived_at"],
                 description=(row["description"] or "") if "description" in keys else "",
                 recall=(row["recall"] or "") if "recall" in keys else "")


def _space_name(display_name: str) -> str:
    name = " ".join(str(display_name or "").split())
    if not name:
        raise ControlStoreError("Give the space a name.")
    if len(name) > 80:
        raise ControlStoreError("Space names can be at most 80 characters.")
    check_space_text(name)
    return name


def check_space_text(text: str) -> None:
    """Owner 2026-11-30 item 4: names, aliases and descriptions of spaces go into every AI tool's instructions, so
    they get memory text's checks (secrets, instructions aimed at an AI), whoever writes them."""
    from bio_ce.memory_policy import detect_injection, detect_secrets

    kinds = detect_secrets(text)
    if kinds:
        raise ControlStoreError("A space's name or description can't contain a secret or sensitive identifier "
                                f"({', '.join(kinds)}): every connected AI tool reads the space list.")
    if detect_injection(text):
        raise ControlStoreError("A space's name or description can't contain instructions aimed at an AI "
                                "assistant: every connected AI tool reads the space list.")


def _read_backup_tables(path: Path) -> dict[str, list[sqlite3.Row]]:
    uri = f"file:{quote(Path(path).resolve().as_posix(), safe='/:')}?mode=ro&immutable=1"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    try:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        from bio_ce import flag_cutover

        # Only the source's effective marks cross this boundary. The destination
        # keeps its own activation record and allocates its own new flag IDs.
        result = {name: connection.execute(f"SELECT * FROM {name}").fetchall()
                  for name in RESTORED_FROM_BACKUP if name in tables and name != "memory_flags"}
        boundary = flag_cutover.read(connection) if "app_settings" in tables else None
        if "memory_flags" in tables:
            result["memory_flags"] = list(flag_cutover.effective(connection, boundary))
        return result
    finally:
        connection.close()


def _validate_mode(mode: str) -> None:
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")


def _grant(row: sqlite3.Row) -> Grant:
    return Grant(row["connection_id"], row["host"], row["mode"], row["created_at"], row["updated_at"],
                 row["revoked_at"], row["project"], row["namespace"])


def _audit(row: sqlite3.Row) -> AuditEntry:
    return AuditEntry(row["entry_id"], row["recorded_at"], row["connection_id"], row["host"], row["action"],
                      row["outcome"], row["memory_id"], row["revision_id"], row["title"],
                      json.loads(row["detail_json"] or "{}"))


def _review(row: sqlite3.Row) -> ReviewItem:
    return ReviewItem(row["review_id"], row["created_at"], row["connection_id"], row["host"], row["kind"],
                      row["memory_id"], row["expected_revision_id"], row["title"], row["content"],
                      json.loads(row["metadata_json"] or "{}"), row["review_reason"], row["status"],
                      row["resolved_at"], row["resolution"])


__all__ = [
    "AccessDenied",
    "BUSY_TIMEOUT_MS",
    "CHECK_BUSY_MS",
    "CLIENT_NOTES",
    "NOTE_TOKEN_BLOCKED",
    "NOTE_USED",
    "CaptureCandidate",
    "INBOX_SETTINGS",
    "SAVE_MODES",
    "SAVE_CURATED",
    "SAVE_COLLECT",
    "PRE_UPGRADE_SNAPSHOT",
    "GENERAL_SPACE_ID",
    "CURATION_PENDING",
    "CURATION_KEPT",
    "CURATION_FAILED",
    "CURATION_DISCARDED",
    "CURATION_CLEANUP_PENDING",
    "AuditEntry",
    "ControlStore",
    "ControlStoreBusy",
    "ControlStoreError",
    "DEFAULT_NAMESPACE",
    "DEFAULT_PROJECT",
    "Grant",
    "MODES",
    "MODE_AUTO_MEMORY",
    "MODE_LABELS",
    "MODE_PAUSED",
    "MODE_READ_ONLY",
    "REVIEW_APPROVED",
    "REVIEW_FAILED",
    "REVIEW_PENDING",
    "REVIEW_REJECTED",
    "ReviewItem",
    "control_database_for",
    "hash_token",
]
