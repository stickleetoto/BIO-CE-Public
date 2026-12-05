# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v1.1 stage C (owner 2026-12-05): the dates the AI tools see for a memory, worked out from the memories file only.

- ``first_saved``: the day revision 1 was recorded.
- ``last_changed``: the day the memory's text last changed. Moves and leaving the inbox make no revision, so they never
  count. A revision that puts an earlier text back (author ``revert`` naming ``reverted_to``) has that revision's day;
  a revision the v0.5 migration made (``v05-migration*``) keeps the day before it; an undo from before authors were
  recorded (``user-undo`` without a target) has the day of the earlier revision with the same title and text, or its
  own day. A review the v0.5 migration approved keeps the day it was approved (owner 2026-12-05, N18 (b): control.sqlite3
  is never used for dates, it can be removed and made again).
- ``days_ago``: whole days from that day to today, never below 0.

Days are the PC's local calendar days; the stored ``recorded_at`` (UTC) is unchanged. Tests set ``now``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date, datetime, timezone
from typing import Any

MIGRATION_SOURCE = "v05-migration"
OLD_UNDO_SOURCE = "user-undo"
IMPORT_SOURCE = "user-imported"


def now() -> datetime:
    """The current moment (UTC); the one place tests change it."""
    return datetime.now(timezone.utc)


def _local(moment: datetime) -> datetime:
    return moment.astimezone()


def today(moment: datetime | None = None) -> dict[str, str]:
    """Today in the PC's time zone, with its offset from UTC (``+09:00``)."""
    local = _local(moment or now())
    offset = local.strftime("%z")
    return {"date": local.date().isoformat(), "utc_offset": f"{offset[:3]}:{offset[3:]}" if offset else "+00:00"}


def day_of(recorded_at: str) -> date:
    """The local calendar day of a stored UTC timestamp."""
    text = str(recorded_at).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return _local(moment).date()


def days_ago(day: date, moment: datetime | None = None) -> int:
    """Whole days from ``day`` to today, never below 0 (a clock that went back, a revision dated ahead)."""
    return max(0, (_local(moment or now()).date() - day).days)


def days_ago_text(days: int) -> str:
    """The words a hook line ends with: "(today)", "(1 day ago)", "(5 days ago)"."""
    if days <= 0:
        return "(today)"
    return "(1 day ago)" if days == 1 else f"({days} days ago)"


def _author(metadata: Mapping[str, Any]) -> Mapping[str, Any]:
    value = metadata.get("author") if isinstance(metadata, Mapping) else None
    return value if isinstance(value, Mapping) else {}


def _is_retraction(revision: Any) -> bool:
    kind = getattr(revision, "kind", None)
    if kind is not None:
        return str(getattr(kind, "value", kind)) == "retraction"
    return getattr(revision, "content", None) is None


def needs_texts(revisions: Iterable[Any]) -> bool:
    """True when the dates need the revisions' titles and texts: an undo from before authors were recorded is dated
    by the earlier revision with the same text (v1.1 B reads the texts only for such memories)."""
    return any(revision.source.source_type == OLD_UNDO_SOURCE
               and not _author(revision.source.metadata).get("reverted_to") for revision in revisions)


def content_days(revisions: Iterable[Any]) -> dict[str, str]:
    """``recorded_at`` of the text each revision shows, by revision id (revisions oldest first). Each item needs
    ``revision_id``, ``recorded_at``, ``kind``, ``title``, ``content`` and ``source`` (``source_type``, ``metadata``);
    ``title`` and ``content`` are used only when ``needs_texts`` says so."""
    shown: dict[str, str] = {}
    texts: list[tuple[str, Any, str]] = []  # (title, content, day) of the revisions seen
    previous: str | None = None
    for revision in revisions:
        source = revision.source
        author = _author(source.metadata)
        target = author.get("reverted_to") if author.get("kind") == "revert" else None
        if isinstance(target, str) and target in shown:
            day = shown[target]
        elif str(source.source_type).startswith(MIGRATION_SOURCE) and previous is not None:
            day = previous
        elif source.source_type == OLD_UNDO_SOURCE and not target:
            same = [when for title, content, when in texts
                    if title == revision.title and content == revision.content]
            day = same[-1] if same else revision.recorded_at
        elif _is_retraction(revision) and previous is not None:
            day = previous  # a retraction changes no text
        else:
            day = revision.recorded_at
        shown[revision.revision_id] = day
        texts.append((revision.title, getattr(revision, "content", None), day))
        previous = day
    return shown


def fields(revisions: list[Any], moment: datetime | None = None) -> dict[str, Any]:
    """The date fields of one memory (its revisions oldest first; the last one is its current revision)."""
    if not revisions:
        return {}
    shown = content_days(revisions)
    first = day_of(revisions[0].recorded_at)
    last = day_of(shown[revisions[-1].revision_id])
    result: dict[str, Any] = {"first_saved": first.isoformat(), "last_changed": last.isoformat(),
                              "days_ago": days_ago(last, moment)}
    origin = revisions[0].source
    if origin.source_type == IMPORT_SOURCE:
        result["imported"] = True
        imported_at = origin.metadata.get("imported_at") if isinstance(origin.metadata, Mapping) else None
        if imported_at:
            result["imported_at"] = str(imported_at)
        claimed = origin.metadata.get("claimed_date") if isinstance(origin.metadata, Mapping) else None
        if claimed:
            result["claimed_date"] = str(claimed)
    return result


__all__ = ["content_days", "day_of", "days_ago", "days_ago_text", "fields", "needs_texts", "now", "today"]
