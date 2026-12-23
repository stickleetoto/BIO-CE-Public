# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The one-time v0.5 migration of what waited outside the memories (owner 2026-11-24; BIO_CE_V05_MODEL.md §5).

v0.5 keeps only memories. What is left from earlier versions — inbox items, requests waiting for review, cleanup and
discard proposals, conversation-capture candidates — is never dropped silently. The person chooses once:

- ``to_memories``: inbox items become memories in the same space (same id, same revisions and authors); a waiting
  create becomes a memory, a waiting update is applied only when the memory is still at the revision it was made
  for and the person has not marked it wrong. Retraction requests, discard proposals and merge/update proposals
  are NOT carried out. Capture candidates
  never become memories (owner, M7): they go to the file only.
- ``clear_all``: inbox items become memories in the same space, retracted at once, so the usual "bring back" works
  (M7b); everything else is closed.
- later: nothing changes (the caller simply does not call anything).

Either way, first an automatic backup ``auto-before-migration-…`` that pruning never removes, then a JSON file with
every item (in a folder outside the data folder, never overwriting), and only then the change. The inbox items kept
for an earlier "To memories" undo (``<ns>.inbox.kept``) are never moved, changed or retracted (§5.3): they stay
until the memory that refers to them is forgotten completely. ``undo`` retracts what a ``to_memories`` made (a change
made by an update goes back to the revision before it); everything can be brought back.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
from typing import Any

from bio_ce.core.models import MemoryNotFoundError, MemoryScope, RevisionConflictError
from bio_ce.spaces import INBOX_SUFFIX, PERSONAL_SPACE

MIGRATION_REASON = "before-migration"
EXPORT_PREFIX = "BIO-CE-before-v0.5"
KEPT_SUFFIX = ".kept"


@dataclass(frozen=True, slots=True)
class Inventory:
    inbox: tuple[tuple[str, MemoryScope], ...]  # (memory_id, inbox scope)
    reviews: tuple[Any, ...]  # pending ReviewItem
    proposals: tuple[dict[str, Any], ...]  # pending curation_proposals rows
    discards: tuple[dict[str, Any], ...]  # pending discard proposals (curation_items)
    candidates: tuple[dict[str, Any], ...]  # waiting capture candidates
    kept: tuple[tuple[str, MemoryScope], ...]  # kept originals: listed in the file only

    @property
    def counts(self) -> dict[str, int]:
        return {"inbox": len(self.inbox), "reviews": len(self.reviews),
                "proposals": len(self.proposals) + len(self.discards), "candidates": len(self.candidates)}

    @property
    def empty(self) -> bool:
        return not any(self.counts.values())


@dataclass
class Outcome:
    choice: str
    export_path: Path
    backup: Path | None
    batch_id: str
    made: list[dict[str, Any]] = field(default_factory=list)
    not_applied: list[dict[str, Any]] = field(default_factory=list)
    closed: int = 0


def default_export_folder() -> Path:
    """Where the file goes unless the person picks another folder: Documents, else the home folder (never the data
    folder)."""
    documents = Path.home() / "Documents"
    return documents if documents.is_dir() else Path.home()


def inventory(store, control) -> Inventory:
    inbox = [(memory_id, MemoryScope(project, namespace))
             for memory_id, project, namespace, _created in store.inbox_items()]
    kept = store.kept_items()  # listed in the file only; never changed
    candidates = tuple(control.capture_candidates(status="pending")) + tuple(control.capture_candidates(status="held"))
    return Inventory(tuple(inbox), tuple(control.reviews(limit=10_000)), tuple(control.curation_proposals()),
                     tuple(control.curation_items()), candidates, tuple(kept))


def _space_names(control) -> dict[tuple[str, str], str]:
    names = {(space.project, space.namespace): space.display_name for space in control.spaces(include_archived=True)}
    names[(PERSONAL_SPACE.project, PERSONAL_SPACE.namespace)] = PERSONAL_SPACE.display_name
    return names


def _curated(scope: MemoryScope) -> MemoryScope:
    namespace = scope.namespace[: -len(INBOX_SUFFIX)] if scope.namespace.endswith(INBOX_SUFFIX) else scope.namespace
    return MemoryScope(scope.project, namespace)


