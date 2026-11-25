# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Windows desktop memory manager backed by the BIO CE SQLite store.

This module owns data locations, settings, and the user-directed memory
service. The window itself lives in :mod:`bio_ce.ui`.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import sys
import time
import tkinter as tk
from tkinter import messagebox
from typing import Mapping
import uuid

from bio_ce import __version__
from bio_ce.authorship import (
    VIA_INBOX,
    author_of,
    carried,
    handled,
    origin_of,
    revert_author,
    user_author,
    with_author,
)
from bio_ce.auto_memory import ReviewService
from bio_ce.control_store import AUTO_BACKUP_KEEP, ControlStore, control_database_for
from bio_ce.core.models import (
    MemoryNotFoundError,
    MemoryRevision,
    MemoryScope,
    SearchHit,
    SourceProvenance,
)
from bio_ce.db_diagnostics import note_step
from bio_ce.storage.backup import (
    PAIR_MATCHED,
    BackupConflictError,
    check_pair,
    clean_backup_leftovers,
    create_backup,
    prune_automatic_backups,
    remove_sqlite_sidecars,
    stage_restore,
)
from bio_ce.inbox import (
    ForgetResult,
    discard_inbox_items,
    erase_kept_for,
    finish_pending_cleanups,
    forget_memory,
    inbox_scope,
    kept_originals,
    kept_scope,
    kept_to_erase,
    kept_to_forget,
    run_expiry,
)
from bio_ce.memory_policy import DUPLICATE_THRESHOLD, detect_secrets, normalize, similarity
from bio_ce.storage.sidecars import DiskSpaceError, LeftoverSidecarsError
from bio_ce.storage.sqlite_store import RetractedMemory, SQLiteMemoryStore
from bio_ce.ui.app import BIOCEDesktop
from bio_ce.ui.dialogs import ask_privacy_consent, explain_disk_space, explain_leftover_sidecars
from bio_ce.ui.i18n import resolve, set_language
from bio_ce.ui.theme import Theme, app_icon, apply_window_chrome, enable_windows_dpi_awareness


_LOG = logging.getLogger(__name__)
PERSONAL_SCOPE = MemoryScope("bio-ce-personal", "default")
_SETTINGS_VERSION = 1
INSTANCE_MUTEX_NAME = "BIO-CE-Desktop-SingleInstance"
WINDOW_TITLE = "BIO Community Edition"
DATABASE_IN_USE = (
    "The database is in use by another program, such as another BIO CE window or a connected AI host. "
    "Close it and try again."
)
USER_APP_CLOSER = "user_app"  # who closed a "wrong" mark in the app (owner, dev9 review)


def _close_mark(control: ControlStore | None, database: Path, memory_id: str) -> None:
    """A deleted memory's open "wrong" mark is resolved as retracted, by the person. Never fails the delete."""
    owned = None
    try:
        if control is None:
            path = control_database_for(database)
            if not path.is_file():
                return
            control = owned = ControlStore(path)
        control.close_flag(memory_id, "retracted", closed_by=USER_APP_CLOSER)
    except Exception:  # noqa: BLE001 - the memory is deleted either way; the mark only stays open
        _LOG.warning("a deleted memory's mark could not be closed", exc_info=True)
    finally:
        if owned is not None:
            owned.close()


@dataclass(frozen=True, slots=True)
class AppDataPaths:
    """Separated locations for user data and the synthetic demo database."""

    root: Path
    user_database: Path
    demo_database: Path
    settings_file: Path

    @classmethod
    def under(cls, root: str | Path) -> "AppDataPaths":
        resolved = Path(root).expanduser().resolve()
        return cls(
            root=resolved,
            user_database=resolved / "data" / "memories.sqlite3",
            demo_database=resolved / "demo" / "demo.sqlite3",
            settings_file=resolved / "settings.json",
        )

    @classmethod
    def from_local_app_data(
        cls, environ: Mapping[str, str] | None = None
    ) -> "AppDataPaths":
        values = os.environ if environ is None else environ
        local_app_data = values.get("LOCALAPPDATA")
        if not local_app_data:
            raise RuntimeError("Windows LOCALAPPDATA is not available")
        return cls.under(Path(local_app_data) / "BIO-CE")


class DesktopSettingsError(RuntimeError):
    """Local desktop settings exist but cannot be safely interpreted."""


