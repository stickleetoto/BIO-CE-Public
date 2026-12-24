# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Local authority for one volatile project proposal or one fresh approved read.

SQLite handles belong to one request owner. No write transaction spans user input
or a transport exchange. The display side has no token and cannot persist a decision.
"""

from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
import time

from bio_ce.authorship import AI, USER_APP, author_of
from bio_ce.auto_memory import MAX_WRITES_PER_HOUR
from bio_ce.control_store import (
    BRAKE_EDIT, BRAKE_LIMITS, BRAKE_WINDOW_MINUTES, CURATION_CLEANUP_PENDING, ControlStore, control_database_for,
)
from bio_ce.handoff_payload import decode_state
from bio_ce.project_state import Evidence, ProjectState
from bio_ce.spaces import Space
from bio_ce.state_drafts import Binding, Reason, Unavailable, View
from bio_ce.storage.project_migration import _ExistingControl, _ExistingMemories
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.replacement_store import ReplacementStore
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from bio_ce.storage.state_ledger import StateLedger
from bio_ce.supersession import RankStatus, Rights


def _require(condition):
    if not condition:
        raise Unavailable()


def repository_id(database: Path) -> str:
    """Opaque pair identity. A copied or replaced file does not inherit an open review."""
    try:
        pair = []
        for path in (Path(database), control_database_for(database)):
            stat = path.stat()
            _require(path.is_file() and stat.st_ino)
            pair.append((stat.st_dev, stat.st_ino, getattr(stat, "st_birthtime_ns", 0)))
        _require(pair[0] != pair[1])
        return sha256(repr(pair).encode("ascii")).hexdigest()[:32]
    except Exception:
        raise Unavailable() from None


@dataclass(frozen=True, slots=True, repr=False)
class ReviewedSource:
    ref: Evidence
    title: str
    body: str
    author: str
    ai_written: bool
    revision_number: int
    # Part of the volatile receipt, never included in the AI response or rendered as text.
    continuity: tuple = ()


def _digest(rows):
    if not rows:
        return None
    data = json.dumps([asdict(row) for row in rows], ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")
    return sha256(data).hexdigest()


def require_evidence(store: SQLiteMemoryStore, control: ControlStore, space: Space,
                     state: ProjectState) -> tuple[ReviewedSource, ...]:
    """The caller enforces its grant and brackets these reads with stamps or both writer locks."""
    try:
        _require(space.space_id == state.space and not space.is_personal and space.archived_at is None
                 and control.space(state.space) == space)
        ensure_schema(store)
        refs = state.sources
        if not refs:
            return ()
        rows = []
        # The enclosing session fences permissions. A missing projection is
        # ambiguous if the latest event still requires a stop or replacement.
        rights = Rights(0, frozenset(refs), frozenset())
        links = ReplacementStore(store, lambda: rights, scope_of={space.space_id: space.curated}.__getitem__)
        result = links.current_checked(refs)
        _require(result.status is RankStatus.COMPLETE and result.rows == refs)
        # Do not use the best-effort flag helper. An error here must refuse the whole revision.
        flags = {row["memory_id"] for row in control.open_flags()}
        # Do not attach new evidence between a confirmed erase intent and its cleanup.
        pending = {key for item in control.curation_items(statuses=(CURATION_CLEANUP_PENDING,))
                   for key in item["memory_ids"]}
        for ref in refs:
            _require(ref.space == space.space_id and ref.memory_id not in flags and ref.memory_id not in pending)
            revision = store.read(space.curated, ref.memory_id)
            _require(revision.revision_id == ref.revision_id)
            _require(type(revision.revision_number) is int and revision.revision_number > 0)
            source = revision.source
            meta = source.metadata or {}
            _require(not meta.get("guess"))
            _require(type(revision.content) is str and revision.content.strip())
            # Host-supplied evidence labels describe a proposal, never the person's approval.
            # The native reviewer must display the actual revision even for a manual source.
            author = author_of(source)
            if source.source_type == "user-entered":
                _require(author["kind"] in (USER_APP, "unknown"))
                rows.append(ReviewedSource(ref, revision.title, revision.content, USER_APP, False,
                                           revision.revision_number))
            else:
                _require(source.source_type == "ai-auto-memory"
                         and meta.get("evidence") in ("user_confirmed", "user_stated"))
                for item in state.items:
                    if item.source == ref and item.origin in ("user_confirmed", "user_stated"):
                        _require(item.origin == meta["evidence"])
                host = author.get("host") if author["kind"] == AI else meta.get("host")
                if host not in ("codex", "claude", "claude_desktop", "other"):
                    host = "unknown"
                rows.append(ReviewedSource(ref, revision.title, revision.content, host, True,
                                           revision.revision_number))
        return tuple(rows)
    except Exception:
        raise Unavailable() from None


def _continuity(store, control, ref):
    """Detect a round trip even if both endpoints have the same visible scope and revision."""
    key = (ref.memory_id,)
    stamp = store._connection.execute(
        "SELECT updated_at FROM memories WHERE memory_id=? AND current_revision_id=?",
        (*key, ref.revision_id)).fetchone()
    _require(stamp is not None)
    last_move = control._connection.execute(
        "SELECT move_id,undone_by FROM space_moves WHERE memory_id=? ORDER BY rowid DESC LIMIT 1", key).fetchone()
    last_mark = control._connection.execute(
        "SELECT flag_id,status,closed_at FROM memory_flags WHERE memory_id=? ORDER BY flag_id DESC LIMIT 1",
        key).fetchone()
    return stamp[0], tuple(last_move or ()), tuple(last_mark or ())


def _target(control, cid, sid, token, *, display=False, write=False):
    control.require_flag_cutover()
    if display:
        grant = control.grant(cid)
    else:
        _require(type(token) is str and token)
        grant = control.authenticate(cid, token)
    _require(grant.active and grant.can_read and (grant.can_write or not write))
    space = control.space(sid)
    readable, writable = control.space_access(cid, space)
    _require(not space.is_personal and space.archived_at is None and readable and (writable or not write))
    # Relevant grants include their change times. Explicit per-space rows override
    # defaults. The archive generation survives a rapid archive/unarchive cycle.
    db = control._connection
    settings = db.execute(
        "SELECT all_projects, updated_at FROM connection_settings WHERE connection_id=?", (cid,)).fetchone()
    explicit = db.execute(
        "SELECT can_read, can_write FROM connection_spaces WHERE connection_id=? AND space_id=?", (cid, sid)
    ).fetchone()
    archive = db.execute("SELECT value FROM app_settings WHERE key=?", ("archive." + sid,)).fetchone()
    return grant, space, tuple(settings or ()), tuple(explicit or ()), tuple(archive or ())


def _is_withdrawal(record):
    # The ledger has already verified chain membership, a parent and an empty body.
    return (record is not None and record.action == "withdraw" and record.state is None
            and record.author == record.editor == record.confirmed_by == "user_app")


class ProjectReader:
    def __init__(self, database, connection_id, token):
        self.database = Path(database).resolve()
        self._cid, self._token = connection_id, token

    def read(self, connection_id, space_id):
        return self._read(connection_id, space_id, filtered=False)

    def filtered_revision(self, connection_id, space_id):
        """For an explicit replacement request. Never return filtered content, history or a withdrawal."""
        return self._read(connection_id, space_id, filtered=True)

    def withdrawn_revision(self, connection_id, space_id):
        """Only an explicit writer lookup gets the exact empty base, never the preceding approval."""
        return self._read(connection_id, space_id, filtered=False, withdrawn=True)

    def _read(self, connection_id, space_id, *, filtered, withdrawn=False):
        try:
            _require(connection_id == self._cid)
            identity = repository_id(self.database)
            with ControlStore(control_database_for(self.database), read_only=True) as control, \
                    SQLiteMemoryStore(self.database, read_only=True) as store:
                initial = control.access_stamp(), store.data_version()
                write = filtered or withdrawn
                target = _target(control, self._cid, space_id, self._token, write=write)
                record = StateLedger(store, space_id)._internal_head()
                if withdrawn:
                    if not _is_withdrawal(record):
                        return None
                    result = record.revision
                else:
                    if record is None or record.state is None:
                        return None
                    # A filtered ID can itself disclose the existence of an invalid source.
                    require_evidence(store, control, target[1], record.state)
                    current = record.screened()
                    if current.filtered != filtered:
                        return None
                    if filtered:
                        result = current.revision
                    else:
                        when = datetime.fromisoformat(current.recorded_at)
                        result = {"revision": current.revision, "author": current.author.split(".")[0],
                                  "updated_at": current.recorded_at,
                                  "days_ago": max(0, (datetime.now(timezone.utc) - when).days),
                                  "payload": json.loads(current.state.encode())}
                _require(_target(control, self._cid, space_id, self._token, write=write) == target)
                _require(repository_id(self.database) == identity)
                _require((control.access_stamp(), store.data_version()) == initial)
                return result
        except Exception:
            return None


def _check_origin(current, proposal, host):
    previous = {item.key: item for item in current.items} if current else {}
    for item in proposal.items:
        if previous.get(item.key) == item:
            continue
        _require(item.author == host)
        if item.kind not in ("decision", "purpose", "constraint"):
            _require(item.origin in ("observation", "result", "assessment", "proposal"))


def _check_edits(before, proposal, approved):
    # Only failure text is editable. Excluding an item restores the previous
    # item (if any). Neither operation grants permission to rewrite a task.
    _require(proposal.space == approved.space and proposal.tasks == approved.tasks)
    prior = {item.key: item for item in before.items} if before else {}
    original = {item.key: item for item in proposal.items}
    present = set()
    retained = []
    for item in approved.items:
        new = original.get(item.key)
        present.add(item.key)
        if item == prior.get(item.key):
            continue
        _require(new is not None and (item == new or
                 (new.kind == "failed" and replace(new, body=item.body) == item)))
        retained.append(item.key)
    _require(all(key in present for key in original.keys() & prior.keys()))
    _require(retained == [key for key in original if key in set(retained)])


def _stamp(control):
    db = control._connection
    return db, db.total_changes, int(db.execute("PRAGMA data_version").fetchone()[0])


class ProjectSession:
    """Single use, authenticated at open, on every display and before committing."""

    def __init__(self, database, binding, proposal, expected, *, peer_live: Callable[[], bool],
                 token: str, seconds=900):
        self._database = Path(database).resolve()
        self.binding, self._proposal, self._expected = binding, proposal, expected
        self._peer, self._token, self._display = peer_live, token, False
        self._lifetime = seconds
        self._closed = self._consumed = self._started = False
        self._handles = ExitStack()

    @classmethod
    def for_display(cls, database, binding, proposal, expected, *, peer_live, seconds=900):
        session = cls(database, binding, proposal, expected, peer_live=peer_live, token=None, seconds=seconds)
        session._display = True
        return session

    def __enter__(self):
        _require(not self._started and not self._closed)
        self._started = True
        try:
            b = self.binding
            _require(type(b) is Binding and b.valid() and type(self._proposal) is ProjectState
                     and b.space == self._proposal.space and b.repository == repository_id(self._database)
                     and type(self._lifetime) in (int, float) and math.isfinite(self._lifetime)
                     and 0 < self._lifetime <= 900)
            self._deadline = time.monotonic() + self._lifetime
            self._live()
            path = control_database_for(self._database)
            # Establish permission before opening a writer. These handles never initialize the pair.
            with ControlStore(path, read_only=True) as check:
                self._target = _target(check, b.connection, b.space, self._token, display=self._display, write=True)
            self._control = self._handles.enter_context(
                ControlStore(path, read_only=True) if self._display else _ExistingControl(path))
            self._store = self._handles.enter_context(
                SQLiteMemoryStore(self._database, read_only=True) if self._display else _ExistingMemories(self._database))
            self._presented = None
            self._ledger = StateLedger(self._store, b.space)
            self._original = self._ledger._internal_head()
            self._initial = self._original.screened() if self._original is not None else None
            self._before = None if self._initial is None else self._initial.state
            self._filtered = self._initial is not None and self._initial.filtered
            self._withdrawn = _is_withdrawal(self._initial)
            _require(self._initial is None or self._before is not None or self._filtered or self._withdrawn)
            _require(self._expected is None or type(self._expected) is str)
            _require((None if self._initial is None else self._initial.revision) == self._expected)
            self._actor = self._target[0].host + "." + b.connection
            self._other = self._initial is not None and self._initial.author != self._actor
            _check_origin(self._before, self._proposal, self._target[0].host)
            self._evidence = self._check()
            return self
        except Exception:
            self.close()
            raise Unavailable() from None

    def _live(self):
        _require(not self._closed and self._started and time.monotonic() < self._deadline
                 and self._peer() is True and repository_id(self._database) == self.binding.repository
                 and time.monotonic() < self._deadline)

    def _check(self):
        # Data versions fence a single short read, never the entire review. Re-read a
        # racing snapshot, but never retry a revoked grant, changed head or evidence.
        for _ in range(3):
            self._live()
            start = _stamp(self._control), self._store.data_version()
            rows = self._validate()
            self._live()
            if start == (_stamp(self._control), self._store.data_version()):
                return rows
        raise Unavailable()

    def _validate(self):
        b, control, store = self.binding, self._control, self._store
        _require(_target(control, b.connection, b.space, self._token,
                         display=self._display, write=True) == self._target)
        _require(not control.brakes(b.connection) and not control.write_cap_reached(b.connection, MAX_WRITES_PER_HOUR))
        if self._other:
            window = timedelta(minutes=BRAKE_WINDOW_MINUTES)
            _require(control.changes_since(b.connection, window, kind=BRAKE_EDIT) < BRAKE_LIMITS[BRAKE_EDIT])
        previous = self._ledger._internal_head()
        _require(self._original == previous)
        if previous is not None:
            _require(self._initial == previous.screened())
            if self._filtered:
                # Recheck the hidden target without disclosing its evidence to the proposing host.
                checked = require_evidence(store, control, self._target[1], previous.state)
                # Retain only the continuity stamp here. Hidden sources are never
                # added to the displayed evidence or the proposal's visible refs.
                hidden = tuple(_continuity(store, control, row.ref) for row in checked)
                _require(hidden == getattr(self, "_hidden_continuity", hidden))
                self._hidden_continuity = hidden
        rows = {}
        for state in (self._before, self._proposal):
            if state is not None:
                for row in require_evidence(store, control, self._target[1], state):
                    row = replace(row, continuity=_continuity(store, control, row.ref))
                    _require(rows.setdefault(row.ref, row) == row)
        result = tuple(rows.values())
        _require(result == getattr(self, "_evidence", result))
        return result

    def evidence_for_review(self) -> tuple[ReviewedSource, ...]:
        """Read only in the native peer, never from a host tool or web bridge."""
        _require(self._display and not self._consumed)
        rows = self._check()
        self._presented = rows
        return rows

    def review_digest(self):
        """Receipt of the actual display input. Authority comes from the pinned decision."""
        _require(self._display and not self._consumed and self._presented is not None)
        _require(self._presented == self._check())
        return _digest(self._presented)

    def current(self, binding):
        try:
            _require(not self._consumed and binding == self.binding)
            self._check()
            refs = set(self._proposal.sources)
            if self._before is not None:
                refs.update(self._before.sources)
            return View(binding, self._expected, self._before, frozenset(refs),
                        filtered=self._filtered or self._withdrawn, withdrawn=self._withdrawn)
        except Exception:
            return None

    def permits(self, binding, proposed):
        try:
            _require(type(proposed) is ProjectState and self.current(binding) is not None)
            _check_edits(self._before, self._proposal, proposed)
            return True
        except Exception:
            return False

    def commit_review(self, payload, *, generation, confirm, evidence_digest=None):
        """Called by the pinned MCP worker only, never exported as an operation."""
        _require(not self._consumed and not self._display)
        self._consumed = True
        uncertain = False
        try:
            self._check()
            _require(type(payload) is bytes and type(generation) is int and 0 <= generation < 2**63)
            final = decode_state(payload)
            _require(payload == final.encode() and (generation or payload == self._proposal.encode()))
            _check_edits(self._before, self._proposal, final)
            _require(evidence_digest == _digest(self._evidence))
            _require(final != self._before and confirm() is True)
            self._check()
            b = self.binding
            with self._control.held_write():
                with self._store.together():
                    _require(evidence_digest == _digest(self._check()))
                    require_evidence(self._store, self._control, self._target[1], final)
                    # Restart is an independent approval with no inherited items or evidence.
                    # The writer checks the same withdrawal ID again inside this transaction.
                    save = self._ledger.restart if self._withdrawn else self._ledger.append
                    revision = save(
                        self._expected, final, author=self._actor,
                        editor="user_app" if generation else self._actor, confirmed_by="user_app")
                    self._live()
                    uncertain = True
                self._control.record(host=self._target[0].host, connection_id=b.connection, action="project-state",
                                     outcome="created" if self._initial is None else "updated",
                                     detail={"other_author": self._other})
            self._live()
            snapshot = ProjectReader(self._database, b.connection, self._token).read(b.connection, b.space)
            _require(snapshot and snapshot["revision"] == revision and snapshot["payload"] == json.loads(payload))
            return revision
        except Exception:
            raise Unavailable(Reason.UNKNOWN if uncertain else Reason.UNAVAILABLE) from None

    def close(self):
        self._closed = True
        self._token = self._proposal = self._before = self._initial = None
        self._original = self._hidden_continuity = self._evidence = self._presented = None
        try:
            self._handles.close()
        except Exception:
            raise Unavailable() from None

    def __exit__(self, *_):
        self.close()
