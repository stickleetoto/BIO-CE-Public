# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Approved history only. The caller owns authorization, review and the outer transaction.

No method accepts a host-supplied decision. No ordinary memory, search index or control
row contains a state value. The current pointer is the only visibility boundary.
"""

from dataclasses import dataclass, replace
from datetime import datetime, timezone
import json
import re
from secrets import token_hex

from bio_ce.core.models import validate_revision_id
from bio_ce.handoff_payload import _parse_stored_state, _screen_state, decode_state
from bio_ce.project_state import ProjectState, _StoredFields, _key
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.sqlite_store import SQLiteMemoryStore, _revision_id


class StateUnavailable(RuntimeError):
    def __init__(self):
        super().__init__("Project state unavailable.")


@dataclass(frozen=True, slots=True, repr=False)
class StoredState:
    revision: str
    parent: str | None
    action: str
    restored_from: str | None
    author: str
    editor: str
    confirmed_by: str
    recorded_at: str
    state: _StoredFields | None
    filtered: bool = False

    def screened(self) -> "StoredState":
        """Keep the revision fence but never reveal a rejected body to a host."""
        if self.state is None:
            return self
        visible = _screen_state(self.state)
        return replace(self, state=visible, filtered=visible is None)


def _encoded(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def _validate_actor(author: str, editor: str, confirmed_by: str) -> None:
    known = ("codex", "claude", "claude_desktop", "user_app", "other")
    if (type(author) is not str or (author not in known and not re.fullmatch(
            r"(?:codex|claude|claude_desktop|other)\.conn_[0-9a-f]{16}", author))
            or editor not in ("user_app", author) or confirmed_by != "user_app"):
        raise StateUnavailable()


class StateLedger:
    """Never infer first use from a missing revision. Withdrawals retain their own head."""

    def __init__(self, store: SQLiteMemoryStore, space: str):
        _key(space)  # A policy change must not prevent withdrawal by stable space ID.
        self.store = store
        self.space = space
        ensure_schema(store)

    def _chain(self) -> list[str]:
        conn = self.store._connection
        head = conn.execute("SELECT rev FROM state_head WHERE space=?", (self.space,)).fetchone()
        parents = dict(conn.execute("SELECT rev,parent FROM state_revision WHERE space=?", (self.space,)))
        current = head[0] if head is not None else None
        chain = []
        while current is not None:
            if current not in parents:
                raise StateUnavailable()
            chain.append(current)
            current = parents.pop(current)
        if parents:
            raise StateUnavailable()
        return chain

    def _check_reference(self, memory: str, revision: str, *, stale: bool) -> None:
        """A stale source must still be an intact revision of this particular memory."""
        conn = self.store._connection
        target = conn.execute("SELECT current_revision_id FROM memories WHERE memory_id=?", (memory,)).fetchone()
        if target is None or (not stale and target[0] != revision):
            raise StateUnavailable()
        previous = None
        found = False
        for number, row in enumerate(conn.execute(
                "SELECT revision_id,revision_number,previous_revision_id,kind FROM revisions "
                "WHERE memory_id=? ORDER BY revision_number", (memory,)), 1):
            if (row["revision_number"] != number or row["previous_revision_id"] != previous
                    or (number == 1) != (row["kind"] == "assertion")):
                raise StateUnavailable()
            previous = validate_revision_id(row["revision_id"])
            if previous == revision:
                found = row["kind"] in ("assertion", "revision")
        if not found or previous != target[0]:
            raise StateUnavailable()
        # Check the referenced revision against its original immutable fields.
        # A move changes the memory's scope, never this revision's contents.
        original = conn.execute(
            "SELECT * FROM revisions WHERE memory_id=? AND revision_id=?", (memory, revision)).fetchone()
        if original is None:
            raise StateUnavailable()
        values = dict(original)
        del values["revision_id"]
        if _revision_id(values) != revision:
            raise StateUnavailable()

    def _load(self, chain: list[str], revision: str, *, withdrawal_only: bool = False,
              erased: bool = False) -> StoredState:
        if revision not in chain:
            raise StateUnavailable()
        conn = self.store._connection
        row = conn.execute(
            "SELECT * FROM state_revision WHERE rev=? AND space=?", (revision, self.space)
        ).fetchone()
        if row is None or row["impaired"] != int(erased) or (erased and not withdrawal_only):
            raise StateUnavailable()
        try:
            _validate_actor(row["author"], row["editor"], row["confirmed_by"])
            stamp = row["recorded_at"]
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", stamp):
                raise StateUnavailable()
            datetime.fromisoformat(stamp)
            action, restored = row["action"], row["restored_from"]
            if (action not in ("approve", "restore", "withdraw") or (action == "restore") != (restored is not None)
                    or (restored is not None and restored not in chain[chain.index(revision) + 1:])):
                raise StateUnavailable()
            if restored is not None:
                # A withdrawal has no state to restore. Check only provenance
                # here: permanent erasure can remove items from both revisions.
                origin = conn.execute(
                    "SELECT action FROM state_revision WHERE rev=? AND space=?", (restored, self.space)
                ).fetchone()
                if origin is None or origin[0] not in ("approve", "restore"):
                    raise StateUnavailable()
            # The two counts in the opaque ID also catch loss of a final part.
            counts = re.fullmatch(r"s[0-9a-f]{32}-(0|[1-9][0-9]*)-(0|[1-9][0-9]*)", revision)
            if counts is None:
                raise StateUnavailable()
            total = {"tasks": int(counts[1]), "items": int(counts[2])}
            sections = {"items": [], "tasks": []}
            following = {"items": 0, "tasks": 0}
            size = 0
            for part in conn.execute("SELECT * FROM state_part WHERE rev=? ORDER BY section,pos", (revision,)):
                fragment, name = part["fragment"], part["section"]
                if (part["invalid"] not in (0, 1) or (part["invalid"] and not withdrawal_only)
                        or name not in sections or type(fragment) is not bytes or type(part["pos"]) is not int
                        or not following[name] <= part["pos"] < total[name]
                        # Permanent deletion removes only the items that cite the memory.
                        or (part["pos"] != following[name] and not (erased and name == "items"))):
                    raise StateUnavailable()
                following[name] = part["pos"] + 1
                size += len(fragment)
                if size > 32 * 1024:
                    raise StateUnavailable()
                value = json.loads(fragment)
                if type(value) is not dict or _encoded(value) != fragment:
                    raise StateUnavailable()
                source = value.get("source")
                expected = (None, None) if source is None else (source["memory_id"], source["revision_id"])
                if (part["memory"], part["evidence_rev"]) != expected:
                    raise StateUnavailable()
                if part["invalid"] and (name != "items" or source is None):
                    raise StateUnavailable()
                if withdrawal_only and source is not None:
                    self._check_reference(*expected, stale=bool(part["invalid"]))
                sections[name].append(value)
            # An erased revision must have lost an item. The marker alone, or a
            # loss without the marker, is damage and never a withdrawal reason.
            if (len(sections["tasks"]) != total["tasks"]
                    or (len(sections["items"]) < total["items"]) != erased):
                raise StateUnavailable()
            if action == "withdraw":
                if size or row["parent"] is None or withdrawal_only:
                    raise StateUnavailable()
                state = None
            else:
                state = _parse_stored_state(_encoded({"space": self.space, "version": 1, **sections}))
                if withdrawal_only:
                    state = None  # Never expose an invalid source or its associated document.
            return StoredState(revision, row["parent"], action, restored, row["author"], row["editor"],
                               row["confirmed_by"], stamp, state)
        except (KeyError, ValueError, TypeError, RecursionError, OverflowError):
            raise StateUnavailable() from None

    def withdrawable_head(self, *, erased: bool = False) -> StoredState:
        """Owner-only comparison target. No payload, policy fallback or implicit restoration.

        With a deletion marker and missing items, the cause of the loss is unknown.
        Verify all surviving records and allow only a content-free withdrawal.
        This never certifies the revision as healthy or reconstructs missing data.
        """
        with self.store._read_transaction():
            chain = self._chain()
            if not chain:
                raise StateUnavailable()
            return self._load(chain, chain[0], withdrawal_only=True, erased=erased)

    def head(self) -> StoredState | None:
        current = self._internal_head()
        return current.screened() if current is not None else None

    def _internal_head(self) -> StoredState | None:
        with self.store._read_transaction():
            chain = self._chain()
            return self._load(chain, chain[0]) if chain else None

    def revision(self, revision: str) -> StoredState:
        with self.store._read_transaction():
            return self._load(self._chain(), revision).screened()

    def _require_transaction(self) -> None:
        if not getattr(self.store, "_together", 0) or not self.store._connection.in_transaction:
            raise StateUnavailable()

    def _write(self, expected: str | None, state: ProjectState | None, action: str, restored: str | None,
               author: str, editor: str, confirmed_by: str, *, restart: bool = False, erased: bool = False) -> str:
        self._require_transaction()
        _validate_actor(author, editor, confirmed_by)
        head = self.withdrawable_head(erased=erased) if action == "withdraw" else self._internal_head()
        if (None if head is None else head.revision) != expected:
            raise StateUnavailable()
        # A withdrawal is never an empty ledger. Only an explicit restore or
        # a separately reviewed new approval can follow this exact withdrawal.
        withdrawn = head is not None and head.action == "withdraw"
        if withdrawn != (action == "restore" or restart):
            raise StateUnavailable()
        if state is not None:
            if (type(state) is not ProjectState or state.space != self.space
                    or (head and head.state and state.encode() == head.state.encode())):
                raise StateUnavailable()
            payload = state.encode()
            if decode_state(payload) != state:
                raise StateUnavailable()
            decoded = json.loads(payload)
        else:
            decoded = {"tasks": [], "items": []}
        revision = f"s{token_hex(16)}-{len(decoded['tasks'])}-{len(decoded['items'])}"
        when = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        conn = self.store._connection
        conn.execute(
            """INSERT INTO state_revision
               (rev,space,parent,action,restored_from,author,editor,confirmed_by,recorded_at)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (revision, self.space, expected, action, restored, author, editor, confirmed_by, when))
        for section in ("tasks", "items"):
            for pos, part in enumerate(decoded[section]):
                source = part.get("source") or {}
                conn.execute("""INSERT INTO state_part (rev,section,pos,fragment,memory,evidence_rev)
                                VALUES(?,?,?,?,?,?)""",
                             (revision, section, pos, _encoded(part), source.get("memory_id"),
                              source.get("revision_id")))
        if expected is None:
            conn.execute("INSERT INTO state_head(space,rev) VALUES (?,?)", (self.space, revision))
        elif conn.execute("UPDATE state_head SET rev=? WHERE space=? AND rev=?",
                          (revision, self.space, expected)).rowcount != 1:
            raise StateUnavailable()
        saved = self._internal_head()
        if (saved is None or saved.revision != revision or (saved.state is None) != (state is None)
                or (state is not None and (saved.state.encode() != payload or saved.screened().state != state))):
            raise StateUnavailable()
        return revision

    def append(self, expected: str | None, state: ProjectState, *, author: str, editor: str, confirmed_by: str) -> str:
        with self.store._lock:
            if type(state) is not ProjectState:
                raise StateUnavailable()
            return self._write(expected, state, "approve", None, author, editor, confirmed_by)

    def restart(self, expected: str, state: ProjectState, *, author: str, editor: str, confirmed_by: str) -> str:
        """Append a fresh approval only against the reviewed withdrawal, never its prior payload."""
        with self.store._lock:
            if type(expected) is not str or type(state) is not ProjectState:
                raise StateUnavailable()
            return self._write(expected, state, "approve", None, author, editor, confirmed_by, restart=True)

    def withdraw(self, expected: str, *, erased: bool = False) -> str:
        """Only the owner's review passes ``erased``, after showing that cited evidence is gone."""
        with self.store._lock:
            return self._write(expected, None, "withdraw", None, "user_app", "user_app", "user_app", erased=erased)

    def restore(self, expected: str, revision: str) -> str:
        with self.store._lock:
            self._require_transaction()
            source = self.revision(revision)
            if source.state is None:
                raise StateUnavailable()
            return self._write(expected, source.state, "restore", revision, source.author, "user_app", "user_app")

    def erase(self, expected: str) -> None:
        """Allow explicit erasure even when a dependency has already been purged."""
        with self.store._lock:
            self._require_transaction()
            chain = self._chain()
            if not chain or chain[0] != expected:
                raise StateUnavailable()
            conn = self.store._connection
            conn.execute("DELETE FROM state_part WHERE rev IN (SELECT rev FROM state_revision WHERE space=?)",
                         (self.space,))
            conn.execute("DELETE FROM state_revision WHERE space=?", (self.space,))
            if conn.execute("DELETE FROM state_head WHERE space=? AND rev=?", (self.space, expected)).rowcount != 1:
                raise StateUnavailable()
