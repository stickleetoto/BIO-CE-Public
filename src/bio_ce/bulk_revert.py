# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Undo what one AI connection wrote in a period (LLM-only stage 2; owner approval 2026-11-24, item F; design §3 d,
§6.3, O11 a).

``preview`` picks, by the recorded author (the connection BIO CE made; revisions from before authors were recorded
are never picked), every memory that connection changed in ``start`` <= recorded_at < ``end`` and says for each what
would happen:

- ``revert``: back to the version right before the connection's first change in the period (a new revision);
- ``retract``: the connection made the memory in the period (it can be brought back);
- ``restore``: the connection retracted it in the period (it comes back with the text it had).

Skipped, never overwritten, with the reason: ``changed_later`` (someone else, or the same connection outside the
period, changed it after), ``inbox`` (inbox items are sorted in the inbox). Nothing changes until ``apply``, which
checks each memory again (``changed_since_preview``) and writes each change as a new revision whose author is an undo
naming the batch. ``undo`` puts a batch's memories back the same way (an undo is a batch too, and can be undone);
what changed since is skipped (``changed_since_batch``). The batch and its memories (ids only) are kept in the
control file.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import secrets
from typing import Any

from bio_ce.authorship import AI, author_of, revert_author, with_author
from bio_ce.core.models import MemoryScope, RevisionKind, SourceProvenance, normalize_timestamp
from bio_ce.storage.sqlite_store import INBOX_SUFFIX, KEPT_SUFFIX

REVERT, RETRACT, RESTORE = "revert", "retract", "restore"
CHANGED_LATER, INBOX, CHANGED_SINCE_PREVIEW, CHANGED_SINCE_BATCH = (
    "changed_later", "inbox", "changed_since_preview", "changed_since_batch")
SOURCE_TYPE, SOURCE_REF = "user-undo", "bio-ce-desktop"


@dataclass(frozen=True)
class Item:
    memory_id: str
    scope: MemoryScope
    title: str
    action: str
    expected_revision_id: str  # the memory's current revision when previewed
    target_revision_id: str | None  # the revision whose text comes back (revert, restore)
    target_content: str | None
    changes: int  # the connection's revisions in the period this undoes


@dataclass(frozen=True)
class Skipped:
    memory_id: str
    title: str
    reason: str
    changed_by: dict[str, Any] | None = None


@dataclass
class Plan:
    connection_id: str
    start: str
    end: str
    items: list[Item] = field(default_factory=list)
    skipped: list[Skipped] = field(default_factory=list)


@dataclass
class Result:
    batch_id: str
    done: list[Item] = field(default_factory=list)
    skipped: list[Skipped] = field(default_factory=list)


def _stamp(value: str | datetime) -> str:
    return normalize_timestamp(value, "period") or ""


def _by(revision, connection_id: str) -> bool:
    author = author_of(revision)
    return author.get("kind") == AI and author.get("connection_id") == connection_id


def _title(revisions) -> str:
    return next((r.title for r in reversed(revisions) if r.title), "")


def preview(store, connection_id: str, start: str | datetime, end: str | datetime) -> Plan:
    plan = Plan(str(connection_id), _stamp(start), _stamp(end))
    for memory_id in store.memories_by_author(plan.connection_id, start=plan.start, end=plan.end):
        scope, revisions, current_id = store.timeline(memory_id)
        title = _title(revisions)
        if scope.namespace.endswith((INBOX_SUFFIX, KEPT_SUFFIX)):
            plan.skipped.append(Skipped(memory_id, title, INBOX))
            continue
        picked = [index for index, revision in enumerate(revisions)
                  if _by(revision, plan.connection_id) and plan.start <= revision.recorded_at < plan.end]
        last = picked[-1]
        if last != len(revisions) - 1 or revisions[last].revision_id != current_id:
            plan.skipped.append(Skipped(memory_id, title, CHANGED_LATER, author_of(revisions[last + 1])))
            continue
        current, first = revisions[-1], picked[0]
        before = revisions[first - 1] if first > 0 else None
        if before is None or before.kind == RevisionKind.RETRACTION.value:
            if current.kind == RevisionKind.RETRACTION.value:
                continue  # made and retracted again within the period: nothing to undo
            plan.items.append(Item(memory_id, scope, title, RETRACT, current_id, None, None, len(picked)))
        elif current.kind == RevisionKind.RETRACTION.value:
            plan.items.append(Item(memory_id, scope, title, RESTORE, current_id, before.revision_id, before.content,
                                   len(picked)))
        else:
            plan.items.append(Item(memory_id, scope, title, REVERT, current_id, before.revision_id, before.content,
                                   len(picked)))
    return plan


def _source(batch_id: str, undone: str, author: dict[str, Any], undoes: str | None = None) -> SourceProvenance:
    metadata: dict[str, Any] = {"undo_of": undone, "bulk_revert": batch_id}
    if undoes:
        metadata["bulk_revert_undoes"] = undoes
    return with_author(SourceProvenance(SOURCE_TYPE, SOURCE_REF, metadata), author)


