# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The periods of "Undo what one tool wrote" (LLM-only stage 2), as the Tk dialog had them."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

PERIODS = ("hour", "today", "week", "month")


def period_bounds(key: str, now: datetime | None = None) -> tuple[datetime, datetime]:
    """[start, end) in UTC for a period choice; "today" starts at local midnight."""
    if key not in PERIODS:
        raise ValueError("unknown period")
    now = now or datetime.now(timezone.utc)
    if key == "hour":
        return now - timedelta(hours=1), now + timedelta(seconds=1)
    if key == "today":
        local = now.astimezone()
        return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc), \
            now + timedelta(seconds=1)
    days = 7 if key == "week" else 30
    return now - timedelta(days=days), now + timedelta(seconds=1)


__all__ = ["PERIODS", "period_bounds"]