def privacy_acknowledged(settings_file: str | Path) -> bool:
    path = Path(settings_file)
    if not path.exists():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise DesktopSettingsError("BIO CE settings could not be read") from exc
    if (
        not isinstance(data, dict)
        or data.get("settings_version") != _SETTINGS_VERSION
        or type(data.get("privacy_acknowledged")) is not bool
    ):
        raise DesktopSettingsError("BIO CE settings have an unsupported format")
    return data["privacy_acknowledged"]


def save_privacy_acknowledgement(settings_file: str | Path) -> None:
    path = Path(settings_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    payload = json.dumps(
        {"settings_version": _SETTINGS_VERSION, "privacy_acknowledged": True},
        sort_keys=True,
    )
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(payload)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except OSError as exc:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise DesktopSettingsError("BIO CE privacy setting could not be saved") from exc


# D-114 (owner 2026-11-25): what is left when a step of the inbox move fails (each step before it is committed).
_MOVE_LEFT = {
    "read": {"item": "inbox", "memory_made": False},
    "add": {"item": "inbox", "memory_made": False},
    "revise": {"item": "inbox", "memory_made": False},
    "keep_aside": {"item": "inbox", "memory_made": True},
    "record": {"item": "kept", "memory_made": True},
}


class DesktopMemoryService:
    """Explicit user-directed memory operations over the real SQLite store."""

    def __init__(self, database: str | Path) -> None:
        self.database = Path(database).expanduser().resolve()
        self.scope = PERSONAL_SCOPE
        self._store = SQLiteMemoryStore(self.database)

    def count(self) -> int:
        return self._store.count_current(self.scope)

    def list(self, *, limit: int = 100, offset: int = 0) -> tuple[MemoryRevision, ...]:
        return self._store.list_current(self.scope, limit=limit, offset=offset)

    def search(self, query: str, *, limit: int = 50) -> tuple[SearchHit, ...]:
        return self._store.search(self.scope, query, limit=limit)

    def read(self, memory_id: str) -> MemoryRevision:
        return self._store.read(self.scope, memory_id)

    def history(self, memory_id: str) -> tuple[MemoryRevision, ...]:
        return self._store.history(self.scope, memory_id)

    def authors(self, memory_id: str) -> tuple[tuple[str, int, dict], ...]:
        """Who wrote each revision of a current memory, oldest first: (revision_id, number, author) (work A-6)."""
        return tuple((revision.revision_id, revision.revision_number, author_of(revision))
                     for revision in self._store.history(self.scope, memory_id))

    def add(self, *, title: str, content: str, source_ref: str) -> MemoryRevision:
        return self._store.add(
            self.scope,
            title=title,
            content=content,
            source=with_author(SourceProvenance("user-entered", source_ref), user_author()),  # work A
        )

    def revise(
        self,
        current: MemoryRevision,
        *,
        title: str,
        content: str,
        source_ref: str,
    ) -> MemoryRevision:
        return self._store.revise(
            self.scope,
            current.memory_id,
            expected_revision_id=current.revision_id,
            title=title,
            content=content,
            source=with_author(SourceProvenance("user-entered", source_ref), user_author()),  # work A
        )

    def retract(self, current: MemoryRevision, *, control: ControlStore | None = None) -> MemoryRevision:
        """Retract a memory; the inbox items kept for it (so a suggestion or a move could be undone) are discarded
        with it, the way a discard deletes."""
        kept = kept_originals(self._store, self.scope, [current.memory_id])
        revision = self._store.retract(
            self.scope,
            current.memory_id,
            expected_revision_id=current.revision_id,
            source=with_author(SourceProvenance("user-requested-retraction", "bio-ce-desktop"), user_author()),
        )
        _close_mark(control, self.database, current.memory_id)  # a deleted memory's "wrong" mark is resolved
        if kept:
            owned = control is None
            control = control or ControlStore(control_database_for(self.database))
            try:
                erase_kept_for(self._store, control, self.scope, kept, leaving=[current.memory_id])
            finally:
                if owned:
                    control.close()
        return revision

    def forget(self, current: MemoryRevision, *, control: ControlStore | None = None) -> ForgetResult:
        """Forget completely (v0.4.4): erase this memory, all its revisions, the inbox items kept for it, and the
        review items about it from BIO CE's files. No undo. Backups and exports made earlier still contain it.

        ``completed`` is False while another process (a connected MCP server) holds an older snapshot; the clean-up
        then finishes later through :meth:`finish_cleanups`. ``current`` may be a retracted memory's last revision
        (from :meth:`retracted`): its earlier revisions are erased the same way."""
        owned = control is None
        control = control or ControlStore(control_database_for(self.database))
        try:
            return forget_memory(self._store, control, self.scope, current.memory_id)
        finally:
            if owned:
                control.close()

    def retracted(self, *, limit: int = 500, offset: int = 0) -> tuple[RetractedMemory, ...]:
        """Retracted memories in this space, the latest first, so the user can find one and forget it completely."""
        return self._store.list_retracted(self.scope, limit=limit, offset=offset)

    def retracted_count(self) -> int:
        return self._store.count_retracted(self.scope)

    def kept_count(self, memory_id: str, *, inbox: bool = False) -> int:
        """How many inbox items kept for this memory go with it when it is deleted (shown before): those no other
        memory still keeps."""
        if inbox:
            return len(kept_to_erase(self._store, inbox_scope(self.scope), [memory_id]))
        # A deleted memory too (V5): what "Forget completely" erases, read as the forget reads it.
        return len(kept_to_forget(self._store, self.scope, memory_id))

    def approve_review(
        self, control: ControlStore, review_id: int, *, title: str | None = None, content: str | None = None
    ) -> MemoryRevision:
        """Apply an AI host's queued proposal, optionally with the user's edits."""
        return ReviewService(self._store, control, self.scope).approve(review_id, title=title, content=content)

    def approve_review_as_new(self, control: ControlStore, review_id: int, *, title: str | None = None,
                              content: str | None = None) -> MemoryRevision:
        """"Add as a new memory" for a proposed change (v0.4.4 Reviews tab): the proposal becomes a new memory,
        the memory it would have changed stays as it is, and the review is recorded as approved."""
        return ReviewService(self._store, control, self.scope).approve(review_id, title=title, content=content,
                                                                       as_new=True)

    def reject_review(self, control: ControlStore, review_id: int) -> None:
        ReviewService(self._store, control, self.scope).reject(review_id)

    # Spaces and the inbox -------------------------------------------------

    def use_space(self, curated: MemoryScope) -> None:
        """Show and edit memories of another space (General or a project space)."""
        self.scope = curated

    def inbox(self) -> tuple[MemoryRevision, ...]:
        """Every inbox item of this space (an import can add thousands), newest first."""
        items: list[MemoryRevision] = []
        while True:
            page = self._store.list_current(inbox_scope(self.scope), limit=500, offset=len(items))
            items.extend(page)
            if len(page) < 500:
                return tuple(items)

    def read_inbox(self, memory_id: str) -> MemoryRevision:
        return self._store.read(inbox_scope(self.scope), memory_id)

    def similar_curated(self, title: str, content: str) -> MemoryRevision | None:
        """A curated memory in this space that says nearly the same, to update instead of adding a copy."""
        candidate = f"{title}\n{content}"
        for hit in self._store.search(self.scope, candidate[:4000], limit=5):
            revision = self._store.read(self.scope, hit.memory_id)
            text = f"{revision.title}\n{revision.content or ''}"
            if similarity(candidate, text) >= DUPLICATE_THRESHOLD or normalize(content) in normalize(text):
                return revision
        return None

    def move_inbox(self, control: ControlStore, memory_id: str, *, title: str, content: str,
                   update: MemoryRevision | None = None) -> MemoryRevision:
        """Make an inbox item a curated memory (or update ``update`` with it). The inbox copy is kept aside, not
        deleted; it goes when the memory is retracted (owner rule 2026-11-16: only a delete removes rows)."""
        if detect_secrets(title, content):
            raise ValueError("This text contains a password, token, or key, so BIO CE won't store it.")
        earlier = list(update.source.metadata.get("kept") or ()) if update is not None else []
        # Work A (owner 2026-11-21; the defect fixed here): the item's author stays the author when its text is
        # moved as it is (an item without one passes on unknown), its source is kept as ``origin``, and the user is
        # recorded as who moved it. Text the user rewrote while moving is theirs.
        # D-114 (owner 2026-11-25): the item is read, then three steps are committed one by one. When one fails,
        # which one and what the earlier ones left is recorded (states, never text) and added to the error as a
        # note. What the steps do, and what happens to the error, is unchanged.
        step = "read"
        try:
            item = self._store.read(inbox_scope(self.scope), memory_id)
            source = with_author(SourceProvenance("user-entered", "bio-ce-inbox",
                                                  {"from_inbox": memory_id,
                                                   "kept": sorted(set(earlier) | {memory_id})}),
                                 carried(item, title, content), handled_by=handled(VIA_INBOX),
                                 origin=origin_of(item.source, author=author_of(item)))  # owner A1: the writer stays
            step = "revise" if update is not None else "add"
            if update is not None:
                revision = self._store.revise(self.scope, update.memory_id, expected_revision_id=update.revision_id,
                                              title=title, content=content, source=source)
            else:
                revision = self._store.add(self.scope, title=title, content=content, source=source)
            step = "keep_aside"
            self._store.move(inbox_scope(self.scope), kept_scope(self.scope), [memory_id])
            step = "record"
            control.record(host="bio-ce-desktop", connection_id=None, action="inbox-move", outcome="moved",
                           memory_id=revision.memory_id, revision_id=revision.revision_id, title=title,
                           detail={"project": self.scope.project})
        except Exception as exc:
            note_step(exc, self.database, where="inbox.move", step=step, left=_MOVE_LEFT[step])
            exc.add_note(f"inbox move: step {step} failed")
            raise
        return revision

    def undo_move_inbox(self, control: ControlStore, memory_id: str, result: MemoryRevision) -> MemoryRevision:
        """Undo :meth:`move_inbox` (v0.4.4 move table): the inbox item goes back to the inbox, and the memory goes
        back too, as long as it is still ``result``: one the move made is retracted (its kept item is not
        discarded, because it is the item given back), one it updated gets its earlier text and kept list back
        as a new revision. Nothing is deleted; a memory changed since raises RevisionConflictError and nothing
        changes. Returns the memory's new revision."""
        if result.previous_revision_id is None:
            revision = self._store.retract(self.scope, result.memory_id, expected_revision_id=result.revision_id,
                                           source=with_author(SourceProvenance("user-undo", "bio-ce-inbox",
                                                                               {"undo_of": result.revision_id}),
                                                              revert_author(undo_of=result.revision_id)))
        else:
            earlier = self._store.read(self.scope, result.memory_id, revision_id=result.previous_revision_id)
            metadata = {"undo_of": result.revision_id,
                        "kept": [kept for kept in earlier.source.metadata.get("kept") or () if kept != memory_id]}
            revision = self._store.revise(self.scope, result.memory_id, expected_revision_id=result.revision_id,
                                          title=earlier.title, content=earlier.content or "",
                                          source=with_author(SourceProvenance("user-undo", "bio-ce-inbox", metadata),
                                                             revert_author(earlier.revision_id)))
        self._store.move(kept_scope(self.scope), inbox_scope(self.scope), [memory_id])
        control.record(host="bio-ce-desktop", connection_id=None, action="inbox-move", outcome="undone",
                       memory_id=revision.memory_id, revision_id=revision.revision_id,
                       detail={"project": self.scope.project})
        return revision

    def revert_to(self, memory_id: str, *, expected_revision_id: str, target_revision_id: str) -> MemoryRevision:
        """An undo that puts an earlier revision's text back as a new revision (owner A3, 2026-11-22: the Undo after
        approving a review). The author is a revert naming that revision; a memory changed since ``expected``
        raises RevisionConflictError and nothing changes."""
        target = next((revision for revision in self._store.history(self.scope, memory_id)
                       if revision.revision_id == target_revision_id), None)
        if target is None or target.content is None:
            raise MemoryNotFoundError("memory is unavailable in the requested scope")  # the store's own message
        source = with_author(SourceProvenance("user-undo", "bio-ce-desktop", {"undo_of": expected_revision_id}),
                             revert_author(target_revision_id))
        return self._store.revise(self.scope, memory_id, expected_revision_id=expected_revision_id,
                                  title=target.title, content=target.content, source=source)

    def restore_retracted(self, memory_id: str) -> MemoryRevision:
        """Bring a deleted memory back (LLM-only stage 1): a new revision with the text it had right before it was
        deleted; the author is an undo naming that revision. Raises MemoryNotFoundError unless it is deleted."""
        history = self._store.retracted_history(self.scope, memory_id)
        target = next((revision for revision in reversed(history[:-1]) if revision.content is not None), None)
        if target is None:
            raise MemoryNotFoundError("memory is unavailable in the requested scope")
        source = with_author(SourceProvenance("user-undo", "bio-ce-desktop", {"undo_of": history[-1].revision_id}),
                             revert_author(target.revision_id))
        return self._store.restore_retracted(self.scope, memory_id, expected_revision_id=history[-1].revision_id,
                                             target_revision_id=target.revision_id, source=source)

    def flag_wrong(self, control: ControlStore, memory_id: str) -> int:
        """The person marks a memory wrong (LLM-only stage 1). Its text is not touched; no connection recalls it until
        an AI resolves it with the user (kept, fixed, retracted) or the person clears it."""
        current = self._store.read(self.scope, memory_id)
        return control.flag_wrong(memory_id, current.revision_id, project=self.scope.project,
                                  namespace=self.scope.namespace)

    def clear_flag(self, control: ControlStore, memory_id: str) -> bool:
        return control.close_flag(memory_id, "cleared", closed_by=USER_APP_CLOSER)

    def flag_of(self, control: ControlStore, memory_id: str) -> dict | None:
        """The flag in force on this memory, or None."""
        from bio_ce.flags import in_force

        flags = [flag for flag in control.open_flags() if flag["memory_id"] == memory_id]
        return in_force(control, self._store, flags).get(memory_id) if flags else None

    # LLM-only stage 2 (owner approval 2026-11-24, item F): undo what one AI connection wrote in a period.

    def bulk_revert_preview(self, control: ControlStore, connection_id: str, start, end):
        """What undoing ``connection_id``'s changes in [start, end) would do, memory by memory; changes nothing."""
        from bio_ce import bulk_revert

        return bulk_revert.preview(self._store, connection_id, start, end)

    def bulk_revert_apply(self, control: ControlStore, plan):
        """Carry out a previewed plan as one batch (new revisions only); returns what was done and skipped."""
        from bio_ce import bulk_revert

        return bulk_revert.apply(self._store, control, plan)

    def bulk_revert_undo(self, control: ControlStore, batch_id: str):
        """Put a batch's memories back as they were before it (itself a batch that can be undone)."""
        from bio_ce import bulk_revert

        return bulk_revert.undo(self._store, control, batch_id)

    def bulk_revert_batches(self, control: ControlStore) -> tuple[dict, ...]:
        return control.bulk_reverts()

    # v0.5 V3: the one-time migration (bio_ce.migration) -----------------------------------------------------------

    def migration_counts(self, control: ControlStore) -> dict[str, int]:
        from bio_ce import migration
        return migration.inventory(self._store, control).counts

    def migrate_to_memories(self, control: ControlStore, folder):
        from bio_ce import migration
        return migration.to_memories(self, control, folder)

    def migrate_clear_all(self, control: ControlStore, folder):
        from bio_ce import migration
        return migration.clear_all(self, control, folder)

    def undo_migration(self, control: ControlStore, batch_id: str) -> dict:
        from bio_ce import migration
        return migration.undo(self, control, batch_id)

    def undo_by_retracting(self, memory_id: str, *, expected_revision_id: str) -> MemoryRevision:
        """An undo that retracts the memory a step made (owner A3: the Undo after approving a new memory); the
        author is a revert naming the revision it undid. For a memory an approval made: it keeps no inbox items, so
        nothing else goes with it."""
        source = with_author(SourceProvenance("user-undo", "bio-ce-desktop", {"undo_of": expected_revision_id}),
                             revert_author(undo_of=expected_revision_id))
        return self._store.retract(self.scope, memory_id, expected_revision_id=expected_revision_id, source=source)

    def discard_inbox(self, control: ControlStore, memory_ids: list[str], *, item_id: int | None = None):
        return discard_inbox_items(self._store, control, inbox_scope(self.scope), memory_ids, item_id=item_id)

    def discard_proposal(self, control: ControlStore, item: dict) -> int:
        """Carry out one clean-up proposal now, across whatever spaces its items are in."""
        where = {memory_id: MemoryScope(project, namespace)
                 for memory_id, project, namespace, _created in self._store.inbox_items()}
        by_scope: dict[MemoryScope, list[str]] = {}
        for memory_id in item["memory_ids"]:
            if memory_id in where:
                by_scope.setdefault(where[memory_id], []).append(memory_id)
        if not by_scope:
            control.set_curation_status(int(item["item_id"]), "discarded")
            return 0
        return sum(discard_inbox_items(self._store, control, scope, ids, item_id=int(item["item_id"])).deleted
                   for scope, ids in by_scope.items())

    def run_inbox_expiry(self, control: ControlStore):
        return run_expiry(self._store, control)

    def finish_cleanups(self, control: ControlStore) -> int:
        return finish_pending_cleanups(self._store, control)

    def import_planner(self, spaces, *, size_limit: int, folder_labels=()) -> "ImportPlanner":
        """Reads the store to preview an import (v0.4.3 B); never writes."""
        from bio_ce.importer import ImportPlanner
        return ImportPlanner(self._store, spaces, size_limit=size_limit, folder_labels=folder_labels)

    def import_service(self, control: ControlStore, spaces) -> "ImportService":
        """Commits and undoes imports through this app's single writable connection."""
        from bio_ce.importer import ImportService
        return ImportService(self._store, control, spaces)

    def memory_facts(self) -> dict[str, dict]:
        """For the memory screen's sort and filter (v0.4.4 F4), this space: memory id -> when it was first saved
        and whether an import marked it sensitive. Reading only."""
        created = self._store.created_dates(self.scope)
        sensitive = self._store.marked_sensitive(self.scope)
        return {memory_id: {"created_at": when, "sensitive": memory_id in sensitive}
                for memory_id, when in created.items()}

    def export_selected(self, memory_ids: list[str] | tuple[str, ...]) -> str:
        """The chosen memories of this space as export lines (v0.4.4 F7), in the export's own format."""
        from bio_ce.exporter import export_line

        created = self._store.created_dates(self.scope)
        lines = []
        for memory_id in memory_ids:
            try:
                revision = self._store.read(self.scope, memory_id)
            except MemoryNotFoundError:
                continue
            lines.append(export_line(revision, created.get(memory_id), include_claimed=False))
        return "\n".join(lines)

    def export_text(self, spaces, options, *, personal_allowed: bool, aliases: dict | None = None):
        """The text of an export (v0.4.3 D); reading only. ``aliases``: space_id -> aliases (v0.5 V2)."""
        from bio_ce.exporter import build_export
        return build_export(self._store, spaces, options, personal_allowed=personal_allowed, aliases=aliases)

    def copy_text(self, spaces, *, budget: int | None, language: str):
        """The text of "Copy my context" (design R2 §8.1); reading only."""
        from bio_ce.context_copy import build_copy_text
        return build_copy_text(self._store, spaces, budget=budget, language=language)

    def capture(self, control: ControlStore, spaces):
        """Candidates found in conversations (design R2 stage C4) over this app's writable connection."""
        from bio_ce.capture.service import CaptureService
        return CaptureService(self._store, control, spaces, profile=os.environ.get("USERPROFILE"))

    def capture_upkeep(self, control: ControlStore) -> tuple[int, int]:
        """Expire candidates past their 14 days and bring held ones up (R2 §7.1-§7.2), whether capture is on or
        off; returns (expired, came up)."""
        from bio_ce.capture.collector import upkeep
        return upkeep(self.capture(control, control.spaces()))

    def curation(self, control: ControlStore, spaces) -> "CurationService":
        """Sorting suggestions for the inbox (v0.4.3 C) over this app's writable connection."""
        from bio_ce.curation import CurationService
        return CurationService(self._store, control, spaces)

    def move_memories(self, control: ControlStore, memory_ids: list[str] | tuple[str, ...], target: MemoryScope,
                      *, inbox: bool = False) -> dict:
        """Move memories of the current space (curated, or its inbox) to another space, after an automatic backup.

        The same memory ids keep their whole revision history; only the space changes. Personal is a target only
        while it is turned on (the caller checks), and the audit log keeps counts, never titles.
        """
        source = inbox_scope(self.scope) if inbox else self.scope
        destination = inbox_scope(target) if inbox else target
        ids = sorted(set(memory_ids))
        if not ids or source == destination:
            return {"moved": 0, "backup": None}
        backup = self.automatic_backup("before-move", control=control)
        moved = self._store.move(source, destination, ids)
        control.record(host="bio-ce-desktop", connection_id=None, action="space-move", outcome="moved",
                       detail={"count": moved, "from": f"{source.project}/{source.namespace}",
                               "to": f"{destination.project}/{destination.namespace}"})
        return {"moved": moved, "backup": backup}

    def automatic_backup(self, reason: str, *, control: ControlStore | None = None,
                         protect: tuple[Path, ...] = ()) -> Path:
        """A backup pair in the data folder's backups folder, made before a bulk change; never overwritten.

        Afterwards only the newest automatic pairs are kept (Settings: ``auto_backup_keep``, default 10), counting
        every reason together; backups the user named are never touched, nor ``protect`` (one being restored).
        Pruning never fails the backup: a file that can't be removed is recorded and tried again next time."""
        folder = self.database.parent / "backups"
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        made = self.create_backup(folder / f"auto-{reason}-{stamp}.sqlite3")
        self._prune_automatic_backups(folder, control, protect=protect)
        return made

    def _prune_automatic_backups(self, folder: Path, control: ControlStore | None, *,
                                 protect: tuple[Path, ...]) -> None:
        owned = None
        try:
            if control is None and control_database_for(self.database).is_file():
                control = owned = ControlStore(control_database_for(self.database))
            keep = control.auto_backup_keep() if control is not None else AUTO_BACKUP_KEEP[0]
            removed, failed = prune_automatic_backups(folder, keep, protect=protect)
            clean_backup_leftovers(folder)  # what a crashed backup left (temporary copies, a lone control file)
            if (removed or failed) and control is not None:
                # Counts only: a backup's file name can be personal.
                control.record(host="bio-ce-desktop", connection_id=None, action="backup-prune",
                               outcome="failed" if failed else "removed",
                               detail={"removed": removed, "failed": failed})
            elif failed:
                _LOG.warning("%d old automatic backup(s) could not be removed", failed)
        except Exception:  # noqa: BLE001 - the backup itself is made; pruning is retried next time
            _LOG.warning("old automatic backups could not be pruned", exc_info=True)
        finally:
            if owned is not None:
                owned.close()

    def create_backup(self, destination: str | Path) -> Path:
        """Memory snapshot X.sqlite3 plus the connection records X.control.sqlite3 beside it."""
        self._store.checkpoint(wait=False)  # D-127 a: the -wal folded in first (a busy file is left as it is)
        return create_backup(self.database, destination, control=control_database_for(self.database),
                             app_version=__version__)

    def restore_backup(self, backup: str | Path, *, control: ControlStore | None = None) -> dict:
        """Replace the memories with a backup, then reconcile the control file.

        Connections, permissions, and the audit log are never taken from the backup. Returns what happened to the
        control side: whether the pair file matched, spaces added, and review items that lost their target.

        The current memories are saved first in the backups folder ("auto-before-restore-…", returned as
        ``safety_backup``): a restore replaces them, and no action but a delete may lose a memory (2026-11-16).
        """
        source = Path(backup).expanduser().resolve()
        if source == self.database:
            raise BackupConflictError("The active database cannot be restored from itself.")
        pair_status, pair = check_pair(source)
        safety = self.automatic_backup("before-restore", control=control, protect=(source,))
        self._replace_database(source)
        owned = None
        if control is None and control_database_for(self.database).is_file():
            control = owned = ControlStore(control_database_for(self.database))
        if control is None:
            return {"pair": pair_status, "spaces_added": 0, "reviews_failed": 0, "discards_restored": 0,
                    "marks_restored": 0,
                    "restored_spaces": [], "safety_backup": safety}
        try:
            report = control.apply_restore(memories=self._store.inventory(),
                                           backup_control=pair if pair_status == PAIR_MATCHED else None,
                                           pair_status=pair_status)
            return {**report, "safety_backup": safety}
        finally:
            if owned is not None:
                owned.close()

    def _replace_database(self, source: Path) -> None:
        staged = stage_restore(source, self.database.parent)
        closed = False
        try:
            try:
                self._store.prepare_for_database_replacement()
            except RuntimeError as exc:
                raise BackupConflictError(DATABASE_IN_USE) from exc
            self._store.close()
            closed = True
            for suffix in ("-wal", "-shm"):
                if self.database.with_name(self.database.name + suffix).exists():
                    raise BackupConflictError(DATABASE_IN_USE)
            os.replace(staged, self.database)
            self._store = SQLiteMemoryStore(self.database)
            closed = False
        except Exception:
            if closed:
                # D-127: opening the live file again goes through the same check; a -wal BIO CE did not write for
                # it raises LeftoverSidecarsError (chained to the refusal) and nothing is opened or changed.
                self._store = SQLiteMemoryStore(self.database)
            raise
        finally:
            staged.unlink(missing_ok=True)
            remove_sqlite_sidecars(staged)

    def close(self) -> None:
        self._store.close()


def claim_single_instance(name: str = INSTANCE_MUTEX_NAME, *, wait_seconds: float = 0.0) -> int | None:
    """Hold a per-session named mutex; return None if another BIO CE window owns it.

    Only one desktop process may hold the personal database open, so a second
    launch hands focus to the running window instead. The returned handle must
    stay referenced for the life of the process. Non-Windows platforms return 0.
    ``wait_seconds``: keep trying that long (a restart waits for the closing process to end).
    """
    if os.name != "nt":
        return 0
    deadline = time.monotonic() + max(0.0, wait_seconds)
    while True:
        handle = _try_claim(name)
        if handle is not None or time.monotonic() >= deadline:
            return handle
        time.sleep(0.25)


def _try_claim(name: str) -> int | None:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    handle = kernel32.CreateMutexW(None, False, name)
    if not handle:
        return 0
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(handle)
        return None
    return handle


def focus_existing_window(title: str = WINDOW_TITLE) -> bool:
    """Restore and raise the running BIO CE window, if one is visible."""
    if os.name != "nt":
        return False
    user32 = ctypes.WinDLL("user32")
    user32.FindWindowW.restype = ctypes.c_void_p
    user32.FindWindowW.argtypes = (ctypes.c_wchar_p, ctypes.c_wchar_p)
    window = user32.FindWindowW("TkTopLevel", title)
    if not window:
        return False
    if user32.IsIconic(ctypes.c_void_p(window)):
        user32.ShowWindow(ctypes.c_void_p(window), 9)  # SW_RESTORE
    return bool(user32.SetForegroundWindow(ctypes.c_void_p(window)))


RESTART_WAIT_SECONDS = 20.0


def run_desktop(argv: list[str] | None = None) -> int:
    """Start the Windows app after the user acknowledges the local data notice. ``--restarted`` (the app restarting
    itself, e.g. for a new language) waits for the closing window to end instead of handing focus to it."""
    restarted = "--restarted" in (sys.argv[1:] if argv is None else argv)
    instance = claim_single_instance(wait_seconds=RESTART_WAIT_SECONDS if restarted else 0.0)
    if instance is None:
        focus_existing_window()
        return 0
    enable_windows_dpi_awareness()
    root = tk.Tk()
    root.withdraw()
    try:
        paths = AppDataPaths.from_local_app_data()
        acknowledged = privacy_acknowledged(paths.settings_file)
    except (RuntimeError, DesktopSettingsError) as exc:
        messagebox.showerror("BIO CE cannot start", str(exc), parent=root)
        root.destroy()
        return 2

    theme = Theme(root)
    root.title(WINDOW_TITLE)
    icon = app_icon(root, theme.colors)
    if icon is not None:
        root.iconphoto(True, icon)
    if not acknowledged:
        width, height = theme.px(760), theme.px(700)
        screen_w, screen_h = root.winfo_screenwidth(), root.winfo_screenheight()
        width, height = min(width, int(screen_w * 0.95)), min(height, int(screen_h * 0.9))
        root.geometry(f"{width}x{height}+{max(0, (screen_w - width) // 2)}+{max(0, (screen_h - height) // 3)}")
        if not ask_privacy_consent(root, theme):
            root.destroy()
            return 0
        root.withdraw()
        try:
            save_privacy_acknowledgement(paths.settings_file)
        except DesktopSettingsError as exc:
            messagebox.showerror("BIO CE cannot start", str(exc), parent=root)
            root.destroy()
            return 2

    def refused(exc: LeftoverSidecarsError) -> int:
        # D-127 (owner 2026-11-22): a -wal BIO CE did not write for a data file; nothing was opened or changed.
        set_language(resolve(None))  # the control file may be the one refused: Setup's or Windows' language
        explain_leftover_sidecars(root, exc, theme)
        root.destroy()
        return 2

    def no_space(exc: DiskSpaceError) -> int:
        # Owner 2026-11-24 item B: not opened for writing without its record (a full drive); nothing was written.
        set_language(resolve(None))
        explain_disk_space(root, exc, theme)
        root.destroy()
        return 2

    try:
        service = DesktopMemoryService(paths.user_database)
    except LeftoverSidecarsError as exc:
        return refused(exc)
    except DiskSpaceError as exc:
        return no_space(exc)
    except Exception:
        messagebox.showerror(
            "BIO CE cannot start",
            "The personal memory database could not be opened. No data was imported from the demo database.",
            parent=root,
        )
        root.destroy()
        return 2
    try:
        app = BIOCEDesktop(root, service, paths, theme=theme)
    except LeftoverSidecarsError as exc:  # the control file's check, when the app opens it
        service.close()
        return refused(exc)
    except DiskSpaceError as exc:
        service.close()
        return no_space(exc)
    root.deiconify()
    # Design R2 D22-3: the first start with AI tools found offers to connect them all (asked once).
    root.after(600, app.offer_first_setup)
    # v0.5 V4 (M15): items left outside the memories: the one-time migration question, at every start until done.
    root.after(900, app.offer_migration)
    if icon is not None:
        # Tk drops an icon set while the root was never mapped (the path taken
        # when the notice was already accepted), so apply it again once shown.
        root.update_idletasks()
        root.iconphoto(True, icon)
    apply_window_chrome(root, theme.colors)
    root.mainloop()
    return 0


__all__ = [
    "AppDataPaths",
    "BIOCEDesktop",
    "DesktopMemoryService",
    "DesktopSettingsError",
    "PERSONAL_SCOPE",
    "claim_single_instance",
    "focus_existing_window",
    "privacy_acknowledged",
    "run_desktop",
    "save_privacy_acknowledgement",
]
