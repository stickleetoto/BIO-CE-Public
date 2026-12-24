# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Windows desktop memory manager backed by the BIO CE SQLite store.

This module owns data locations, settings, and the user-directed memory
service. The window itself lives in :mod:`bio_ce.webview`.
"""

from __future__ import annotations

from contextlib import contextmanager
import ctypes
from dataclasses import dataclass
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import sys
import time
from typing import Mapping
import uuid

from bio_ce import __version__
from bio_ce.authorship import (
    author_of,
    revert_author,
    user_author,
    with_author,
)
from bio_ce.control_store import AUTO_BACKUP_KEEP, ControlStore, control_database_for
from bio_ce.core.models import (
    MemoryNotFoundError,
    MemoryRevision,
    MemoryScope,
    SearchHit,
    SnapshotChangedError,
    SourceProvenance,
)
from bio_ce.storage.backup import (
    PAIR_MATCHED,
    BackupConflictError,
    BackupError,
    check_pair,
    clean_backup_leftovers,
    create_backup,
    prune_automatic_backups,
    remove_sqlite_sidecars,
    stage_restore,
)
from bio_ce.inbox import (
    ForgetResult,
    erase_kept_for,
    finish_pending_cleanups,
    forget_memory,
    kept_originals,
    kept_to_forget,
)
from bio_ce.spaces import Space
from bio_ce.storage.sidecars import DiskSpaceError, LeftoverSidecarsError
from bio_ce.storage.move_commit import move_write
from bio_ce.storage.sqlite_store import RetractedMemory, SQLiteMemoryStore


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


class _OwnerOutput:
    """A single sharing request. Never change what the owner can inspect in Memories."""

    def __init__(self, store, control, current=None):
        self._store, self._control, self._current = store, control, current
        self._access = control.access_stamp()
        self._version = self._memory_version()
        self._flags = self._marked()
        self._pages = {}
        self.validate()

    def _marked(self):
        try:
            return frozenset(row["memory_id"] for row in self._control.open_flags())
        except Exception:
            # A control error is not an empty exclusion set or a page diagnostic.
            raise SnapshotChangedError() from None

    def _memory_version(self):
        db = self._store._connection
        return db, db.total_changes, self._store.data_version()

    def validate(self):
        if self._current is not None:
            self._current.validate()
        if (self._control.access_stamp() != self._access or self._memory_version() != self._version
                or self._marked() != self._flags):
            raise SnapshotChangedError()

    def list_current(self, scope, *, limit, offset):
        if self._current is not None:
            return self._current.list_current(scope, limit=limit, offset=offset)
        if not self._flags:
            return self._store.list_current(scope, limit=limit, offset=offset)
        # Offsets are in the filtered stream. A page of entirely marked rows
        # must not hide the clean rows on the next physical page.
        if scope not in self._pages:
            kept = []
            cursor = 0
            while True:
                page = self._store.list_current(scope, limit=500, offset=cursor)
                kept.extend(row for row in page if row.memory_id not in self._flags)
                if len(page) < 500:
                    break
                cursor += len(page)
            self._pages[scope] = kept
        return self._pages[scope][offset:offset + limit]

    def created_dates(self, scope):
        return self._store.created_dates(scope)

    @contextmanager
    def publish(self):
        # No lock spans the file picker or formatting. Prevent another owner
        # mark from committing between the last check and the actual output.
        self.validate()
        with self._control.held_write():
            db = self._control._connection
            stamp = db, db.total_changes, db.execute("PRAGMA data_version").fetchone()[0]
            if (self._access != stamp or self._marked() != self._flags
                    or self._memory_version() != self._version):
                raise SnapshotChangedError()
            yield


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
        # Restorable deletion is not a decision to clear the mark. It follows this ID on restore.
        if kept:
            owned = control is None
            control = control or ControlStore(control_database_for(self.database))
            try:
                erase_kept_for(self._store, control, self.scope, kept, leaving=[current.memory_id])
            finally:
                if owned:
                    control.close()
        return revision

    def forget_impact(self, control: ControlStore, current: MemoryRevision, *, active: bool):
        """Compare exactly the references affected by state_erased, without reading any state text."""
        from bio_ce.storage.project_schema import _installed

        if type(active) is not bool:
            raise SnapshotChangedError()
        with self._store._read_transaction():
            db = self._store._connection
            memory_id = current.memory_id
            head = db.execute(
                """SELECT m.current_revision_id, r.kind, r.previous_revision_id
                   FROM memories m JOIN revisions r
                   ON r.memory_id=m.memory_id AND r.revision_id=m.current_revision_id
                   WHERE m.memory_id=? AND m.project=? AND m.namespace=?""",
                (memory_id, self.scope.project, self.scope.namespace),
            ).fetchone()
            if head is None or current.revision_id != (head[2] if head[1] == "retraction" else head[0]):
                raise SnapshotChangedError()
            installed = _installed(db)
            if not installed:
                if active:
                    raise SnapshotChangedError()
                return False, (), head[0]
            affected = tuple(tuple(row) for row in db.execute(
                """SELECT DISTINCT p.rev, r.space, h.rev FROM state_part p
                   LEFT JOIN state_revision r ON r.rev=p.rev
                   LEFT JOIN state_head h ON h.space=r.space
                   WHERE p.memory=? ORDER BY p.rev""", (memory_id,)))
            if any(space is None or head is None for _, space, head in affected):
                raise SnapshotChangedError()
        control.require_flag_cutover()
        return True, affected, head[0]

    def forget(self, current: MemoryRevision, *, control: ControlStore | None = None, impact=None) -> ForgetResult:
        """Forget completely (v0.4.4): erase this memory, all its revisions, the inbox items kept for it, and the
        review items about it from BIO CE's files. No undo. Backups and exports made earlier still contain it.

        ``completed`` is False while another process (a connected MCP server) holds an older snapshot; the clean-up
        then finishes later through :meth:`finish_cleanups`. ``current`` may be a retracted memory's last revision
        (from :meth:`retracted`): its earlier revisions are erased the same way."""
        owned = control is None
        control = control or ControlStore(control_database_for(self.database))

        def confirm_impact():
            if self.forget_impact(control, current, active=impact[0]) != impact:
                raise SnapshotChangedError()

        try:
            return forget_memory(self._store, control, self.scope, current.memory_id,
                                 recheck=confirm_impact if impact is not None else None)
        finally:
            if owned:
                control.close()

    def retracted(self, *, limit: int = 500, offset: int = 0) -> tuple[RetractedMemory, ...]:
        """Retracted memories in this space, the latest first, so the user can find one and forget it completely."""
        return self._store.list_retracted(self.scope, limit=limit, offset=offset)

    def retracted_count(self) -> int:
        return self._store.count_retracted(self.scope)

    def kept_count(self, memory_id: str) -> int:
        """How many inbox items kept for this memory go with it when it is deleted (shown before): those no other
        memory still keeps. A deleted memory too (V5): what "Forget completely" erases, read as the forget reads
        it. v0.5 V5: there is no inbox item to delete any more (it was ``inbox=True``)."""
        return len(kept_to_forget(self._store, self.scope, memory_id))

    # Spaces ---------------------------------------------------------------

    def use_space(self, curated: MemoryScope) -> None:
        """Show and edit memories of another space (General or a project space)."""
        self.scope = curated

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
        the person clears the mark in the app. AI proposals cannot change it."""
        current = self._store.read(self.scope, memory_id)
        return control.flag_wrong(memory_id, current.revision_id, project=self.scope.project,
                                  namespace=self.scope.namespace)

    def clear_flag(self, control: ControlStore, memory_id: str, *,
                   displayed_revision: str | None = None, displayed_flag: int | None = None) -> bool:
        """Check the displayed mark and the current location under the normal two writer locks."""
        with control.held_write(), self._store.together():
            current = self._store.read(self.scope, memory_id)
            if displayed_revision is not None and current.revision_id != displayed_revision:
                raise SnapshotChangedError()
            if (displayed_revision is None) != (displayed_flag is None):
                raise SnapshotChangedError()
            return control.close_flag(memory_id, "cleared", closed_by=USER_APP_CLOSER,
                                      expected_flag_id=displayed_flag)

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

        result = bulk_revert.apply(self._store, control, plan)
        self.unarchive_spaces_for(control, [item.memory_id for item in result.done])  # dev7: a memory back = its space
        return result

    def unarchive_spaces_for(self, control: ControlStore, memory_ids) -> list[str]:
        """Owner 2026-11-30 (dev7): a memory brought back into an archived space brings the space back. For each
        memory that is current now and lives in an archived space, that space is un-archived; returns their ids."""
        done: list[str] = []
        for memory_id in dict.fromkeys(memory_ids):
            location = self._store.location(memory_id)
            if location is None:
                continue
            try:
                self._store.read(MemoryScope(*location), memory_id)
            except MemoryNotFoundError:
                continue  # still deleted: its space stays as it is
            space = control.space_for_project(location[0])
            if space is not None and space.archived_at and space.space_id not in done:
                control.unarchive_space(space.space_id)
                done.append(space.space_id)
        return done

    def bulk_move_preview(self, control: ControlStore, connection_id: str, start, end, revisions=None):
        """What undoing ``connection_id``'s moves in [start, end) would do (owner 2026-11-30); changes nothing.
        ``revisions``: the memory-change plan undone first in the same pass (dev7: the final state decides which
        spaces end up empty)."""
        from bio_ce import bulk_moves

        return bulk_moves.preview(self._store, control, connection_id, start, end, revisions=revisions)

    def bulk_move_apply(self, control: ControlStore, plan) -> dict:
        """Undo a previewed set of moves after an automatic backup, and archive the spaces left empty. Not undoable
        as a batch (owner); each memory's moves stay in its history."""
        from bio_ce import bulk_moves

        if not any(item["action"] == bulk_moves.UNDO for item in plan.items) and not plan.archive:
            return {"undone": 0, "skipped": len(plan.items), "archived": 0}
        self.automatic_backup("before-move-undo", control=control)
        with move_write(control, self._store):
            return bulk_moves.apply(self._store, control, plan)

    def bulk_revert_undo(self, control: ControlStore, batch_id: str):
        """Put a batch's memories back as they were before it (itself a batch that can be undone)."""
        from bio_ce import bulk_revert

        result = bulk_revert.undo(self._store, control, batch_id)
        self.unarchive_spaces_for(control, [item.memory_id for item in result.done])  # dev7: a memory back = its space
        return result

    def bulk_revert_batches(self, control: ControlStore) -> tuple[dict, ...]:
        return control.bulk_reverts()

    # BIO CE's MCP servers (v0.4.4 §9.2; the screens' part moved here from the Tk Connections page in v0.5 V7) -------

    def mcp_servers(self) -> list:
        """The running BIO CE MCP servers recorded in the data folder (empty when the records can't be read)."""
        from bio_ce.server_registry import running
        try:
            return running(Path(self.database).parent)
        except OSError:
            return []

    def end_idle_mcp_servers(self, idle_seconds: float) -> list[int]:
        """End the servers with no request for ``idle_seconds``; returns their process IDs. Only on the person's
        request: nothing calls this on its own."""
        from bio_ce.server_registry import end_idle
        return end_idle(Path(self.database).parent, idle_seconds)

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

    def expire_old_candidates(self, control: ControlStore) -> int:
        """v0.5 V5 (BIO_CE_V05_MODEL.md §5.2, M8): conversation-capture candidates an earlier version left lose their
        text after their 14 days, as before; returns how many. The capture code is gone; this stays in the
        migration module while candidate rows remain."""
        from bio_ce import migration
        return migration.expire_candidates(control)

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
        with self._output_source(None) as source:
            excluded = source._flags if isinstance(source, _OwnerOutput) else frozenset()
            for memory_id in memory_ids:
                if memory_id in excluded:
                    continue
                try:
                    revision = self._store.read(self.scope, memory_id)
                except MemoryNotFoundError:
                    continue
                lines.append(export_line(revision, created.get(memory_id), include_claimed=False))
        return "\n".join(lines)

    def project_view(self, control, spaces):
        """Build a checked, one-request view. The presentation layer never obtains the raw store."""
        from bio_ce.storage.desktop_view import DesktopView
        return DesktopView(self._store, control, spaces)

    def output_view(self, control, current=None):
        """Bind the active app's control handle before any external output is prepared."""
        return _OwnerOutput(self._store, control, current)

    @contextmanager
    def _output_source(self, view):
        if view is not None:
            yield view
            return
        # Service-only callers can also read a standalone memories file.
        path = control_database_for(self.database)
        if not path.is_file():
            yield self._store
            return
        with ControlStore(path, read_only=True) as control:
            source = self.output_view(control)
            yield source
            source.validate()

    def export_text(self, spaces, options, *, personal_allowed: bool, aliases: dict | None = None, view=None):
        """The text of an export (v0.4.3 D); reading only. ``aliases``: space_id -> aliases (v0.5 V2)."""
        from bio_ce.exporter import build_export
        with self._output_source(view) as source:
            return build_export(source, spaces, options, personal_allowed=personal_allowed, aliases=aliases)

    def copy_text(self, spaces, *, budget: int | None, language: str, view=None):
        """The text of "Copy my context" (design R2 §8.1); reading only."""
        from bio_ce.context_copy import build_copy_text
        with self._output_source(view) as source:
            return build_copy_text(source, spaces, budget=budget, language=language)

    def move_memories(self, control: ControlStore, memory_ids: list[str] | tuple[str, ...],
                      target: MemoryScope) -> dict:
        """Move memories of the current space to another space, after an automatic backup.

        The same memory ids keep their whole revision history; only the space changes. Personal is a target only
        while it is turned on (the caller checks), and the audit log keeps counts, never titles. v0.5 V5: there is
        no inbox to move between any more (it was ``inbox=True``).
        """
        source, destination = self.scope, target
        ids = sorted(set(memory_ids))
        if not ids or source == destination:
            return {"moved": 0, "backup": None}
        backup = self.automatic_backup("before-move", control=control)
        moved = self._store.move(source, destination, ids)
        control.record(host="bio-ce-desktop", connection_id=None, action="space-move", outcome="moved",
                       detail={"count": moved, "from": f"{source.project}/{source.namespace}",
                               "to": f"{destination.project}/{destination.namespace}"})
        return {"moved": moved, "backup": backup}

    def move_to_space(self, control: ControlStore, memory_ids: list[str] | tuple[str, ...], source: Space,
                      target: Space) -> dict:
        """The person moves memories to another space (owner 2026-11-30): the same mechanism as an AI tool's move
        (bio_ce.space_moves: one row per memory in ``space_moves``, shown in the history and undoable; the same text
        already in the target is not moved; a memory marked wrong is not moved), after an automatic backup. Unlike
        an AI tool, the person may move memories out of Personal; into Personal only while it is on (the caller's
        space list has it only then). No hourly limit: that brake is for AI tools."""
        from bio_ce.space_moves import move_memories, prepare_move

        ids = sorted(set(memory_ids))
        if not ids or source.space_id == target.space_id:
            return {"status": "done", "moved": [], "already_in_target": [], "refused": [], "not_found": []}
        backup = self.automatic_backup("before-move", control=control)
        lookup = prepare_move(self._store, source, target, ids)
        with move_write(control, self._store):
            # Backup and candidate search can outlive the user's selected spaces.
            for selected in (source, target):
                live = control.personal_space() if selected.is_personal else control.space(selected.space_id)
                if live != selected or live.archived_at is not None:
                    raise SnapshotChangedError()
            marked = {row["memory_id"] for row in control.open_flags()}
            result = move_memories(self._store, control, connection_id=None, source=source, target=target,
                                   memory_ids=ids, marked=marked, lookup=lookup)
            control.record(host="bio-ce-desktop", connection_id=None, action="space-move", outcome="moved",
                           detail={"count": len(result["moved"]), "from": source.space_id, "to": target.space_id})
        return {**result, "backup": str(backup)}

    def undo_space_move(self, control: ControlStore, move_id: str) -> dict:
        """Undo one move (the person's or an AI tool's), as a new move row naming the one it undoes."""
        from bio_ce.space_moves import undo_move

        with move_write(control, self._store):
            return undo_move(self._store, control, move_id)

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
        from bio_ce.storage import project_restore

        self._store.checkpoint(wait=False)  # D-127 a: the -wal folded in first (a busy file is left as it is)
        if project_restore.installed(self._store):
            return project_restore.create_project_backup(self._store, destination, __version__)
        # A control-only preparation is neither a legacy backup nor a valid
        # restore target. Restore also takes its safety backup through here.
        from bio_ce.storage.activation_recovery import require_original_control

        authority = control_database_for(self.database)
        if authority.is_file():
            try:
                with ControlStore(authority, read_only=True) as current:
                    require_original_control(current)
            except Exception:
                raise BackupError("The project backup cannot be verified safely.") from None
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
        from bio_ce.storage import project_restore

        pair_status, pair = check_pair(source)
        selected = (project_restore.selection(self._store, source, pair)
                    if project_restore.installed(self._store) else None)
        project_restore.verify_restore(self._store, source, pair, control=control)
        safety = self.automatic_backup("before-restore", control=control, protect=(source,))
        report = self._replace_database(source, pair=pair, control=control, selected=selected, safety=safety)
        if selected is not None:
            return {**report, "safety_backup": safety}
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

    def _replace_database(self, source: Path, *, pair: Path | None = None, control: ControlStore | None = None,
                          selected=None, safety: Path | None = None) -> dict | None:
        from bio_ce.storage import project_restore

        staged = stage_restore(source, self.database.parent)
        closed = replaced = False
        try:
            with project_restore.prepare_replacement(self._store, source, pair, staged, control,
                                                     selected, safety) as report:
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
                replaced = True
            # Publish a usable handle only after control reconciliation commits.
            self._store = SQLiteMemoryStore(self.database)
            closed = False
            return report
        except Exception:
            if selected is not None and replaced:
                # The two files cannot commit atomically. Leave this service
                # closed and the safety pair intact for explicit recovery.
                raise BackupError(
                    "Restore could not be confirmed. Keep both database pairs and check them before retrying."
                ) from None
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


def run_desktop(argv: list[str] | None = None) -> int:
    """Start the Windows app: the webview screens (v0.5 V6; the Tk screens were removed in V7)."""
    from bio_ce.webview.app import run
    return run(argv)


__all__ = [
    "AppDataPaths",
    "DesktopMemoryService",
    "DesktopSettingsError",
    "PERSONAL_SCOPE",
    "claim_single_instance",
    "privacy_acknowledged",
    "run_desktop",
    "save_privacy_acknowledgement",
]