def export(store, control, items: Inventory, folder: str | os.PathLike[str], *, now: datetime | None = None) -> Path:
    """Every item, as JSON, in a new file in ``folder`` (never overwriting)."""
    now = now or datetime.now(timezone.utc)
    names = _space_names(control)
    rows: list[dict[str, Any]] = []

    def space_of(scope: MemoryScope) -> str:
        curated = _curated(scope)
        return names.get((curated.project, curated.namespace), f"{curated.project}/{curated.namespace}")

    for kind, entries in (("inbox", items.inbox), ("kept_original", items.kept)):
        for memory_id, scope in entries:
            try:
                revision = store.read(scope, memory_id)
            except MemoryNotFoundError:
                # Owner 2026-11-25 (D-114 item 4): an item that was counted and is no longer there (moved or
                # deleted in between) is named in the file, never left out in silence. Its text is not here.
                rows.append({"kind": kind, "memory_id": memory_id, "space": space_of(scope), "gone": True})
                continue
            rows.append({"kind": kind, "memory_id": memory_id, "space": space_of(scope), "title": revision.title,
                         "content": revision.content, "recorded_at": str(revision.recorded_at),
                         "source": revision.source.source_type})
    for item in items.reviews:
        rows.append({"kind": f"review_{item.kind}", "review_id": item.review_id, "memory_id": item.memory_id,
                     "space": space_of(MemoryScope(str(item.metadata.get("project") or "bio-ce-personal"),
                                                   str(item.metadata.get("namespace") or "default"))),
                     "title": item.title, "content": item.content, "host": item.host,
                     "created_at": item.created_at, "reason": item.review_reason})
    for row in items.proposals:
        rows.append({"kind": f"proposal_{row['action']}", "proposal_id": row["proposal_id"],
                     "memory_ids": row.get("memory_ids"), "title": row["draft_title"],
                     "content": row["draft_content"], "created_at": row["run_at"]})
    for row in items.discards:
        rows.append({"kind": "discard_proposal", "item_id": row["item_id"], "memory_ids": row.get("memory_ids"),
                     "created_at": row["created_at"]})
    for row in items.candidates:
        rows.append({"kind": "capture_candidate", "candidate_id": row.candidate_id, "title": row.title,
                     "content": row.content, "host": row.host, "created_at": row.created_at})
    target_folder = Path(folder)
    target_folder.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y%m%d-%H%M%S")
    path = target_folder / f"{EXPORT_PREFIX}-{stamp}.json"
    number = 2
    while path.exists():
        path = target_folder / f"{EXPORT_PREFIX}-{stamp}-{number}.json"
        number += 1
    payload = {"exported_at": now.isoformat(), "note": "What waited outside the memories before BIO CE v0.5.",
               "items": rows}
    with open(path, "x", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    return path


def _close_the_rest(control, items: Inventory, *, applied_reviews: set[int]) -> int:
    closed = 0
    note = "v0.5 migration: exported to a file, not carried out"
    for item in items.reviews:
        if item.review_id not in applied_reviews and control.review(item.review_id).status == "pending":
            control.resolve_review(item.review_id, "rejected", note)
            closed += 1
    for row in items.proposals:
        control.set_curation_proposal_status(int(row["proposal_id"]), "rejected")
        closed += 1
    for row in items.discards:
        control.set_curation_status(int(row["item_id"]), "kept")  # not discarded: the items became memories
        closed += 1
    closed += control.close_capture_candidates([int(row.candidate_id) for row in items.candidates])
    return closed


def to_memories(service, control, folder, *, now: datetime | None = None) -> Outcome:
    """The "to memories" choice (M7). ``service`` is the app's DesktopMemoryService."""
    return _run(service, control, folder, "to_memories", now=now)


def clear_all(service, control, folder, *, now: datetime | None = None) -> Outcome:
    """The "clear all" choice (M7b): inbox items become retracted memories (restorable); the rest is closed."""
    return _run(service, control, folder, "clear_all", now=now)


def _run(service, control, folder, choice: str, *, now: datetime | None) -> Outcome:
    from bio_ce.authorship import user_author, with_author
    from bio_ce.core.models import SourceProvenance

    store = service._store
    items = inventory(store, control)
    backup = service.automatic_backup(MIGRATION_REASON, control=control)
    path = export(store, control, items, folder, now=now)
    batch_id = f"mig_{secrets.token_hex(6)}"
    outcome = Outcome(choice, path, backup, batch_id)
    for memory_id, scope in items.inbox:
        target = _curated(scope)
        if store.leave_inbox(scope, target, [memory_id]) != 1:
            # Owner 2026-11-25 (D-114 item 4): an item that did not move is listed, never skipped in silence.
            # The migration did nothing to it. ``now`` is where it is (None: deleted since it was counted).
            location = store.location(memory_id)
            still_there = location == (scope.project, scope.namespace)
            outcome.not_applied.append({"memory_id": memory_id, "kind": "inbox",
                                        "why": "not_moved" if still_there else "not_in_inbox",
                                        "now": location[1] if location else None})
            continue
        current = store.read(target, memory_id)
        if choice == "clear_all":
            source = with_author(SourceProvenance("v05-migration", "bio-ce-desktop"), user_author())
            current = store.retract(target, memory_id, expected_revision_id=current.revision_id, source=source)
        control.add_migration_item(batch_id, memory_id=memory_id, scope=target, kind="inbox",
                                   made_revision_id=current.revision_id)
        outcome.made.append({"memory_id": memory_id, "kind": "inbox"})
    applied: set[int] = set()
    if choice == "to_memories":
        reviews = ReviewService(store, control, service.scope)
        for item in items.reviews:
            if item.kind not in ("create", "update"):
                continue
            try:
                revision = reviews.approve(item.review_id)
            except (RevisionConflictError, MemoryNotFoundError, ValueError) as error:
                outcome.not_applied.append({"review_id": item.review_id, "title": item.title, "why": str(error)})
                applied.add(item.review_id)  # approve() closed it as failed
                continue
            applied.add(item.review_id)
            scope = MemoryScope(*_scope_of(store, revision.memory_id))
            control.add_migration_item(batch_id, memory_id=revision.memory_id, scope=scope,
                                       kind=f"review_{item.kind}", made_revision_id=revision.revision_id)
            outcome.made.append({"memory_id": revision.memory_id, "kind": f"review_{item.kind}"})
    outcome.closed = _close_the_rest(control, items, applied_reviews=applied)
    control.set_migration_done(batch_id, choice=choice, export_path=str(path))
    return outcome


def _scope_of(store, memory_id: str) -> tuple[str, str]:
    location = store.location(memory_id)
    if location is None:
        raise MemoryNotFoundError("memory is unavailable in the requested scope")
    return location


def undo(service, control, batch_id: str) -> dict[str, Any]:
    """Take back what a migration made: retract each memory (restorable); a memory changed by an update goes back to
    the revision before. A memory changed since is skipped and listed."""
    from bio_ce.authorship import user_author, with_author
    from bio_ce.core.models import SourceProvenance

    store = service._store
    done, skipped = [], []
    for row in control.migration_items(batch_id):
        scope = MemoryScope(row["project"], row["namespace"])
        try:
            current = store.read(scope, row["memory_id"])
        except MemoryNotFoundError:
            skipped.append(row["memory_id"])
            continue
        if current.revision_id != row["made_revision_id"]:
            skipped.append(row["memory_id"])
            continue
        source = with_author(SourceProvenance("v05-migration-undo", "bio-ce-desktop"), user_author())
        if row["kind"] == "review_update":
            history = store.history(scope, row["memory_id"])
            before = history[-2] if len(history) >= 2 else None
            if before is None:
                skipped.append(row["memory_id"])
                continue
            store.revise(scope, row["memory_id"], expected_revision_id=current.revision_id, title=before.title,
                         content=before.content or "", source=source)
        else:
            store.retract(scope, row["memory_id"], expected_revision_id=current.revision_id, source=source)
        done.append(row["memory_id"])
    control.set_migration_undone(batch_id)
    return {"undone": done, "skipped": skipped}


# Conversation-capture candidates: their text still goes after 14 days (M8) -----------------------------------------

def expire_candidates(control, now: datetime | None = None) -> int:
    """v0.5 V5 (BIO_CE_V05_MODEL.md §5.2, M8): a waiting candidate an earlier version left loses its text when its
    14 days are up, as the removed capture upkeep did, while capture is gone; returns how many."""
    moment = now or datetime.now(timezone.utc)
    expired = control.expire_capture_candidates(
        moment.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z"))
    if expired:
        control.bump_metric("decided.expired", expired)  # the measurements count them, as before
    return expired


# Approving a waiting review item (moved here unchanged from auto_memory.ReviewService in V5) ------------------------

APPROVED_SOURCE_TYPE = "ai-suggested-user-approved"


def review_scope(item, default: MemoryScope) -> MemoryScope:
    """The scope a queued item was made for (v0.4.2 records it); older items belong to General."""
    project, namespace = item.metadata.get("project"), item.metadata.get("namespace")
    if isinstance(project, str) and isinstance(namespace, str) and project and namespace:
        return MemoryScope(project, namespace)
    return default


class _MarkedReview(RevisionConflictError):
    """A bulk migration never clears a wrong mark or edits around it."""


class ReviewService:
    """The migration's "To memories" for a waiting review item (v0.5 V5: the review queue's screens are gone; only
    the migration approves what an earlier version queued). A wrong mark blocks legacy requests too."""

    def __init__(self, store, control, scope: MemoryScope) -> None:
        self.store = store
        self.control = control
        self.scope = scope

    def approve(self, review_id: int, *, title: str | None = None, content: str | None = None,
                as_new: bool = False):
        """Apply a queued proposal, optionally with the user's edits.

        Only a pending item is applied. The memory write and the queue update live in two
        SQLite files, so the status is checked before anything is written: an item that was
        already approved, rejected, or failed must never change memories again.

        ``as_new`` (a proposed change only): add it as a new memory instead; the memory it would have changed
        stays as it is.
        """
        from contextlib import nullcontext

        from bio_ce.authorship import AUTHOR, VIA_REVIEW, author_of, handled, user_author, with_author
        from bio_ce.control_store import REVIEW_APPROVED, REVIEW_FAILED
        from bio_ce.core.models import SourceProvenance
        from bio_ce.inbox import erase_kept_for, kept_originals
        from bio_ce.memory_policy import detect_secrets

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
                    if item.kind == "update":
                        self._check_target(item)
                    if item.kind == "create" or as_new:
                        revision = self.store.add(scope, title=final_title, content=final_content, source=source)
                    elif item.kind == "update":
                        revision = self.store.revise(scope, item.memory_id,
                                                     expected_revision_id=item.expected_revision_id,
                                                     title=final_title, content=final_content, source=source)
                    else:
                        kept = kept_originals(self.store, scope, [item.memory_id])  # before: a retracted one can't
                        with self.control.held_write():
                            self._check_target(item)
                            revision = self.store.retract(scope, item.memory_id,
                                                          expected_revision_id=item.expected_revision_id, source=source)
                        erase_kept_for(self.store, self.control, scope, kept,  # the items kept for it go with it
                                       leaving=[item.memory_id])
                except (RevisionConflictError, MemoryNotFoundError) as exc:
                    failed = exc
            if failed is not None:
                reason = "marked wrong" if isinstance(failed, _MarkedReview) else "the memory changed after the request"
                self.control.resolve_review(review_id, REVIEW_FAILED, reason)
                self.control.record(host=item.host, connection_id=item.connection_id, action=f"review-{item.kind}",
                                    outcome="failed", memory_id=item.memory_id, title=item.title)
            else:
                self.control.resolve_review(review_id, REVIEW_APPROVED, "approved by the user as a new memory"
                                            if as_new else "approved by the user")
                self.control.record(host=item.host, connection_id=item.connection_id, action=f"review-{item.kind}",
                                    outcome="approved-as-new" if as_new else "approved",
                                    memory_id=revision.memory_id, revision_id=revision.revision_id,
                                    title=final_title)
        if isinstance(failed, _MarkedReview):
            raise failed
        if failed is not None:
            raise RevisionConflictError("The memory changed after this request was made. Nothing was changed.") \
                from failed
        return revision

    def _check_target(self, item):
        """Under the control writer lock, before a new mutation, never during crash reconciliation."""
        from bio_ce.control_store import ControlStoreError
        from bio_ce.storage.project_schema import _installed

        if self._pending(item.review_id) != item:
            raise ControlStoreError("That review item was already handled. Nothing was changed.")
        with self.store._read_transaction():
            if _installed(self.store._connection):
                self.control.require_flag_cutover()
        if any(row["memory_id"] == item.memory_id for row in self.control.open_flags()):
            raise _MarkedReview("This memory is marked wrong. The older request was not applied.")

    def _applied(self, item, scope: MemoryScope, source_ref: str, as_new: bool):
        """The revision this item's approval already wrote (a crash before the item was marked), or None."""
        from bio_ce.inbox import _kept_chain, _kept_in, erase_kept_for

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

    def _pending(self, review_id: int):
        from bio_ce.control_store import REVIEW_PENDING, ControlStoreError

        item = self.control.review(review_id)
        if item.status != REVIEW_PENDING:
            raise ControlStoreError("That review item was already handled. Nothing was changed.")
        return item
