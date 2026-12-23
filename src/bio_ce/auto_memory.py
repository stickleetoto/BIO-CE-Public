# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Apply memory changes proposed by a connected AI host.

Every proposal passes :mod:`bio_ce.memory_policy` first. Accepted changes are
written through the normal :class:`SQLiteMemoryStore` API (atomic, revision
checked) with the host, connection, category, confidence, and evidence kept in
the revision's source metadata. Everything else is refused, and every outcome
is written to the audit log. (v0.5 V5: the review queue is gone; the migration
approves what an earlier version queued, ``bio_ce.migration.ReviewService``.)
"""

from __future__ import annotations

import os
from contextlib import ExitStack
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable, Literal, Mapping

from bio_ce import exact_candidates
from bio_ce.authorship import (
    AUTHOR,
    OTHER_HOST,
    ai_author,
    author_of,
    client_matches,
)
from bio_ce.flags import REFUSED
from bio_ce.control_store import (
    BRAKE_EDIT,
    BRAKE_LIMITS,
    BRAKE_RETRACT,
    BRAKE_WINDOW_MINUTES,
    DEFAULT_NAMESPACE,
    DEFAULT_PROJECT,
    AccessDenied,
    ControlStore,
)
from bio_ce.core.models import (
    MemoryNotFoundError,
    MemoryRevision,
    MemoryScope,
    RevisionConflictError,
    SnapshotChangedError,
    SourceProvenance,
    utc_now,
    validate_revision_id,
)
from bio_ce.memory_policy import (
    CATEGORIES,
    DUPLICATE,
    INVALID_REQUEST,
    REFUSAL_NEXT_STEPS,
    REJECT,
    STORE,
    decide_create,
    decide_update,
    normalize_same,
    prepare_text,
    same_text,
)
from bio_ce.spaces import PERSONAL_SPACE, Space
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


# v0.5 V4 (BIO_CE_V05_MODEL.md §10): the fixed list of refusal codes an AI tool can get (tested). Owner 2026-11-30:
# "daily_limit" went with the daily cap on new spaces; "brake" is the edit and retract brakes only (no move brake).
REFUSAL_CODES = frozenset({
    "needs_user_confirmation", "refused_content", "not_lasting", "invalid_request", "stale_revision",
    "rate_limited", "space_required", "marked_wrong", "brake", "space_exists", "name_unavailable", "personal_out",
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
SIMILAR_READ_TRIES = 3  # the read before a save, again when another writer changed a memory meanwhile


def _category_of(revision: Any) -> str:
    """The memory's category as its current revision records it ("" when that revision has none, or when an update
    before v1.1 overwrote it with a change type that is not also a category)."""
    kind = (getattr(getattr(revision, "source", None), "metadata", None) or {}).get("kind")
    return kind if isinstance(kind, str) and kind in CATEGORIES else ""


def trusted_category(revision: Any) -> str:
    """N17 (b) (owner 2026-12-05): the category to show an AI tool, only when the revision can be trusted to hold one:
    revision 1, or a revision written since v1.1 E-11 (it keeps the change type in ``change_type``). Before E-11 an
    update wrote its change type over ``kind``, and "correction" is also a category name. "" otherwise."""
    metadata = getattr(getattr(revision, "source", None), "metadata", None) or {}
    if getattr(revision, "revision_number", None) != 1 and "change_type" not in metadata:
        return ""
    return _category_of(revision)


CandidateRoute = Literal["legacy", "per_scope", "single_match", "adaptive", "exact", "narrow_exact"]


def _valid_at(revision: MemoryRevision, at: str) -> bool:
    return ((revision.valid_from is None or revision.valid_from <= at)
            and (revision.valid_until is None or at < revision.valid_until))


def _candidate_text(revision: MemoryRevision) -> str:
    # The policy uses the first newline to separate the title and body.
    return revision.title.replace("\n", " ") + "\n" + (revision.content or "")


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
        candidate_route: CandidateRoute = "legacy",
        revalidate: Callable[[], None] | None = None,
    ) -> None:
        if candidate_route not in ("legacy", "per_scope", "single_match", "adaptive", "exact", "narrow_exact"):
            raise ValueError("unknown candidate route")
        self._route = candidate_route
        self._revalidate = revalidate
        self.require_unmigrated = False
        self.require_migrated = False
        self.on_commit_attempt: Callable[[MemoryRevision | None], None] | None = None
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

    def check_layout(self, store: SQLiteMemoryStore) -> None:
        """Check the opted-in pair under the write locks, including after a long preflight."""
        if self.require_migrated:
            from bio_ce.storage.project_schema import ensure_schema

            self.control.require_flag_cutover()
            ensure_schema(store)
        if self.require_unmigrated:
            from bio_ce.storage.project_schema import _installed

            if _installed(store._connection):
                raise AccessDenied("Project settings changed. Reconnect this host before writing.")

    def committing(self, revision: MemoryRevision | None = None) -> None:
        # Two independent databases. Once memory COMMIT starts, even an error in
        # the subsequent control COMMIT cannot guarantee an unchanged memory.
        if self.on_commit_attempt is not None:
            self.on_commit_attempt(revision)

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
            # D-164 (owner 2026-12-05, narrowed 2026-12-06): the search for the same and similar texts runs first,
            # outside the write lock, as before D-164 (a full-text search in every readable space took about 0.9 s at
            # 24,000 memories, and the 4-hour endurance run showed the app's writes waiting past busy_timeout while
            # it held the lock). Inside the lock only the same-text check runs, on the memories that changed after
            # the search began, then the insert, in one write transaction: a second writer (another AI app's server)
            # waits and then finds this one's memory. The control write lock is taken first (a locked control file
            # fails before anything is stored, and every writer takes the two locks in the same order).
            mark = store.change_mark()
            trial = self._route != "legacy"
            window = None
            collector = exact_candidates.collect
            if self._route == "narrow_exact":
                from bio_ce import narrow_exact
                from bio_ce.candidate_window import CandidateWindow

                window = CandidateWindow.capture(self, store)
                collector = narrow_exact.collect
            for attempt in range(SIMILAR_READ_TRIES):
                generation = exact_candidates._generation(store) if trial else None
                spaces = self._candidate_spaces()
                observed = utc_now() if self._route in ("exact", "narrow_exact") else None
                if window is not None and observed is not None:
                    existing, where = window.ranked(self, store, spaces, f"{title}\n{content}", observed)
                else:
                    existing, where = self._similar_everywhere(store, f"{title}\n{content}", spaces)
                decision = decide_create(
                    title=title, content=content, category=category, confidence=confidence,
                    evidence=evidence, existing=existing,
                )
                detail = self._detail(category=category, confidence=confidence, evidence=evidence, reason=reason,
                                      decision=decision.summary, paths_redacted=prepared.paths_redacted)
                if decision.action == REJECT:
                    return self._rejected(host, "create", decision, title, detail)
                snapshot = None
                if observed is not None:
                    if window is not None:
                        window.require(self, store, spaces)
                    else:
                        self._require_unchanged_spaces(spaces)
                    try:
                        scopes = tuple(space.curated for space in spaces)
                        snapshot = collector(store, scopes, title, content, observed)
                    except SnapshotChangedError:
                        if attempt + 1 == SIMILAR_READ_TRIES:
                            raise
                        continue

                with ExitStack() as locks:
                    locks.enter_context(self.control.held_write())
                    locks.enter_context(store.together())
                    if snapshot is not None and generation is not None:
                        # Check after BEGIN IMMEDIATE so even a checkpoint while waiting
                        # for the writer lock can be distinguished from a real change.
                        current = exact_candidates._generation(store)
                        if current != generation and current[1:] == generation[1:]:
                            # No writes yet. Release both locks before any rescan. Allow
                            # one validation pass, then fence it with the usual locked
                            # checks below. Local writes and replaced handles never qualify.
                            locks.close()
                            try:
                                if window is not None:
                                    window.require(self, store, spaces)
                                else:
                                    self._require_unchanged_spaces(spaces)
                                if exact_candidates.unchanged_projection(
                                    store, scopes, snapshot, narrow_pair=(title, content) if window else None,
                                ):
                                    query = f"{title}\n{content}"
                                    if window is not None:
                                        ranked = window.ranked(self, store, spaces, query, snapshot.observed)
                                    else:
                                        ranked = self._similar_everywhere(store, query, spaces)
                                    if ranked == (existing, where):
                                        generation = current
                            except SnapshotChangedError:
                                if attempt + 1 == SIMILAR_READ_TRIES:
                                    raise
                                continue
                            locks.enter_context(self.control.held_write())
                            locks.enter_context(store.together())
                    self.check_layout(store)
                    stale = False
                    if window is not None:
                        window.require(self, store, spaces)
                    else:
                        self._require_unchanged_spaces(spaces)
                    if trial:
                        stale = generation != exact_candidates._generation(store)
                        if snapshot is not None:
                            # BEGIN IMMEDIATE excludes a later peer write. Invalidate negative
                            # results as well as positive ones; never rebuild under either lock.
                            stale = stale or not snapshot.covers(utc_now())
                            if not stale and snapshot.hit is not None:
                                scope, memory_id, revision_id = snapshot.hit
                                current = store.read(scope, memory_id)
                                if current.revision_id == revision_id and same_text(
                                    title, content, current.title, current.content,
                                ):
                                    target = next(space for space in spaces if space.curated == scope)
                                    reason = "an equivalent memory already exists"
                                    return self._already_exists(
                                        host, store, memory_id, target, title, {**detail, "decision": reason}, (reason,),
                                    )
                                stale = True
                            if decision.action == DUPLICATE:
                                # A truncated/flattened FTS representation cannot overrule the pair check.
                                stale = True
                        elif not stale and decision.action == DUPLICATE:
                            return self._already_exists(host, store, decision.duplicate_of,
                                                        where[decision.duplicate_of], title, detail, decision.reasons)
                    elif decision.action == DUPLICATE:
                        # The unlocked search may now describe a different revision.
                        # Check the actual pair under both locks, never another FTS search.
                        key = decision.duplicate_of
                        target = where[key]
                        try:
                            current = store.read(target.curated, key)
                        except MemoryNotFoundError:
                            stale = True
                        else:
                            stale = not (_valid_at(current, utc_now())
                                         and same_text(title, content, current.title, current.content))
                        if not stale and target.curated == self.scope:
                            return self._already_exists(host, store, key, target, title, detail, decision.reasons)
                    # A complete exact snapshot is valid only for its generation. Retry on a change
                    # instead of preferring a recently changed row over a destination match.
                    same = self._same_text_since(store, mark, spaces, title, content) if snapshot is None else None
                    if (not trial and decision.action == DUPLICATE and not stale
                            and (same is None or same[1].curated != self.scope)):
                        return self._already_exists(host, store, key, target, title, detail, decision.reasons)
                    if same is not None:
                        return self._already_exists(host, store, same[0], same[1], title, detail,
                                                    ("an equivalent memory already exists",))
                    # A peer may have just stored this text. The locked check above uses only
                    # current, allowed rows and remains valid even when the earlier ranking is stale.
                    if stale:
                        if attempt + 1 == SIMILAR_READ_TRIES:
                            raise SnapshotChangedError("memory changed during read; retry the request")
                        continue
                    refused = self._rate_refusal(host, "create")
                    if refused is not None:
                        return refused
                    revision = store.add(self.scope, title=title, content=content,
                                         source=self._source(category, confidence, evidence, reason))
                    self.control.record(host=host, connection_id=self.connection_id, action="create",
                                        outcome="created", memory_id=revision.memory_id,
                                        revision_id=revision.revision_id, title=title, detail=detail)
                    # A mark can arrive after ranking. Never recommend that source for a cleanup.
                    if decision.similar:
                        marked = {flag["memory_id"] for flag in self.control.open_flags()}
                        eligible = (key for key in decision.similar if key not in marked)
                        similar = self._similar_notice(store, eligible, where,
                                                       expected=None if trial else dict(existing))
                    else:
                        similar = []
                    self.committing(revision)
                break
        finally:
            store.close()
        result = {"status": "created", "memory_id": revision.memory_id, "revision_id": revision.revision_id,
                  "revision_number": revision.revision_number}
        if similar:  # v0.5 (M1): stored, and the similar ones are named with their space
            result["similar"] = similar
            result["next_step"] = ("Clean up (bio_memory_update or bio_memory_retract) only if you are sure it is the "
                                   "same fact; otherwise leave both as they are.")
        return self._redacted(result, prepared)

    def _already_exists(self, host: str, store: SQLiteMemoryStore, memory_id: str, space: Space, title: str,
                        detail: Mapping[str, Any], reasons) -> dict[str, Any]:
        self.control.record(host=host, connection_id=self.connection_id, action="create", outcome="duplicate",
                            memory_id=memory_id, title=title, detail={**detail, "existing_space": space.space_id})
        current = store.read(space.curated, memory_id)
        if self._open_mark(memory_id):
            return {"status": "already_exists",
                    "next_step": "An earlier record matched. Review its history in BIO CE."}
        result = {"status": "already_exists", "memory_id": current.memory_id, "revision_id": current.revision_id,
                  "existing_space": space.display_name, "reasons": list(reasons)}
        if space.curated != self.scope:  # M16: the same text in another space the connection can read
            result["next_step"] = (f"It is in the space {space.display_name!r}. If this memory belongs in the space "
                                   "you asked for, move it with bio_memory_move; otherwise leave it.")
        return result

    @staticmethod
    def _same_text_since(store: SQLiteMemoryStore, mark: tuple[int, str], spaces: list[Space], title: str,
                         content: str) -> tuple[str, Space] | None:
        """D-164, inside the write lock: a memory with the same text (the same-text rule, ``same_text``) in a readable
        space, among those that changed after ``mark``; the space written to first. Reads only those memories."""
        order = {}
        for index, space in enumerate(spaces):
            order.setdefault((space.curated.project, space.curated.namespace), (index, space))
        key = normalize_same(title)
        changed = store.current_changed_since(mark, [space.curated for space in spaces],
                                              title_matches=lambda other: normalize_same(other) == key)
        at = utc_now()
        matches = [revision for revision in changed if _valid_at(revision, at)
                   and same_text(title, content, revision.title, revision.content)]
        if not matches:
            return None
        first = min(matches, key=lambda revision: order[(revision.scope.project, revision.scope.namespace)][0])
        return first.memory_id, order[(first.scope.project, first.scope.namespace)][1]

    def _similar_notice(self, store: SQLiteMemoryStore, memory_ids, where: Mapping[str, Space], *,
                        expected: Mapping[str, str] | None = None
                        ) -> list[dict[str, Any]]:
        found = []
        for memory_id in memory_ids:
            space = where[memory_id]
            try:
                revision = store.read(space.curated, memory_id)
            except MemoryNotFoundError:
                continue
            if expected is not None and (not _valid_at(revision, utc_now())
                                         or expected.get(memory_id) != _candidate_text(revision)):
                continue
            found.append({"memory_id": memory_id, "space": space.display_name, "title": revision.title,
                          "content": revision.content})
        return found

    def _candidate_spaces(self) -> list[Space]:
        """Use only the connection's current readable scopes, destination first."""
        if self._revalidate is not None:
            self._revalidate()
        grant = self.control.grant(self.connection_id)
        denied = "Access changed during this request."
        if not grant.active or not grant.can_read or not grant.can_write:
            raise AccessDenied(denied)
        if (grant.project, grant.namespace) != (DEFAULT_PROJECT, DEFAULT_NAMESPACE):
            if (grant.project, grant.namespace) != (self.scope.project, self.scope.namespace):
                raise AccessDenied(denied)
            return [Space("bound", "bound", grant.project, grant.project, namespace=grant.namespace)]
        destination = None
        others = []
        for space in (*self.control.spaces(), PERSONAL_SPACE):
            if space.is_personal and self.scope != space.curated:
                continue
            read, write = self.control.space_access(self.connection_id, space)
            if space.curated == self.scope:
                if not read or not write:
                    raise AccessDenied(denied)
                destination = space
            elif read:
                others.append(space)
        if destination is None:
            raise AccessDenied(denied)
        return [destination, *others]

    def _require_unchanged_spaces(self, expected: list[Space]) -> None:
        if self._candidate_spaces() != expected:
            raise AccessDenied("Access changed during this request.")

    def _similar_everywhere(self, store: SQLiteMemoryStore, text: str, spaces: list[Space]
                            ) -> tuple[tuple[tuple[str, str], ...], dict[str, Space]]:
        # The read before a save; nothing is written yet. Another writer (the app, another tool) can change a memory
        # while it reads ("memory changed during read; retry"): read again, up to three times (2026-12-03,
        # test_night_concurrent_writers: the AI got a bare "Error executing tool" instead).
        for attempt in range(SIMILAR_READ_TRIES):
            try:
                found: list[tuple[str, str]] = []
                where: dict[str, Space] = {}
                if self._route != "legacy":
                    if not spaces:
                        raise AccessDenied("Access changed during this request.")
                    combined = self._route == "single_match" or (
                        self._route in ("adaptive", "exact") and len(spaces) > 1
                    )
                    self._require_unchanged_spaces(spaces)
                    by_scope = {space.curated: space for space in spaces}
                    if combined:
                        hits = store.search_by_scope(tuple(by_scope), text[:4000], limit=5)
                    else:
                        hits = tuple((s, h) for s in by_scope for h in store.search(s, text[:4000], limit=5))
                    self._require_unchanged_spaces(spaces)
                    for scope, hit in hits:
                        if hit.memory_id in where:
                            continue
                        try:
                            revision = store.read(scope, hit.memory_id)
                        except MemoryNotFoundError:
                            raise SnapshotChangedError("memory changed during read; retry the request") from None
                        if revision.revision_id != hit.revision_id:
                            raise SnapshotChangedError("memory changed during read; retry the request")
                        where[hit.memory_id] = by_scope[scope]
                        # The policy splits at the first newline. In the exact route preserve
                        # the pair boundary, with the policy's usual whitespace equivalence.
                        name = revision.title.replace("\n", " ") if self._route == "exact" else revision.title
                        found.append((hit.memory_id, f"{name}\n{revision.content or ''}"))
                    return tuple(found), where
                for space in spaces:
                    for memory_id, other in self._similar(store, text, scope=space.curated):
                        if memory_id not in where:
                            where[memory_id] = space
                            found.append((memory_id, other))
                return tuple(found), where
            except SnapshotChangedError:
                if attempt + 1 == SIMILAR_READ_TRIES:
                    raise
        raise AssertionError("unreachable")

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
    ) -> dict[str, Any]:
        """Only a person can release a mark in the app, even for a proposed correction."""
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
            if self._open_mark(memory_id) or current.revision_id != expected_revision_id:
                return self._confirm_refusal(store, host, "update", memory_id, expected_revision_id)
            decision = decide_update(
                title=title, content=content, change_type=change_type, confidence=confidence, evidence=evidence,
                current_text=_candidate_text(current),
            )
            detail = self._detail(change_type=change_type, confidence=confidence, evidence=evidence, reason=reason,
                                  decision=decision.summary, previous_revision_id=expected_revision_id,
                                  paths_redacted=prepared.paths_redacted)
            if decision.action not in (STORE, DUPLICATE):
                return self._rejected(host, "update", decision, title, detail, memory_id=memory_id)
            if decision.action == DUPLICATE:
                # An unchanged reply still attests to a specific live revision.
                # A non-write consumes neither a quota slot nor a change brake.
                with self.control.held_write(), store.together():
                    self.check_layout(store)
                    self._candidate_spaces()
                    live = store.read(self.scope, memory_id)
                    if self._open_mark(memory_id):
                        return self._refused(host, "update", "marked_wrong", memory_id=memory_id)
                    if live.revision_id != expected_revision_id:
                        return self._stale(host, "update", live)
                    self.control.record(host=host, connection_id=self.connection_id, action="update",
                                        outcome="duplicate", memory_id=memory_id, title=title, detail=detail)
                    return {"status": "unchanged", "memory_id": memory_id, "revision_id": live.revision_id,
                            "reasons": list(decision.reasons)}
            other = self._other_author(current)
            if other:
                detail["other_author"] = True
            try:
                with self.control.held_write(), store.together():
                    self.check_layout(store)
                    store.read(self.scope, memory_id)
                    refused = self._change_refusal(host, "update", memory_id, other)
                    if refused is not None:
                        return refused
                    revision = store.revise(
                        self.scope, memory_id, expected_revision_id=expected_revision_id, title=title,
                        # v1.1 E-11 (owner 2026-12-05): "kind" keeps the memory's category (it used to be overwritten
                        # by the change type); the change type gets its own key.
                        content=content, source=self._source(_category_of(current), confidence, evidence, reason,
                                                             change_type=change_type),
                    )
                    self.control.record(host=host, connection_id=self.connection_id, action="update",
                                        outcome="updated", memory_id=memory_id, revision_id=revision.revision_id,
                                        title=title, detail=detail)
                    self.committing(revision)
            except RevisionConflictError:
                return self._confirm_refusal(store, host, "update", memory_id, expected_revision_id)
        finally:
            store.close()
        return self._redacted({"status": "updated", "memory_id": memory_id, "revision_id": revision.revision_id,
                               "revision_number": revision.revision_number}, prepared)

    def request_retract(self, *, memory_id: str, expected_revision_id: str, reason: str = "") -> dict[str, Any]:
        """Retract a memory at once (v0.5 V1, owner 2026-11-24; O2): a new revision, so the user can bring it back.

        A user mark or applicable brake blocks the change. Only a person can release either in the app.
        """
        host = self._authorize_write()
        validate_revision_id(expected_revision_id)  # malformed: invalid request, not a conflict (item G)
        store = SQLiteMemoryStore(self.database)
        try:
            current = store.read(self.scope, memory_id)
            if current.revision_id != expected_revision_id or self._open_mark(memory_id):
                return self._confirm_refusal(store, host, "retract", memory_id, expected_revision_id)
            other = self._other_author(current)
            detail = self._detail(reason=reason)
            if other:
                detail["other_author"] = True
            try:
                with self.control.held_write(), store.together():
                    self.check_layout(store)
                    store.read(self.scope, memory_id)
                    refused = self._change_refusal(host, "retract", memory_id, other)
                    if refused is not None:
                        return refused
                    revision = store.retract(self.scope, memory_id, expected_revision_id=expected_revision_id,
                                             source=self._source("retraction", "", "", reason))
                    self.control.record(host=host, connection_id=self.connection_id, action="retract",
                                        outcome="retracted", memory_id=memory_id, revision_id=revision.revision_id,
                                        title=current.title, detail=detail)
                    self.committing()
            except RevisionConflictError:
                return self._confirm_refusal(store, host, "retract", memory_id, expected_revision_id)
        finally:
            store.close()
        return {"status": "retracted", "memory_id": memory_id, "revision_id": revision.revision_id,
                "restorable": True}

    def _confirm_refusal(self, store: SQLiteMemoryStore, host: str, action: str, memory_id: str,
                         expected: str) -> dict[str, Any]:
        # Even a refusal can reveal a revision or a user decision. Check both files again.
        with self.control.held_write(), store.together():
            self.check_layout(store)
            self._candidate_spaces()
            live = store.read(self.scope, memory_id)
            if self._open_mark(memory_id):
                return self._refused(host, action, "marked_wrong", memory_id=memory_id)
            if live.revision_id != expected:
                return self._stale(host, action, live)
            raise SnapshotChangedError()

    def _open_mark(self, memory_id: str) -> bool:
        # Called for a live memory. A failed control query must never grant permission.
        return any(row["memory_id"] == memory_id for row in self.control.open_flags())

    def _change_refusal(self, host: str, action: str, memory_id: str, other: bool) -> dict[str, Any] | None:
        """Under held_write, serialize the last permission, mark, brake and quota checks with the audit.

        Return refusals normally so a newly tripped brake survives. The memory write independently
        compares the expected revision, which also pins its author.
        """
        self._candidate_spaces()  # checks live token, grant, target space and both read/write rights
        if self._open_mark(memory_id):
            return self._refused(host, action, "marked_wrong", memory_id=memory_id)
        braked = self._brake_refusal(host, action, memory_id, other_author=other, retract=action == "retract")
        if braked is not None:
            return braked
        return self._rate_refusal(host, action, memory_id)

    # Refusals and brakes (v0.5 V1) -------------------------------------------

    _REFUSALS = {
        "marked_wrong": (REFUSED, "Use bio_memory_pending to discuss it with the user. Only the user can "
                         "clear the mark in BIO CE under Memories."),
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
        # Owner 2026-11-30: try again later; this is not something to ask the user about (they can lift it in the
        # app, where the connection's card shows it).
        return refusal("rate_limited", f"this connection made {self.max_writes_per_hour} memory changes within the "
                       "last hour", "Nothing was changed. Try again later: the limit frees itself within the hour, "
                       "and the user can also lift it in BIO CE.", memory_id=memory_id)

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
            result.append((revision.memory_id, _candidate_text(revision)))
        return tuple(result)

    def _source(self, kind: str, confidence: str, evidence: str, reason: str, *, stage: str | None = None,
                guess: bool = False, change_type: str | None = None) -> SourceProvenance:
        grant = self.control.grant(self.connection_id)
        metadata = {"host": grant.host, "connection_id": self.connection_id, "confidence": confidence,
                    "evidence": evidence, "reason": (reason or "")[:500]}
        if kind:
            metadata["kind"] = kind
        if change_type:
            metadata["change_type"] = change_type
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
            if host != OTHER_HOST and not client_matches(host, self.client.get("name")):  # v1.2: no words for "other"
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


__all__ = ["AUTO_SOURCE_TYPE", "AutoMemoryWriter", "MAX_WRITES_PER_HOUR"]