def _change(store, item_scope: MemoryScope, memory_id: str, action: str, expected: str, target: str | None,
            batch_id: str, undoes: str | None = None):
    """One memory's change, as a new revision whose author is an undo naming the batch."""
    if action == REVERT:
        _scope, revisions, _current = store.timeline(memory_id)
        text = next(revision for revision in revisions if revision.revision_id == target)
        return store.revise(item_scope, memory_id, expected_revision_id=expected, title=text.title,
                            content=text.content, source=_source(batch_id, expected, revert_author(target), undoes))
    if action == RETRACT:
        return store.retract(item_scope, memory_id, expected_revision_id=expected,
                             source=_source(batch_id, expected, revert_author(undo_of=expected), undoes))
    return store.restore_retracted(item_scope, memory_id, expected_revision_id=expected, target_revision_id=target,
                                   source=_source(batch_id, expected, revert_author(target), undoes))


def _new_batch() -> str:
    return "bulk_" + secrets.token_hex(8)


def apply(store, control, plan: Plan) -> Result:
    result = Result(_new_batch(), skipped=list(plan.skipped))
    control.start_bulk_revert(result.batch_id, connection_id=plan.connection_id, period_start=plan.start,
                              period_end=plan.end)
    for item in plan.items:
        _scope, _revisions, current_id = store.timeline(item.memory_id)
        if current_id != item.expected_revision_id:
            result.skipped.append(Skipped(item.memory_id, item.title, CHANGED_SINCE_PREVIEW))
            continue
        made = _change(store, item.scope, item.memory_id, item.action, item.expected_revision_id,
                       item.target_revision_id, result.batch_id)
        control.add_bulk_revert_item(result.batch_id, memory_id=item.memory_id, project=item.scope.project,
                                     namespace=item.scope.namespace, action=item.action,
                                     before_revision_id=item.expected_revision_id, made_revision_id=made.revision_id,
                                     target_revision_id=item.target_revision_id)
        result.done.append(item)
    control.finish_bulk_revert(result.batch_id, skipped=len(result.skipped))
    return result


def retract_made(store, control, origin: str, memory_ids, *, made_by) -> Result:
    """v0.5 V4c (BIO_CE_V05_MODEL.md §3): retract memories one writer made, as one batch named ``origin`` (an import:
    "import:<batch id>"), so the batch can be undone like any other. A memory is retracted only while its one
    revision is still the one ``made_by`` recognizes; anything changed since, or already retracted, is skipped."""
    from datetime import timezone

    now = _stamp(datetime.now(timezone.utc))
    result = Result(_new_batch())
    control.start_bulk_revert(result.batch_id, connection_id=origin, period_start=now, period_end=now)
    for memory_id in memory_ids:
        try:
            scope, revisions, current_id = store.timeline(memory_id)
        except Exception:  # noqa: BLE001 - a memory that is gone (forgotten completely) has nothing to undo
            continue
        title = _title(revisions)
        current = revisions[-1]
        if len(revisions) != 1 or current.revision_id != current_id or not made_by(current) \
                or current.kind == RevisionKind.RETRACTION.value:
            result.skipped.append(Skipped(memory_id, title, CHANGED_SINCE_BATCH, author_of(current)))
            continue
        made = _change(store, scope, memory_id, RETRACT, current_id, None, result.batch_id)
        control.add_bulk_revert_item(result.batch_id, memory_id=memory_id, project=scope.project,
                                     namespace=scope.namespace, action=RETRACT, before_revision_id=current_id,
                                     made_revision_id=made.revision_id, target_revision_id=None)
        result.done.append(Item(memory_id, scope, title, RETRACT, current_id, None, None, 1))
    control.finish_bulk_revert(result.batch_id, skipped=len(result.skipped))
    return result


_INVERSE = {REVERT: REVERT, RETRACT: RESTORE, RESTORE: RETRACT}


def undo(store, control, batch_id: str) -> Result:
    """Put a batch's memories back as they were before it; what changed since is skipped."""
    batch, items = control.bulk_revert(batch_id)
    if batch is None:
        raise KeyError(batch_id)
    result = Result(_new_batch())
    control.start_bulk_revert(result.batch_id, connection_id=batch["connection_id"],
                              period_start=batch["period_start"], period_end=batch["period_end"], undoes=batch_id)
    for row in items:
        memory_id, scope = row["memory_id"], MemoryScope(row["project"], row["namespace"])
        _scope, revisions, current_id = store.timeline(memory_id)
        title = _title(revisions)
        if current_id != row["made_revision_id"]:
            result.skipped.append(Skipped(memory_id, title, CHANGED_SINCE_BATCH))
            continue
        action = _INVERSE[row["action"]]
        # back to the revision the batch started from (for a retraction it made: the text it had before)
        target = row["before_revision_id"] if action in (REVERT, RESTORE) else None
        made = _change(store, scope, memory_id, action, current_id, target, result.batch_id, undoes=batch_id)
        control.add_bulk_revert_item(result.batch_id, memory_id=memory_id, project=scope.project,
                                     namespace=scope.namespace, action=action, before_revision_id=current_id,
                                     made_revision_id=made.revision_id, target_revision_id=target)
        result.done.append(Item(memory_id, scope, title, action, current_id, target, None, 1))
    control.finish_bulk_revert(result.batch_id, skipped=len(result.skipped))
    return result
