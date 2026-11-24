# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Apply memory changes proposed by a connected AI host, and user review of them.

Every proposal passes :mod:`bio_ce.memory_policy` first. Accepted changes are
written through the normal :class:`SQLiteMemoryStore` API (atomic, revision
checked) with the host, connection, category, confidence, and evidence kept in
the revision's source metadata. Everything else is either refused or parked in
the review queue, and every outcome is written to the audit log.
"""

from __future__ import annotations

from contextlib import nullcontext
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

from bio_ce.authorship import (
    AUTHOR,
    VIA_REVIEW,
    ai_author,
    author_of,
    client_matches,
    handled,
    user_author,
    with_author,
)
from bio_ce.flags import REFUSED, is_marked
from bio_ce.control_store import (
    BRAKE_EDIT,
    BRAKE_LIMITS,
    BRAKE_RETRACT,
    BRAKE_WINDOW_MINUTES,
    AccessDenied,
    ControlStore,
    ControlStoreError,
    REVIEW_APPROVED,
    REVIEW_FAILED,
    REVIEW_PENDING,
    REVIEW_REJECTED,
    SAVE_COLLECT,
    ReviewItem,
)
from bio_ce.core.models import (
    MemoryNotFoundError,
    MemoryRevision,
    MemoryScope,
    RevisionConflictError,
    SourceProvenance,
    validate_revision_id,
)
from bio_ce.memory_policy import (
    DUPLICATE,
    INVALID_REQUEST,
    PERSONAL_PATH_REASON,
    REFUSAL_NEXT_STEPS,
    REJECT,
    REVIEW,
    STORE,
    Decision,
    CHANGE_TYPES,
    decide_collect,
    decide_create,
    decide_update,
    detect_secrets,
    normalize,
    prepare_text,
)
from bio_ce.inbox import _kept_chain, _kept_in, erase_kept_for, kept_originals
from bio_ce.spaces import PERSONAL_SPACE, Space
from bio_ce.storage.sqlite_store import INBOX_SUFFIX, SQLiteMemoryStore


# v0.5 V4 (BIO_CE_V05_MODEL.md §10): the fixed list of refusal codes an AI tool can get (tested).
REFUSAL_CODES = frozenset({
    "needs_user_confirmation", "refused_content", "not_lasting", "invalid_request", "stale_revision",
    "rate_limited", "space_required", "marked_wrong", "brake", "space_exists", "daily_limit", "personal_out",
})


def refusal(code: str, message: str, next_step: str, **extra: Any) -> dict[str, Any]:
    """v0.5 V4 (BIO_CE_V05_MODEL.md §10): the one shape of every refusal. Nothing was stored or changed.

    ``reasons`` repeats ``message`` for hosts that read the v0.4 field."""
    if code not in REFUSAL_CODES:
        raise ValueError(f"unknown refusal code {code!r}")
    return {"status": "refused", "code": code, "message": message, "next_step": next_step, "reasons": [message],
            **{key: value for key, value in extra.items() if value is not None}}


AUTO_SOURCE_TYPE = "ai-auto-memory"
APPROVED_SOURCE_TYPE = "ai-suggested-user-approved"
MAX_WRITES_PER_HOUR = 30


class AutoMemoryWriter:
    """Write path for one authenticated host connection."""

    def __init__(
        self,
        database: str | Path,
        control: ControlStore,
        *,
        scope: MemoryScope,
        connection_id: str,
        max_writes_per_hour: int = MAX_WRITES_PER_HOUR,
        client: Mapping[str, Any] | None = None,
    ) -> None:
        self.database = Path(database).expanduser().resolve()
        self.control = control
        self.scope = scope
        self.connection_id = connection_id
        self.max_writes_per_hour = max_writes_per_hour
        # Work A (owner 2026-11-21): the MCP client's clientInfo as it sent it, recorded with every revision this
        # connection writes, and the model's own report for the current call. Neither decides the author's host.
        self.client = dict(client) if client else None
        self.model: str | None = None

    # Public operations ------------------------------------------------------

    def create(
        self,
        *,
        title: str,
        content: str,
        category: str,
        confidence: str,
        evidence: str,
        reason: str = "",
        model: str | None = None,
    ) -> dict[str, Any]:
        self.model = model
        host = self._authorize_write()
        # v0.5 V4 (BIO_CE_V05_MODEL.md §1.1): one path for every connection. The old saving mode (collect) is not
        # read; nothing goes to an inbox or the review queue, and a local path is stored like any other text (M12).
        prepared = prepare_text(title, content, profile=os.environ.get("USERPROFILE"))
        if prepared.rejection is not None:
            detail = self._detail(category=category, confidence=confidence, evidence=evidence, reason=reason,
                                  decision=prepared.rejection.summary)
            return self._rejected(host, "create", prepared.rejection, title, detail)
        title, content = prepared.title, prepared.content
        store = SQLiteMemoryStore(self.database)
        try:
            existing, where = self._similar_everywhere(store, f"{title}\n{content}")
            decision = decide_create(
                title=title, content=content, category=category, confidence=confidence,
                evidence=evidence, existing=existing,
            )
            detail = self._detail(category=category, confidence=confidence, evidence=evidence, reason=reason,
                                  decision=decision.summary, paths_redacted=prepared.paths_redacted)
            if decision.action == REJECT:
                return self._rejected(host, "create", decision, title, detail)
            if decision.action == DUPLICATE:
                space = where[decision.duplicate_of]
                self.control.record(host=host, connection_id=self.connection_id, action="create",
                                    outcome="duplicate", memory_id=decision.duplicate_of, title=title,
                                    detail={**detail, "existing_space": space.space_id})
                current = store.read(space.curated, decision.duplicate_of)
                result = {"status": "already_exists", "memory_id": current.memory_id,
                          "revision_id": current.revision_id, "existing_space": space.display_name,
                          "reasons": list(decision.reasons)}
                if space.curated != self.scope:  # M16: the same text in another space the connection can read
                    result["next_step"] = (f"It is in the space {space.display_name!r}. If this memory belongs in the "
                                           "space you asked for, move it with bio_memory_move; otherwise leave it.")
                return result
            refused = self._rate_refusal(host, "create")
            if refused is not None:
                return refused
            with self.control.held_write():  # a locked control file fails here, before the memory is stored
                revision = store.add(self.scope, title=title, content=content,
                                     source=self._source(category, confidence, evidence, reason))
                self.control.record(host=host, connection_id=self.connection_id, action="create",
                                    outcome="created", memory_id=revision.memory_id,
                                    revision_id=revision.revision_id, title=title, detail=detail)
            similar = self._similar_notice(store, decision.similar, where)
        finally:
            store.close()
        result = {"status": "created", "memory_id": revision.memory_id, "revision_id": revision.revision_id,
                  "revision_number": revision.revision_number}
        if similar:  # v0.5 (M1): stored, and the similar ones are named with their space
            result["similar"] = similar
            result["next_step"] = ("Clean up (bio_memory_update or bio_memory_retract) only if you are sure it is the "
                                   "same fact; otherwise leave both as they are.")
        return self._redacted(result, prepared)

    def _similar_notice(self, store: SQLiteMemoryStore, memory_ids, where: Mapping[str, Space]
                        ) -> list[dict[str, Any]]:
        found = []
        for memory_id in memory_ids:
            space = where[memory_id]
            try:
                revision = store.read(space.curated, memory_id)
            except MemoryNotFoundError:
                continue
            found.append({"memory_id": memory_id, "space": space.display_name, "title": revision.title,
                          "content": revision.content})
        return found

    def _readable_spaces(self) -> list[Space]:
        """M16: the spaces this connection can read, the one written to first. Personal only when writing to it,
        so a personal memory never shows in the answer to a write elsewhere."""
        mine: list[Space] = []
        others: list[Space] = []
        try:
            spaces = [*self.control.spaces(), PERSONAL_SPACE]
        except Exception:  # noqa: BLE001 - without the list, only the space written to is compared
            spaces = []
        for space in spaces:
            if space.curated == self.scope:
                mine.append(space)
            elif not space.is_personal and self.control.space_access(self.connection_id, space)[0]:
                others.append(space)
        if not mine:  # a grant bound to one scope, or a space the list does not show
            mine.append(Space("bound", "bound", self.scope.project, self.scope.project,
                              namespace=self.scope.namespace))
        return mine + others

    def _similar_everywhere(self, store: SQLiteMemoryStore, text: str
                            ) -> tuple[tuple[tuple[str, str], ...], dict[str, Space]]:
        found: list[tuple[str, str]] = []
        where: dict[str, Space] = {}
        for space in self._readable_spaces():
            for memory_id, other in self._similar(store, text, scope=space.curated):
                if memory_id not in where:
                    where[memory_id] = space
                    found.append((memory_id, other))
        return tuple(found), where

    def update(
        self,
        *,
        memory_id: str,
        expected_revision_id: str,
        title: str,
        content: str,
        change_type: str,
        confidence: str,
        evidence: str,
        reason: str = "",
        model: str | None = None,
        resolving: bool = False,
    ) -> dict[str, Any]:
        """``resolving``: the fix the user gave for a memory they marked wrong (bio_memory_resolve_flag); any other
        update of a marked memory is refused until the user was asked (owner, dev9 review)."""
        self.model = model
        host = self._authorize_write()
        # DAY 2026-11-19 item G: a malformed id is an invalid request, not "the memory changed since it was read".
        validate_revision_id(expected_revision_id)
        prepared = prepare_text(title, content, profile=os.environ.get("USERPROFILE"))
        if prepared.rejection is not None:
            detail = self._detail(change_type=change_type, confidence=confidence, evidence=evidence, reason=reason,
                                  decision=prepared.rejection.summary, previous_revision_id=expected_revision_id)
            return self._rejected(host, "update", prepared.rejection, title, detail, memory_id=memory_id)
        title, content = prepared.title, prepared.content
        store = SQLiteMemoryStore(self.database)
        try:
            current = store.read(self.scope, memory_id)
            if not resolving and is_marked(self.control, store, memory_id):
                return self._refused(host, "update", "marked_wrong", memory_id=memory_id)
            if current.revision_id != expected_revision_id:
                return self._stale(host, "update", current)
            decision = decide_update(
                title=title, content=content, change_type=change_type, confidence=confidence, evidence=evidence,
                current_text=f"{current.title}\n{current.content or ''}",
            )
            detail = self._detail(change_type=change_type, confidence=confidence, evidence=evidence, reason=reason,
                                  decision=decision.summary, previous_revision_id=expected_revision_id,
                                  paths_redacted=prepared.paths_redacted)
            if decision.action == REJECT:
                return self._rejected(host, "update", decision, title, detail, memory_id=memory_id)
            if decision.action == DUPLICATE:
                self.control.record(host=host, connection_id=self.connection_id, action="update",
                                    outcome="duplicate", memory_id=memory_id, title=title, detail=detail)
                return {"status": "unchanged", "memory_id": memory_id, "revision_id": current.revision_id,
                        "reasons": list(decision.reasons)}
            if decision.action == STORE:
                # v0.5 V1 edit brake (M2): changes of memories another author wrote are counted per connection.
                other = self._other_author(current)
                braked = self._brake_refusal(host, "update", memory_id, other_author=other, retract=False)
                if braked is not None:
                    return braked
                if other:
                    detail["other_author"] = True
            refused = self._rate_refusal(host, "update", memory_id)
            if refused is not None:
                return refused
            try:
                with self.control.held_write():  # a locked control file fails here, before the memory changes
                    revision = store.revise(
                        self.scope, memory_id, expected_revision_id=expected_revision_id, title=title,
                        content=content, source=self._source(change_type, confidence, evidence, reason),
                    )
                    self.control.record(host=host, connection_id=self.connection_id, action="update",
                                        outcome="updated", memory_id=memory_id, revision_id=revision.revision_id,
                                        title=title, detail=detail)
            except RevisionConflictError:
                return self._stale(host, "update", store.read(self.scope, memory_id))
        finally:
            store.close()
        return self._redacted({"status": "updated", "memory_id": memory_id, "revision_id": revision.revision_id,
                               "revision_number": revision.revision_number}, prepared)

    def request_retract(self, *, memory_id: str, expected_revision_id: str, reason: str = "",
                        resolving: bool = False) -> dict[str, Any]:
        """Retract a memory at once (v0.5 V1, owner 2026-11-24; O2): a new revision, so the user can bring it back.

        Refused (nothing changes) when the memory is marked wrong and this is not the resolve path
        (``resolving``), or a brake is on: the retract brake (3 within 10 minutes) or, for a memory another author
        wrote, the edit brake (5 within 10 minutes). Only a person releases a brake. In collect mode an inbox item
        is still added to the discard proposals instead (collect mode goes in stage V4).
        """
        host = self._authorize_write()
        validate_revision_id(expected_revision_id)  # malformed: invalid request, not a conflict (item G)
        store = SQLiteMemoryStore(self.database)
        try:
            current = store.read(self.scope, memory_id)
            if current.revision_id != expected_revision_id:
                return self._stale(host, "retract", current)
            if not resolving and is_marked(self.control, store, memory_id):
                return self._refused(host, "retract", "marked_wrong", memory_id=memory_id)
            other = self._other_author(current)
            braked = self._brake_refusal(host, "retract", memory_id, other_author=other, retract=True)
            if braked is not None:
                return braked
            refused = self._rate_refusal(host, "retract", memory_id)
            if refused is not None:
                return refused
            detail = self._detail(reason=reason)
            if other:
                detail["other_author"] = True
            try:
                with self.control.held_write():  # a locked control file fails here, before the memory changes
                    revision = store.retract(self.scope, memory_id, expected_revision_id=expected_revision_id,
                                             source=self._source("retraction", "", "", reason))
                    self.control.record(host=host, connection_id=self.connection_id, action="retract",
                                        outcome="retracted", memory_id=memory_id, revision_id=revision.revision_id,
                                        title=current.title, detail=detail)
            except RevisionConflictError:
                return self._stale(host, "retract", store.read(self.scope, memory_id))
        finally:
            store.close()
        return {"status": "retracted", "memory_id": memory_id, "revision_id": revision.revision_id,
                "restorable": True}

    # Refusals and brakes (v0.5 V1) -------------------------------------------

    _REFUSALS = {
        "marked_wrong": (REFUSED, "Ask the user about this memory with bio_memory_pending, then use "
                         "bio_memory_resolve_flag (kept, fixed, or retract)."),
        "brake_retract": ("BIO CE stopped retractions by this connection: it retracted 3 memories within 10 "
                          "minutes.", "Do not retract more now. Tell the user; they can release the brake in the "
                          "BIO CE app (Connections)."),
        "brake_edit": ("BIO CE stopped this connection from changing memories other authors wrote: it changed 5 "
                       "within 10 minutes.", "Do not change or retract other authors' memories now (memories this "
                       "connection wrote can still be changed). Tell the user; they can release the brake in the "
                       "BIO CE app (Connections)."),
    }

    def _refused(self, host: str, action: str, code: str, *, memory_id: str | None = None,
                 key: str | None = None) -> dict[str, Any]:
        """A refusal that changes nothing, says what to do next, and is recorded with its code (counted per
        connection)."""
        message, next_step = self._REFUSALS[key or code]
        self.control.record(host=host, connection_id=self.connection_id, action=action, outcome="rejected",
                            memory_id=memory_id, detail={"code": code, **({"brake": key[6:]} if key else {})})
        return refusal(code, message, next_step, memory_id=memory_id)

    def _stale(self, host: str, action: str, current: MemoryRevision) -> dict[str, Any]:
        """v0.5 V4: the memory changed after it was read: refused with the revision it has now."""
        self.control.record(host=host, connection_id=self.connection_id, action=action, outcome="rejected",
                            memory_id=current.memory_id, title=current.title,
                            detail={"code": "stale_revision", "reason": "stale expected_revision_id"})
        return refusal("stale_revision", "the memory changed since it was read",
                       "Read it again, take the change into account, and send it again with the new revision_id.",
                       memory_id=current.memory_id, current_revision_id=current.revision_id)

    def _rate_refusal(self, host: str, action: str, memory_id: str | None = None) -> dict[str, Any] | None:
        """v0.5 V4: the hourly write limit is a refusal like the others (it used to raise a tool error)."""
        if self.control.writes_since(self.connection_id, timedelta(hours=1)) < self.max_writes_per_hour:
            return None
        self.control.record(host=host, connection_id=self.connection_id, action=action, outcome="rate-limited",
                            memory_id=memory_id, detail={"code": "rate_limited"})
        return refusal("rate_limited", f"this connection made {self.max_writes_per_hour} memory changes within the "
                       "last hour", "Wait a while before saving more; nothing was changed.", memory_id=memory_id)

    def _other_author(self, current: MemoryRevision) -> bool:
        """Whether another author wrote this revision: the user, another connection, an import, or unknown."""
        return author_of(current).get("connection_id") != self.connection_id

    def _brake_refusal(self, host: str, action: str, memory_id: str, *, other_author: bool,
                       retract: bool) -> dict[str, Any] | None:
        """Refuse when a brake applies: one already on, or this change would go past the limit (it trips it)."""
        kinds = ([BRAKE_RETRACT] if retract else []) + ([BRAKE_EDIT] if other_author else [])
        if not kinds:
            return None
        on = self.control.brakes(self.connection_id)
        window = timedelta(minutes=BRAKE_WINDOW_MINUTES)
        for kind in kinds:
            if kind in on or self.control.changes_since(self.connection_id, window, kind=kind) >= BRAKE_LIMITS[kind]:
                self.control.trip_brake(self.connection_id, kind)
                return self._refused(host, action, "brake", memory_id=memory_id, key=f"brake_{kind}")
        return None

    # Collect mode -----------------------------------------------------------

    @property
    def inbox(self) -> MemoryScope:
        return MemoryScope(self.scope.project, self.scope.namespace + INBOX_SUFFIX)

    def _collecting(self) -> bool:
        return self.control.connection_settings(self.connection_id)["save_mode"] == SAVE_COLLECT

    def _in_inbox(self, memory_id: str) -> bool:
        store = SQLiteMemoryStore(self.database, read_only=True)
        try:
            store.read(self.inbox, memory_id)
            return True
        except (MemoryNotFoundError, ValueError):
            return False
        finally:
            store.close()

    def _collect_create(self, host: str, prepared, *, category: str, confidence: str, evidence: str,
                        reason: str) -> dict[str, Any]:
        title, content = prepared.title, prepared.content
        store = SQLiteMemoryStore(self.database)
        try:
            existing = self._similar(store, f"{title}\n{content}") + self._similar(store, f"{title}\n{content}",
                                                                                   scope=self.inbox)
            decision = decide_collect(title=title, content=content, category=category, confidence=confidence,
                                      evidence=evidence, reason=reason, existing=existing)
            if decision.action == STORE and prepared.absolute_paths:
                if self._personal_writable():
                    return self._personal_path_inbox(store, host, prepared, category=category, confidence=confidence,
                                                     evidence=evidence, reason=reason)
                decision = Decision(REVIEW, (PERSONAL_PATH_REASON,))
            detail = self._detail(category=category, confidence=confidence, evidence=evidence, reason=reason,
                                  decision=decision.summary, paths_redacted=prepared.paths_redacted, stage="inbox")
            if decision.action == REJECT:
                return self._rejected(host, "create", decision, title, detail)
            if decision.action == DUPLICATE:
                self.control.record(host=host, connection_id=self.connection_id, action="create",
                                    outcome="duplicate", memory_id=decision.duplicate_of, title=title, detail=detail)
                stage = "inbox" if self._in_inbox(decision.duplicate_of) else "curated"
                current = store.read(self.inbox if stage == "inbox" else self.scope, decision.duplicate_of)
                return {"status": "duplicate", "memory_id": current.memory_id, "revision_id": current.revision_id,
                        "stage": stage, "reasons": list(decision.reasons)}
            self._check_rate(host)
            if decision.action == REVIEW:
                return self._redacted(self._queue(host, "create", title, content, decision.summary, detail,
                                                  scope=self.inbox), prepared)
            source = self._source(category, confidence, evidence, reason, stage="inbox",
                                  guess=evidence == "inferred")
            with self.control.held_write():  # a locked control file fails here, before the item is stored
                revision = store.add(self.inbox, title=title, content=content, source=source)
                self.control.inbox_seen(revision.memory_id)
                self.control.record(host=host, connection_id=self.connection_id, action="create",
                                    outcome="created", memory_id=revision.memory_id,
                                    revision_id=revision.revision_id, title=title, detail=detail)
        finally:
            store.close()
        return self._redacted({"status": "created", "stage": "inbox", "memory_id": revision.memory_id,
                               "revision_id": revision.revision_id, "revision_number": revision.revision_number,
                               "message": "Saved in the inbox. The user sorts the inbox in BIO CE."}, prepared)

    def _collect_update(self, host: str, prepared, *, memory_id: str, expected_revision_id: str, change_type: str,
                        confidence: str, evidence: str, reason: str) -> dict[str, Any]:
        title, content = prepared.title, prepared.content
        store = SQLiteMemoryStore(self.database)
        try:
            current = store.read(self.inbox, memory_id)
            if current.revision_id != expected_revision_id:
                return {"status": "conflict", "memory_id": memory_id, "current_revision_id": current.revision_id,
                        "stage": "inbox", "reasons": ["the memory changed since it was read; read it again and retry"]}
            if change_type not in CHANGE_TYPES:
                decision = Decision(REJECT, (f"change_type must be one of: {', '.join(CHANGE_TYPES)}",))
            else:
                decision = decide_collect(title=title, content=content, category="work_context",
                                          confidence=confidence, evidence=evidence, reason=reason)
            if decision.action == STORE and normalize(f"{title}\n{content}") == normalize(
                    f"{current.title}\n{current.content or ''}"):
                decision = Decision(DUPLICATE, ("the memory already says this",))
            if decision.action == STORE and prepared.absolute_paths:
                decision = Decision(REVIEW, (PERSONAL_PATH_REASON,))
            detail = self._detail(change_type=change_type, confidence=confidence, evidence=evidence, reason=reason,
                                  decision=decision.summary, previous_revision_id=expected_revision_id,
                                  paths_redacted=prepared.paths_redacted, stage="inbox")
            if decision.action == REJECT:
                return self._rejected(host, "update", decision, title, detail, memory_id=memory_id)
            if decision.action == DUPLICATE:
                return {"status": "unchanged", "memory_id": memory_id, "revision_id": current.revision_id,
                        "stage": "inbox", "reasons": list(decision.reasons)}
            self._check_rate(host)
            if decision.action == REVIEW:
                return self._redacted(self._queue(host, "update", title, content, decision.summary, detail,
                                                  memory_id=memory_id, expected_revision_id=expected_revision_id,
                                                  scope=self.inbox), prepared)
            try:
                with self.control.held_write():  # a locked control file fails here, before the item changes
                    revision = store.revise(self.inbox, memory_id, expected_revision_id=expected_revision_id,
                                            title=title, content=content,
                                            source=self._source(change_type, confidence, evidence, reason,
                                                                stage="inbox", guess=evidence == "inferred"))
                    self.control.touch_inbox([memory_id])
                    self.control.record(host=host, connection_id=self.connection_id, action="update",
                                        outcome="updated", memory_id=memory_id, revision_id=revision.revision_id,
                                        title=title, detail=detail)
            except RevisionConflictError:
                return {"status": "conflict", "memory_id": memory_id, "stage": "inbox",
                        "reasons": ["the memory changed while saving; read it again and retry"]}
        finally:
            store.close()
        return self._redacted({"status": "updated", "stage": "inbox", "memory_id": memory_id,
                               "revision_id": revision.revision_id, "revision_number": revision.revision_number},
                              prepared)

    def _collect_retract(self, host: str, *, memory_id: str, expected_revision_id: str, reason: str) -> dict[str, Any]:
        store = SQLiteMemoryStore(self.database, read_only=True)
        try:
            current = store.read(self.inbox, memory_id)
        finally:
            store.close()
        if current.revision_id != expected_revision_id:
            return {"status": "conflict", "memory_id": memory_id, "current_revision_id": current.revision_id,
                    "stage": "inbox", "reasons": ["the memory changed since it was read; read it again and retry"]}
        self._check_rate(host)
        wait = self.control.inbox_settings()["inbox_wait_days"]
        due = (datetime.now(timezone.utc) + timedelta(days=wait)).isoformat(timespec="microseconds").replace(
            "+00:00", "Z")
        item_id = self.control.propose_discard([memory_id], due_at=due)
        self.control.record(host=host, connection_id=self.connection_id, action="retract", outcome="queued",
                            memory_id=memory_id, title=current.title,
                            detail=self._detail(reason=reason, stage="inbox", discard_item=item_id))
        return {"status": "discard_proposed", "stage": "inbox", "memory_id": memory_id,
                "message": f"The user sees this in BIO CE's inbox clean-up. Unless they keep it, it is discarded in "
                           f"{wait} days."}

    # Personal paths -----------------------------------------------------------

    def _personal_writable(self) -> bool:
        """Whether this connection may write to Personal (Personal on, explicit permission, Auto memory)."""
        try:
            return self.control.space_access(self.connection_id, PERSONAL_SPACE)[1]
        except Exception:  # noqa: BLE001 - without a clear yes the item waits for review
            return False

    def _personal_path_inbox(self, store: SQLiteMemoryStore, host: str, prepared, *, category: str, confidence: str,
                             evidence: str, reason: str) -> dict[str, Any]:
        """A text that still names a local path is personal: it goes to the Personal inbox, never to General."""
        title, content = prepared.title, prepared.content
        inbox = PERSONAL_SPACE.inbox
        detail = self._detail(category=category, confidence=confidence, evidence=evidence, reason=reason,
                              decision="personal path: Personal inbox", paths_redacted=prepared.paths_redacted,
                              stage="inbox", space="personal")
        text = f"{title}\n{content}"
        existing = self._similar(store, text, scope=inbox)
        duplicate = next((memory_id for memory_id, found in existing if normalize(found) == normalize(text)), None)
        if duplicate is not None:
            current = store.read(inbox, duplicate)
            return {"status": "duplicate", "memory_id": current.memory_id, "revision_id": current.revision_id,
                    "stage": "inbox", "space": {"id": PERSONAL_SPACE.space_id, "name": PERSONAL_SPACE.display_name},
                    "personal": True, "reasons": ["the Personal inbox already has this"]}
        self._check_rate(host)
        source = self._source(category, confidence, evidence, reason, stage="inbox", guess=evidence == "inferred")
        with self.control.held_write():  # a locked control file fails here, before the item is stored
            revision = store.add(inbox, title=title, content=content, source=source)
            self.control.inbox_seen(revision.memory_id)
            self.control.record(host=host, connection_id=self.connection_id, action="create", outcome="created",
                                memory_id=revision.memory_id, revision_id=revision.revision_id, title=title,
                                detail=detail)
        return self._redacted({
            "status": "created", "stage": "inbox", "memory_id": revision.memory_id,
            "revision_id": revision.revision_id, "revision_number": revision.revision_number,
            "space": {"id": PERSONAL_SPACE.space_id, "name": PERSONAL_SPACE.display_name}, "personal": True,
            "message": "It contains a local path, which can identify the user or their PC, so BIO CE saved it in the "
                       "user's Personal inbox instead of General. The user sorts it in BIO CE."}, prepared)

    # Helpers ----------------------------------------------------------------

    def _authorize_write(self) -> str:
        grant = self.control.grant(self.connection_id)
        if not grant.active:
            raise AccessDenied("Access for this connection was revoked in BIO CE.")
        if not grant.can_write:
            self.control.record(host=grant.host, connection_id=self.connection_id, action="write",
                                outcome="denied", detail={"mode": grant.mode})
            raise AccessDenied(
                "Auto memory is off for this connection. The user can turn it on in BIO CE → Connections."
                if grant.mode != "paused" else "BIO CE access is paused for this connection."
            )
        return grant.host

    def _check_rate(self, host: str) -> None:
        if self.control.writes_since(self.connection_id, timedelta(hours=1)) >= self.max_writes_per_hour:
            self.control.record(host=host, connection_id=self.connection_id, action="write", outcome="rate-limited")
            raise AccessDenied("Too many automatic memory changes in the last hour; BIO CE paused writes for now.")

    def _similar(self, store: SQLiteMemoryStore, text: str,
                 scope: MemoryScope | None = None) -> tuple[tuple[str, str], ...]:
        scope = scope or self.scope
        hits = store.search(scope, text[:4000], limit=5)
        result = []
        for hit in hits:
            try:
                revision = store.read(scope, hit.memory_id)
            except MemoryNotFoundError:
                continue
            result.append((revision.memory_id, f"{revision.title}\n{revision.content or ''}"))
        return tuple(result)

    def _source(self, kind: str, confidence: str, evidence: str, reason: str, *, stage: str | None = None,
                guess: bool = False) -> SourceProvenance:
        grant = self.control.grant(self.connection_id)
        metadata = {"host": grant.host, "connection_id": self.connection_id, "kind": kind, "confidence": confidence,
                    "evidence": evidence, "reason": (reason or "")[:500]}
        if stage:
            metadata["stage"] = stage
        if guess:
            metadata["guess"] = True  # the assistant inferred it; the user did not state it
        metadata[AUTHOR] = self._author(grant.host)
        return SourceProvenance(AUTO_SOURCE_TYPE, f"{grant.host}:{self.connection_id}", metadata)

    def _author(self, host: str) -> dict[str, Any]:
        """This connection as the author: the host BIO CE set for it, with the client's clientInfo and the model's own
        report as notes (work A-4)."""
        return ai_author(host, self.connection_id, client=self.client, model=self.model)

    @staticmethod
    def _redacted(result: dict[str, Any], prepared) -> dict[str, Any]:
        """Tell the host when BIO CE replaced profile folders in the saved text."""
        if prepared.paths_redacted:
            result["paths_redacted"] = True
        return result

    def _detail(self, **values: Any) -> dict[str, Any]:
        detail = {key: (value[:500] if isinstance(value, str) else value) for key, value in values.items()
                  if value not in (None, "")}
        if self.client and self.client.get("name") is not None:
            try:
                host = self.control.grant(self.connection_id).host
            except Exception:  # noqa: BLE001 - a note only; the write path checks the grant itself
                return detail
            if not client_matches(host, self.client.get("name")):
                detail["client_mismatch"] = True  # recorded, never refused (work A-4)
        return detail

    def _rejected(self, host: str, action: str, decision, title: str, detail: dict[str, Any],
                  memory_id: str | None = None) -> dict[str, Any]:
        # Never keep text that contained a secret, not even its title.
        logged_title = None if decision.secret_kinds else title
        # v0.5 V1: every refusal carries a code, so the Connections card can count them by reason. V4: the code
        # says why (BIO_CE_V05_MODEL.md §1.1) and the AI is told what to do next.
        code = decision.code or INVALID_REQUEST
        self.control.record(host=host, connection_id=self.connection_id, action=action, outcome="rejected",
                            memory_id=memory_id, title=logged_title, detail={**detail, "code": code})
        return refusal(code, decision.summary, REFUSAL_NEXT_STEPS[code], memory_id=memory_id)

    def _queue(self, host: str, kind: str, title: str, content: str | None, why: str, detail: dict[str, Any],
               *, memory_id: str | None = None, expected_revision_id: str | None = None,
               scope: MemoryScope | None = None) -> dict[str, Any]:
        scope = scope or self.scope
        # A host that repeats the same proposal gets the item already waiting for the user, not a copy.
        wanted = normalize(f"{title}\n{content or ''}")
        for pending in self.control.pending_reviews_like(kind=kind, memory_id=memory_id,
                                                         expected_revision_id=expected_revision_id):
            if normalize(f"{pending.title}\n{pending.content or ''}") == wanted:
                self.control.record(host=host, connection_id=self.connection_id, action=kind, outcome="duplicate",
                                    memory_id=memory_id, title=title,
                                    detail={**detail, "review_id": pending.review_id, "pending": True})
                return {"status": "queued_for_review", "review_id": pending.review_id,
                        "reasons": [why, "the same request is already waiting for the user"],
                        "message": "The user will review this in BIO CE before anything changes."}
        with self.control.held_write():  # the item and its audit entry are written together or not at all
            review_id = self.control.enqueue_review(
                host=host, connection_id=self.connection_id, kind=kind, title=title, content=content,
                review_reason=why, memory_id=memory_id, expected_revision_id=expected_revision_id,
                metadata={**detail, "project": scope.project, "namespace": scope.namespace,
                          AUTHOR: self._author(host)},  # the approval keeps this connection as the author
            )
            self.control.record(host=host, connection_id=self.connection_id, action=kind, outcome="queued",
                                memory_id=memory_id, title=title, detail={**detail, "review_id": review_id})
        return {"status": "queued_for_review", "review_id": review_id, "reasons": [why],
                "message": "The user will review this in BIO CE before anything changes."}


def review_scope(item: ReviewItem, default: MemoryScope) -> MemoryScope:
    """The scope a queued item was made for (v0.4.2 records it); older items belong to General."""
    project, namespace = item.metadata.get("project"), item.metadata.get("namespace")
    if isinstance(project, str) and isinstance(namespace, str) and project and namespace:
        return MemoryScope(project, namespace)
    return default


class ReviewService:
    """User decisions on queued AI proposals (desktop side)."""

    def __init__(self, store: SQLiteMemoryStore, control: ControlStore, scope: MemoryScope) -> None:
        self.store = store
        self.control = control
        self.scope = scope

    def approve(self, review_id: int, *, title: str | None = None, content: str | None = None,
                as_new: bool = False) -> MemoryRevision:
        """Apply a queued proposal, optionally with the user's edits.

        Only a pending item is applied. The memory write and the queue update live in two
        SQLite files, so the status is checked before anything is written: an item that was
        already approved, rejected, or failed must never change memories again.

        ``as_new`` (a proposed change only): add it as a new memory instead; the memory it would have changed
        stays as it is.
        """
        item = self._pending(review_id)
        if as_new and item.kind != "update":
            raise ValueError("Only a proposed change can be added as a new memory.")
        scope = review_scope(item, self.scope)
        final_title = title if title is not None else item.title
        final_content = content if content is not None else (item.content or "")
        if item.kind != "retract" and detect_secrets(final_title, final_content):
            self.control.resolve_review(review_id, REVIEW_FAILED, "contains a secret; not stored")
            raise ValueError("This text contains a password, token, or key, so BIO CE won't store it.")
        edited = final_title != item.title or final_content != (item.content or "")
        source = SourceProvenance(
            APPROVED_SOURCE_TYPE, f"{item.host}:review-{item.review_id}",
            {"host": item.host, "review_id": item.review_id, "kind": "update-as-new" if as_new else item.kind,
             "edited": edited},
        )
        # Work A: the proposal's author stays its author (an item queued before authors were recorded passes on
        # unknown); text the user rewrote before approving is theirs. The user is recorded as who approved it.
        proposed_by = author_of(dict(item.metadata))
        author = user_author() if edited and item.kind != "retract" else proposed_by
        # Owner A1 (2026-11-22): the proposal's own author stays on record in the origin, also when the user rewrote it.
        source = with_author(source, author, handled_by=handled(VIA_REVIEW),
                             origin={"review_id": item.review_id, "host": item.host, AUTHOR: proposed_by})
        # DAY 2026-11-19: for a create or an update the control write lock comes first (a locked control file fails
        # before the memory is written) and the item's mark joins that transaction. A retraction erases the items
        # kept for it, which checkpoints the control file: that can't run inside an open transaction, so it keeps
        # its own writes. Either way, a crash after the memory write and before the mark leaves the item pending,
        # and approving it again finishes it (_applied) instead of writing the change a second time.
        failed: Exception | None = None
        with (self.control.held_write() if item.kind != "retract" or as_new else nullcontext()):
            revision = self._applied(item, scope, source.source_ref, as_new)
            if revision is None:
                try:
                    if item.kind == "create" or as_new:
                        revision = self.store.add(scope, title=final_title, content=final_content, source=source)
                    elif item.kind == "update":
                        revision = self.store.revise(scope, item.memory_id,
                                                     expected_revision_id=item.expected_revision_id,
                                                     title=final_title, content=final_content, source=source)
                    else:
                        kept = kept_originals(self.store, scope, [item.memory_id])  # before: a retracted one can't
                        revision = self.store.retract(scope, item.memory_id,
                                                      expected_revision_id=item.expected_revision_id, source=source)
                        erase_kept_for(self.store, self.control, scope, kept,  # the items kept for it go with it
                                       leaving=[item.memory_id])
                except (RevisionConflictError, MemoryNotFoundError) as exc:
                    failed = exc
            if failed is not None:
                self.control.resolve_review(review_id, REVIEW_FAILED, "the memory changed after the request")
                self.control.record(host=item.host, connection_id=item.connection_id, action=f"review-{item.kind}",
                                    outcome="failed", memory_id=item.memory_id, title=item.title)
            else:
                if item.kind == "retract" and not as_new:  # a marked memory retracted with the user's approval
                    self.control.close_flag(item.memory_id, "retracted", closed_by="user_app")
                self.control.resolve_review(review_id, REVIEW_APPROVED, "approved by the user as a new memory"
                                            if as_new else "approved by the user")
                self.control.record(host=item.host, connection_id=item.connection_id, action=f"review-{item.kind}",
                                    outcome="approved-as-new" if as_new else "approved",
                                    memory_id=revision.memory_id, revision_id=revision.revision_id,
                                    title=final_title)
        if failed is not None:
            raise RevisionConflictError("The memory changed after this request was made. Nothing was changed.") \
                from failed
        return revision

    def _applied(self, item: ReviewItem, scope: MemoryScope, source_ref: str,
                 as_new: bool) -> MemoryRevision | None:
        """The revision this item's approval already wrote (a crash before the item was marked), or None."""
        made = self.store.made_by(scope, source_ref)
        if not made:
            return None
        memory_id, revision_id = made[-1]
        if item.kind == "create" or as_new:
            try:
                return self.store.read(scope, memory_id)
            except MemoryNotFoundError:  # retracted since: it was applied; never add it again
                return self.store.retracted_history(scope, memory_id)[-1]
        if memory_id != item.memory_id:
            return None
        if item.kind == "update":
            try:
                current = self.store.read(scope, memory_id)
            except MemoryNotFoundError:
                return None
            return current if current.revision_id == revision_id else None
        try:
            history = self.store.retracted_history(scope, memory_id)
        except MemoryNotFoundError:
            return None
        if history[-1].revision_id != revision_id:
            return None
        # The retraction is there; the kept originals may not have been erased yet (the crash came between).
        before = history[-2] if len(history) > 1 else None
        if before is not None:
            kept = _kept_chain(self.store, scope, [], found=_kept_in(dict(before.source.metadata)))
            erase_kept_for(self.store, self.control, scope, kept, leaving=[memory_id])
        return history[-1]

    def reject(self, review_id: int) -> ReviewItem:
        item = self._pending(review_id)
        self.control.resolve_review(review_id, REVIEW_REJECTED, "rejected by the user")
        self.control.record(host=item.host, connection_id=item.connection_id, action=f"review-{item.kind}",
                            outcome="rejected-by-user", memory_id=item.memory_id, title=item.title)
        return item

    def _pending(self, review_id: int) -> ReviewItem:
        item = self.control.review(review_id)
        if item.status != REVIEW_PENDING:
            raise ControlStoreError("That review item was already handled. Nothing was changed.")
        return item


__all__ = ["APPROVED_SOURCE_TYPE", "AUTO_SOURCE_TYPE", "AutoMemoryWriter", "MAX_WRITES_PER_HOUR", "ReviewService",
           "review_scope"]
