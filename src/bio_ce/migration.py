# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The one-time v0.5 migration of what waited outside the memories (owner 2026-11-24; BIO_CE_V05_MODEL.md §5).

v0.5 keeps only memories. What is left from earlier versions — inbox items, requests waiting for review, cleanup and
discard proposals, conversation-capture candidates — is never dropped silently. The person chooses once:

- ``to_memories``: inbox items become memories in the same space (same id, same revisions and authors); a waiting
  create becomes a memory, a waiting update is applied only when the memory is still at the revision it was made
  for. Retraction requests, discard proposals and merge/update proposals are NOT carried out. Capture candidates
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
    from bio_ce.auto_memory import ReviewService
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
