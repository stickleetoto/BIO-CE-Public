# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""What the buttons of the unified memory screen do (v0.4.4 §3.1, §3.2, §4).

Every delete is still one of the allowed ones and goes through the existing services: retracting a memory. It waits
eight seconds for Undo (``app.pending``) instead of asking first; until then nothing is deleted. Moves run at once
(after the automatic backup) and their Undo moves the memories back. v0.5 V5: inbox items, clean-up proposals and
"To memories" are gone (BIO_CE_V05_MODEL.md §9.1).
"""

from __future__ import annotations

from bio_ce.core.models import MemoryNotFoundError, RevisionConflictError
from bio_ce.engine.contract import EngineUnavailable, WriteStatus
from bio_ce.ui.format import preview
from bio_ce.ui.hub.common import control_of, in_space, space_label
from bio_ce.ui.hub.data import MEMORIES, HubItem
from bio_ce.ui.i18n import t
from bio_ce.ui.service_text import say


def by_space(items: list[HubItem]) -> list[tuple[object, list[HubItem]]]:
    groups: dict[str, tuple[object, list[HubItem]]] = {}
    for item in items:
        key = item.space.space_id if item.space is not None else ""
        groups.setdefault(key, (item.space, []))[1].append(item)
    return list(groups.values())


class HubActions:
    def __init__(self, hub) -> None:
        self.hub = hub
        self.app = hub.app

    @property
    def control(self):
        return control_of(self.app)

    # Delete (retract a memory) ------------------------------------------------------------------------------------

    def delete(self, items: list[HubItem]) -> bool:
        items = [item for item in items if item.state == MEMORIES]
        if not items:
            self.app.notify("info", t("hub.select_first"))
            return False
        return self.retract(items)

    def retract(self, items: list[HubItem]) -> bool:
        if not self.app.require_action("retract"):
            return False
        try:
            engine = self.app.memory_engine()
        except EngineUnavailable:
            self.app.notify("error", t("hub.delete.engine_down"), title=t("hub.engine_down_title"))
            return False
        targets = []  # (item, revision id) read now: a memory changed meanwhile is not deleted
        kept = 0
        for space, group in by_space(items):
            with in_space(self.app, space):
                for item in group:
                    try:
                        targets.append((item, engine.get(item.item_id).revision_id))
                    except MemoryNotFoundError:
                        continue
                    try:
                        kept += self.app.service.kept_count(item.item_id)
                    except Exception:  # noqa: BLE001 - only changes the wording
                        pass
        if not targets:
            self.hub.refresh()
            return False

        def run() -> None:
            done, changed = 0, 0
            for item, revision_id in targets:
                try:
                    with in_space(self.app, item.space):
                        outcome = engine.retract(item.item_id, expected_revision_id=revision_id)
                except (RevisionConflictError, MemoryNotFoundError):
                    changed += 1
                    continue
                except Exception:  # noqa: BLE001 - shown below
                    self.app.notify("error", t("hub.delete.failed"), title=t("hub.delete.failed_title"))
                    break
                if outcome.status is WriteStatus.CONFLICT or not outcome.persisted:
                    changed += 1
                    continue
                done += 1
            if changed:
                self.app.notify("warning", t("hub.delete.changed", count=changed), title=t("hub.delete.changed_title"))
            self.app.data_changed()

        first = targets[0][0]
        message = (t("hub.delete.one", title=preview(first.title, 50)) if len(targets) == 1
                   else t("hub.delete.many", count=len(targets)))
        message += " " + t("hub.delete.not_erase")
        if kept:
            message += " " + t("hub.delete.kept", count=kept)
        self.hub.close_drawer_for([item.item_id for item, _rev in targets])
        self.app.pending.defer([item.item_id for item, _rev in targets], run, message=message,
                               title=t("hub.delete.title"), on_undo=self.hub.refresh)
        self.hub.refresh()
        return True

    # Move between spaces ---------------------------------------------------------------------------------------

    def move(self, items: list[HubItem], target) -> int | None:
        """Move memories to ``target`` the way Move… always did: automatic backup first. The notice's Undo moves them
        back, again after a backup."""
        if not items:
            return None
        moved_total = 0
        undo_groups = []
        for space, group in by_space(items):
            if space is not None and space.space_id == target.space_id:
                continue
            ids = [item.item_id for item in group]
            moved = self.app.move_memories(ids, target, source=space, notify=False)
            if moved is None:
                return None
            moved_total += moved
            undo_groups.append((space, ids))
        if not moved_total:
            return 0
        self.app.notify("success", t("hub.move.done", count=moved_total, space=space_label(target)),
                        title=t("hub.move.title"),
                        action=(t("common.undo"), lambda: self.move_back(undo_groups, target)))
        return moved_total

    def move_back(self, groups, target) -> int:
        back = 0
        for space, ids in groups:
            if space is None:
                continue
            moved = self.app.move_memories(ids, space, source=target, notify=False)
            back += moved or 0
        self.app.notify("success", t("hub.move.undone", count=back), title=t("hub.move.undone_title"))
        return back

    # Forget completely (D1, v0.4.4 §7.1) ---------------------------------------------------------------------

    # LLM-only stage 1 (owner 2026-11-22): restore, back to a version, the "wrong" flag --------------------------

    def restore(self, item: HubItem) -> bool:
        """A deleted memory comes back with the text it had before (a new version; history only grows)."""
        service = self.app.service
        if not hasattr(service, "restore_retracted"):
            return False
        try:
            with in_space(self.app, item.space):
                service.restore_retracted(item.item_id)
        except Exception as exc:  # noqa: BLE001 - told to the user; nothing changed
            self.app.notify("error", say(exc) or t("hub.restore.failed"), title=t("hub.restore.failed_title"))
            return False
        self.hub.close_drawer(force=True)
        self.app.data_changed()
        self.app.notify("success", t("hub.restore.done", title=preview(item.title, 50)), title=t("hub.restore.title"))
        return True

    def back_to_version(self, item: HubItem, current, target) -> bool:
        """The memory gets an earlier version's text back as a new version (no text typed by the person)."""
        service = self.app.service
        if not hasattr(service, "revert_to"):
            return False
        if not self.app.confirm(title=t("hub.version.back_title"), message=t("hub.version.back_message",
                                number=target.revision_number), confirm_text=t("hub.version.back_button")):
            return False
        try:
            with in_space(self.app, item.space):
                service.revert_to(current.memory_id, expected_revision_id=current.revision_id,
                                  target_revision_id=target.revision_id)
        except Exception as exc:  # noqa: BLE001 - told to the user; nothing changed
            self.app.notify("error", say(exc) or t("hub.version.back_failed"), title=t("hub.version.back_failed_title"))
            return False
        self.app.data_changed()
        self.app.notify("success", t("hub.version.back_done", number=target.revision_number),
                        title=t("hub.version.back_title"))
        return True

    def toggle_wrong(self, item: HubItem) -> bool:
        """Mark a memory wrong (no connection recalls it; the next conversation's AI asks the user), or take the mark
        off. The memory's text is not touched."""
        control = self.control
        service = self.app.service
        if control is None or not hasattr(service, "flag_wrong"):
            return False
        try:
            with in_space(self.app, item.space):
                if service.flag_of(control, item.item_id):
                    service.clear_flag(control, item.item_id)
                    message = t("hub.wrong.cleared")
                else:
                    service.flag_wrong(control, item.item_id)
                    message = t("hub.wrong.marked")
        except Exception as exc:  # noqa: BLE001 - told to the user; nothing changed
            self.app.notify("error", say(exc) or t("hub.wrong.failed"), title=t("hub.wrong.title"))
            return False
        self.app.data_changed()
        self.app.notify("success", message, title=t("hub.wrong.title"))
        return True

    def forget(self, item: HubItem | None, record) -> bool:
        """Forget completely (v0.4.4 §7.1): erase a memory (current or retracted) with every earlier revision, the
        inbox items kept for it, and the reviews about it. No Undo notice; a confirmation that says so instead.

        ``record`` is the memory's current revision, or for a retracted memory what it said before the retraction
        (``DesktopMemoryService.forget(current, control=…)``, D1)."""
        control = self.control
        if item is None or record is None or not hasattr(self.app.service, "forget") \
                or not self.app.require_action("retract"):
            return False
        try:
            with in_space(self.app, item.space):
                kept = self.app.service.kept_count(record.memory_id)
        except Exception:  # noqa: BLE001 - only changes the wording
            kept = 0
        points = [t("hub.forget.point_files"), t("hub.forget.point_no_undo"), t("hub.forget.point_backups"),
                  t("hub.forget.point_hosts"), t("hub.forget.point_drive")]
        if kept:
            points.insert(1, t("hub.forget.point_kept", count=kept))
        if not self.app.confirm(title=t("hub.forget.title"), message=t("hub.forget.message"), quote=record.title,
                                points=tuple(points), confirm_text=t("hub.forget.button"), danger=True):
            return False
        self.app.pending.flush()  # a waiting delete runs first, so it can't run on a forgotten memory later
        try:
            with in_space(self.app, item.space):
                result = self.app.service.forget(record, control=control)
        except Exception as exc:  # noqa: BLE001 - shown to the user
            self.app.notify("error", say(exc) or t("hub.forget.failed"), title=t("hub.forget.failed_title"))
            self.app.data_changed()
            return False
        self.hub.close_drawer_for([record.memory_id])
        self.app.data_changed()
        if getattr(result, "completed", True):
            self.app.notify("success", t("hub.forget.done", title=preview(record.title, 50)),
                            title=t("hub.forget.done_title"))
        else:  # another process holds an older snapshot: the erase finishes on the next clean-up pass
            self.app.notify("info", t("hub.forget.pending", title=preview(record.title, 50)),
                            title=t("hub.forget.pending_title"))
            self.app.schedule_cleanup_retry()
        return True


__all__ = ["HubActions", "by_space"]
